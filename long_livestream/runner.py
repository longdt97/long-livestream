"""Chạy một luồng live: tải file -> kiểm tra -> chờ giờ hẹn -> phát bằng ffmpeg + canh treo/crash.

ffmpeg chạy TÁCH RIÊNG khỏi trạm:
- tiến độ gửi qua UDP nội bộ (127.0.0.1), lỗi ghi ra file -> không phụ thuộc vào tiến trình trạm;
- pid được lưu lại; khi trạm khởi động lại (cập nhật, lỗi...), trạm mới "nhận lại" ffmpeg đang chạy
  nên luồng live không bị gián đoạn.
"""
import collections
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time

import psutil

from .common import MASKER, ingest_url, now_ts, parse_iso
from .drive import DriveError, check_compat, find_tool, parse_file_id, probe
from . import normalize as norm

log = logging.getLogger("runner")

STALL_SECONDS = 15        # không có tiến độ trong 15s -> coi là treo
START_GRACE = 30          # thời gian cho phép lúc mới kết nối / mới nhận lại
SLOW_SPEED = 0.95         # tốc độ phát dưới mức này...
SLOW_SECONDS = 60         # ...kéo dài 60s -> khởi động lại
STABLE_RESET = 300        # chạy ổn 5 phút thì xóa bộ đếm chờ
BACKOFF = [2, 3, 5, 10, 20, 30, 60]
RESTART_KEYS = ("key", "drive_link", "ingest", "loop")

IS_WIN = sys.platform.startswith("win")


def stream_signature(cfg, path):
    """Dấu nhận diện ffmpeg: chỉ đổi khi khóa/file/cổng/lặp đổi -> cập nhật code không làm phát lại luồng."""
    raw = json.dumps([cfg.get("key"), os.path.abspath(path), cfg.get("ingest"), bool(cfg.get("loop"))])
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def spawn_detached(cmd, stderr_path):
    errf = open(stderr_path, "w", encoding="utf-8", errors="replace")
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errf, close_fds=True)
    try:
        if IS_WIN:
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            try:
                return subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)  # + BREAKAWAY_FROM_JOB
            except OSError:
                return subprocess.Popen(cmd, creationflags=flags, **kw)
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    finally:
        errf.close()


def find_process(pid, ctime, must_contain):
    """Tìm lại ffmpeg theo pid, kiểm tra đúng tiến trình (tránh trùng pid sau khi máy khởi động lại)."""
    if not pid:
        return None
    try:
        p = psutil.Process(pid)
        if ctime and abs(p.create_time() - ctime) > 2:
            return None
        if "ffmpeg" not in p.name().lower():
            return None
        if must_contain and must_contain not in " ".join(p.cmdline()):
            return None
        if p.status() == psutil.STATUS_ZOMBIE:
            return None
        return p
    except (psutil.Error, OSError):
        return None


class StreamRunner(threading.Thread):
    def __init__(self, agent, cfg: dict):
        super().__init__(daemon=True, name=f"stream-{cfg['id']}")
        self.agent = agent
        self.cfg = dict(cfg)
        self.sid = cfg["id"]
        self.wake = threading.Event()
        self.dl_stop = threading.Event()
        self.dead = False
        self.proc = None          # psutil.Process của ffmpeg đang theo dõi
        self.popen = None         # Popen nếu do chính trạm này tạo (để thu dọn)
        self._restart_requested = False
        self.lock = threading.Lock()
        self.logs = collections.deque(maxlen=300)
        self.checked_path = None
        rt = agent.runtime(self.sid)
        self.state = "stopped"
        self.message = ""
        self.speed = None
        self.bitrate_kbps = None
        self.live_since = rt.get("live_since")
        self.restarts = rt.get("restarts", 0)
        self.file_info = None      # thông số file đang phát
        self.source_info = None    # thông số file gốc
        self._info_path = None
        self.normalized = False
        self.norm_reasons = []
        self.norm_progress = None
        self.norm_bg = None
        self.norm_stop = threading.Event()
        self.norm_ready = False
        self._norm_recheck = False
        self._backoff_i = 0
        MASKER.add(cfg.get("key", ""))

    # ---------- điều khiển từ bên ngoài ----------
    def update_config(self, cfg: dict):
        with self.lock:
            old = self.cfg
            self.cfg = dict(cfg)
            if old != cfg:
                self._backoff_i = 0  # người dùng vừa sửa -> thử lại ngay, không chờ lâu
            MASKER.add(cfg.get("key", ""))
            if any(old.get(k) != cfg.get(k) for k in RESTART_KEYS) and self.proc:
                self._restart_requested = True
            if old.get("drive_link") != cfg.get("drive_link"):
                self.checked_path = None
                self.dl_stop.set()
            if not cfg.get("enabled"):
                self.dl_stop.set()
            if (old.get("normalize"), old.get("target_kbps")) != (cfg.get("normalize"), cfg.get("target_kbps")) and self.proc:
                self._norm_recheck = True  # đang live: chuẩn hóa nền, không ngắt luồng
        self.wake.set()

    def shutdown(self):
        """Dừng hẳn luồng (bị xóa / trạm tắt)."""
        self.dead = True
        self.dl_stop.set()
        self.norm_stop.set()
        self.wake.set()
        self._kill()

    def add_log(self, text):
        self.logs.append(time.strftime("%H:%M:%S ") + MASKER.clean(text))

    def _set(self, state, message=""):
        changed = (state, message) != (self.state, self.message)
        self.state, self.message = state, message
        if changed and message:
            self.add_log(f"[{state}] {message}")

    def _event(self, level, msg):
        self.add_log(msg)
        self.agent.emit_event(level, self.sid, msg)

    def snapshot(self):
        prog = None
        fid = parse_file_id(self.cfg.get("drive_link", ""))
        if fid and fid in self.agent.downloader.progress:
            got, total = self.agent.downloader.progress[fid]
            prog = {"got": got, "total": total}
        return {
            "id": self.sid, "rev": self.cfg.get("rev"), "state": self.state, "message": self.message,
            "speed": self.speed, "bitrate_kbps": self.bitrate_kbps,
            "live_since": self.live_since if self.state == "live" else None,
            "restarts": self.restarts, "download": prog, "file_info": self.file_info,
            "source_bitrate": (self.source_info or {}).get("bitrate"), "normalized": self.normalized,
            "norm_reasons": self.norm_reasons, "norm_progress": self.norm_progress,
            "norm_pending": bool(self.norm_bg and self.norm_bg.is_alive()), "norm_ready": self.norm_ready,
        }

    # ---------- vòng chạy chính ----------
    def _wait(self, seconds):
        self.wake.wait(seconds)
        self.wake.clear()

    def run(self):
        while not self.dead and not self.agent.detaching:
            try:
                self._tick()
            except Exception as e:  # không để luồng chết vì lỗi bất ngờ
                log.exception("Lỗi không mong muốn ở luồng %s", self.sid)
                self._set("error", f"Lỗi không mong muốn: {e}")
                self._wait(30)

    def _tick(self):
        cfg = self.cfg
        rt = self.agent.runtime(self.sid)
        if not cfg.get("enabled"):
            if rt.get("pid"):
                self._kill()
            if self.state != "finished":
                self._set("stopped", "")
            if rt.get("live_started_at") or rt.get("live_since"):
                self.agent.set_runtime(self.sid, live_started_at=None, live_since=None)
            self.speed = self.bitrate_kbps = self.live_since = None
            self._wait(5)
            return

        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            self._set("error", "Chưa có ffmpeg trên máy này (xem hướng dẫn cài đặt)")
            self._wait(60)
            return

        # 1) Tải file (tải sớm, kể cả khi đang chờ giờ hẹn)
        path = self.agent.downloader.cached_path(cfg["drive_link"])
        if not path:
            self._set("downloading", "Đang tải file từ Google Drive")
            self.dl_stop.clear()
            try:
                path = self.agent.downloader.ensure(cfg["drive_link"], self.agent.google_api_key, self.dl_stop)
            except DriveError as e:
                if e.retry_after == 0:
                    return
                self._set("error", e.msg)
                self._event("error", f"Lỗi tải file: {e.msg}")
                self._wait(e.retry_after)
                return
            self.add_log("Tải file xong")

        # 2) Kiểm tra định dạng (một lần cho mỗi file)
        if self.checked_path != path:
            self._set("checking", "Đang kiểm tra file")
            self.source_info = probe(path)
            ok, note = check_compat(self.source_info)
            if not ok and not cfg.get("normalize", True):
                self._set("error", note + " — hãy bật \"Tự chuẩn hóa file\"")
                self._event("error", f"File chưa đúng chuẩn: {note}")
                self._wait(600)
                return
            if note and ok:
                self.add_log(note)
            self.checked_path = path

        # 2b) Chuẩn hóa (nếu cần) -> đường dẫn file sẽ phát
        play = self._resolve_play(path, cfg)
        if play is None:
            return
        if self._info_path != play:
            self.file_info = self.source_info if play == path else probe(play)
            self._info_path = play
        path = play

        # 3) Chờ giờ hẹn
        sched = parse_iso(cfg.get("schedule_utc"))
        if sched and now_ts() < sched.timestamp() and not rt.get("live_started_at"):
            self._set("waiting", "Đã tải xong, đang chờ giờ hẹn")
            self._wait(min(30, max(1, sched.timestamp() - now_ts())))
            return

        # 4) Thời gian live tối đa (tính cả qua các lần khởi động lại)
        if not rt.get("live_started_at"):
            self.agent.set_runtime(self.sid, live_started_at=now_ts())
            rt = self.agent.runtime(self.sid)
        end_at = None
        if cfg.get("max_minutes"):
            end_at = rt["live_started_at"] + int(cfg["max_minutes"]) * 60
            if now_ts() >= end_at:
                self._kill()
                self._finish("Đã đủ thời gian live tối đa")
                return

        # 5) Phát
        started = time.time()
        reason = self._run_ffmpeg(ffmpeg, path, cfg, end_at)
        ran = time.time() - started
        self.speed = self.bitrate_kbps = None
        if reason == "detached":
            return  # trạm đang tắt để cập nhật: để ffmpeg chạy tiếp
        if reason in ("stopped", "dead"):
            self.live_since = None
            return
        if reason == "timeup":
            self._finish("Đã đủ thời gian live tối đa")
            return
        if reason == "ended":
            self._finish("Đã phát hết video (không bật lặp)")
            return
        if reason == "cfg":
            self.add_log("Cấu hình thay đổi, phát lại với cấu hình mới")
            return
        if ran > STABLE_RESET:
            self._backoff_i = 0
        wait = BACKOFF[min(self._backoff_i, len(BACKOFF) - 1)]
        self._backoff_i += 1
        self.restarts += 1
        self.live_since = None
        self.agent.set_runtime(self.sid, restarts=self.restarts, live_since=None)
        why = {"crash": "ffmpeg bị dừng đột ngột", "stall": "luồng bị treo (không có dữ liệu)",
               "slow": "tốc độ phát tụt kéo dài (mạng upload của VPS có thể không đủ)",
               "connect": "không kết nối được tới YouTube (kiểm tra mạng VPS hoặc khóa luồng)",
               "dropped": "YouTube ngắt kết nối (mạng chập chờn hoặc khóa luồng sai/đã đổi)"}.get(reason, reason)
        self._set("restarting", f"Khởi động lại sau {wait}s vì {why}")
        self._event("warning", f"Luồng rớt: {why}. Tự phát lại sau {wait}s (lần {self.restarts})")
        self._wait(wait)

    def _finish(self, msg):
        self._set("finished", msg)
        self._event("info", msg)
        self.agent.set_runtime(self.sid, live_started_at=None, live_since=None)
        self.agent.mark_finished(self.sid)
        self.live_since = None

    # ---------- chuẩn hóa file ----------
    def _resolve_play(self, path, cfg, background=False):
        if not cfg.get("normalize", True):
            self.normalized, self.norm_reasons = False, []
            return path
        target = int(cfg.get("target_kbps") or self.agent.normalize_kbps or 6000)
        dst, meta_p = norm.out_paths(self.agent.downloader.cache_dir, path, target)
        st = os.stat(path)
        src_sig = f"{st.st_size}:{int(st.st_mtime)}"
        meta = norm.read_meta(meta_p)
        if meta and meta.get("src") == src_sig:
            if not meta.get("normalized"):
                self.normalized, self.norm_reasons = False, []
                return path
            if os.path.exists(dst):
                if background:
                    self.norm_ready = True
                    return path
                self.normalized, self.norm_reasons, self.norm_ready = True, meta.get("reasons", []), False
                return dst
        if self.norm_bg and self.norm_bg.is_alive():
            return path  # đang chuẩn hóa nền, tạm phát bản gốc
        if not background:
            self._set("checking", "Đang kiểm tra bitrate, keyframe, âm thanh")
        reasons = norm.analyze(path, self.source_info, target)
        if not reasons:
            norm.write_meta(meta_p, {"src": src_sig, "normalized": False})
            self.normalized, self.norm_reasons = False, []
            return path
        self.norm_reasons = reasons
        rt = self.agent.runtime(self.sid)
        running = find_process(rt.get("pid"), rt.get("ctime"), None)
        if background or (running and rt.get("sig") == stream_signature(cfg, path)):
            # đang live bằng file gốc -> không ngắt live, chuẩn hóa nền rồi dùng ở lần phát lại sau
            self.norm_bg = threading.Thread(target=self._do_normalize,
                                            args=(path, dst, meta_p, src_sig, target, reasons, True), daemon=True)
            self.norm_bg.start()
            self.add_log("File cần chuẩn hóa (" + ", ".join(reasons) + "). Đang chuẩn hóa nền, luồng vẫn live")
            return path
        ok = self._do_normalize(path, dst, meta_p, src_sig, target, reasons, False)
        if ok:
            self.normalized = True
            return dst
        ok_raw, _ = check_compat(self.source_info)
        if ok_raw:
            self.add_log("Chuẩn hóa lỗi, tạm phát file gốc")
            return path
        self._wait(600)
        return None

    def _do_normalize(self, src, dst, meta_p, src_sig, target, reasons, background):
        if not background:
            self._set("normalizing", "Đang chuẩn hóa file: " + ", ".join(reasons))
        self.norm_progress = 0.0

        def prog(p):
            self.norm_progress = round(p, 1)

        try:
            norm.normalize(src, dst, target, self.source_info, prog, self.norm_stop)
        except RuntimeError as e:
            self.norm_progress = None
            if str(e) != "Đã dừng":
                self._event("error", f"Chuẩn hóa file lỗi: {e}")
                if not background:
                    self._set("error", f"Chuẩn hóa file lỗi: {e}")
            return False
        norm.write_meta(meta_p, {"src": src_sig, "normalized": True, "reasons": reasons, "target": target})
        self.norm_progress = None
        if background:
            self.norm_ready = True
            self._event("info", "Bản chuẩn hóa đã sẵn sàng. Bấm Dừng rồi Chạy để dùng ngay "
                                "(hoặc tự dùng ở lần phát lại sau)")
        else:
            self.add_log("Chuẩn hóa xong")
        return True

    # ---------- ffmpeg ----------
    def _err_path(self):
        return os.path.join(self.agent.run_dir, f"{self.sid}.err")

    def _start_or_adopt(self, ffmpeg, path, cfg):
        """Trả về (psutil.Process, socket UDP, adopted: bool)."""
        rt = self.agent.runtime(self.sid)
        sig = stream_signature(cfg, path)
        if rt.get("pid"):
            p = find_process(rt["pid"], rt.get("ctime"), os.path.basename(path))
            if p and rt.get("sig") == sig:
                # cổng có thể vẫn đang bị tiến trình cũ giữ vài giây -> thử lại thay vì phát lại luồng
                for _ in range(20):
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    try:
                        sock.bind(("127.0.0.1", int(rt["port"])))
                        self.proc, self.popen = p, None
                        self.add_log("Đã nhận lại ffmpeg đang phát (không gián đoạn live)")
                        return p, sock, True
                    except OSError:
                        sock.close()
                        time.sleep(0.5)
                self.add_log("Không theo dõi được ffmpeg cũ, phát lại luồng")
            if p:  # cấu hình đã đổi trong lúc trạm tắt, hoặc không theo dõi được -> phát lại
                self.proc = p
                self._kill()
            self.agent.set_runtime(self.sid, pid=None)

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        url = ingest_url(cfg.get("ingest", "primary"), cfg["key"])
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-re"]
        if cfg.get("loop"):
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", path, "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                "-f", "flv", "-flvflags", "no_duration_filesize",
                "-progress", f"udp://127.0.0.1:{port}", "-stats_period", "1", "-nostats", url]
        self._set("starting", "Đang kết nối tới YouTube")
        self.add_log("Bắt đầu phát (" + ("cổng dự phòng" if cfg.get("ingest") == "backup" else "cổng chính") + ")")
        popen = spawn_detached(cmd, self._err_path())
        p = psutil.Process(popen.pid)
        with self.lock:
            self.popen, self.proc = popen, p
        self.agent.set_runtime(self.sid, pid=popen.pid, ctime=p.create_time(), port=port, sig=sig)
        return p, sock, False

    def _run_ffmpeg(self, ffmpeg, path, cfg, end_at):
        with self.lock:
            self._restart_requested = False
        proc, sock, adopted = self._start_or_adopt(ffmpeg, path, cfg)
        t0 = time.time()
        last = {"progress": 0.0, "out_us": 0}
        stop_rx = threading.Event()

        def rx():
            sock.settimeout(1)
            buf = ""
            while not stop_rx.is_set():
                try:
                    data, _ = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError:
                    break
                buf += data.decode("utf-8", "replace")
                *lines, buf = buf.split("\n")
                for line in lines:
                    k, _, v = line.strip().partition("=")
                    if k == "speed":
                        try:
                            self.speed = float(v.rstrip("x"))
                        except ValueError:
                            pass
                    elif k == "bitrate":
                        try:
                            self.bitrate_kbps = float(v.replace("kbits/s", ""))
                        except ValueError:
                            pass
                    elif k == "out_time_us":
                        try:
                            us = int(v)
                        except ValueError:
                            continue
                        if us != last["out_us"]:
                            last["out_us"] = us
                            last["progress"] = time.time()

        rx_thread = threading.Thread(target=rx, daemon=True)
        rx_thread.start()
        errs = collections.deque(maxlen=20)
        err_pos = 0 if not adopted else (os.path.getsize(self._err_path()) if os.path.exists(self._err_path()) else 0)

        def read_err():
            nonlocal err_pos
            try:
                with open(self._err_path(), "r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(err_pos)
                    for line in fh.readlines():
                        line = line.strip()
                        if line:
                            errs.append(line)
                            self.add_log("ffmpeg: " + line)
                    err_pos = fh.tell()
            except OSError:
                pass

        def alive():
            if self.popen is not None:
                return self.popen.poll() is None
            try:
                return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
            except psutil.Error:
                return False

        slow_since = None
        reason = None
        try:
            while reason is None:
                time.sleep(1)
                read_err()
                if self.agent.detaching:
                    reason = "detached"
                    break
                if self._norm_recheck and self.checked_path:
                    self._norm_recheck = False
                    threading.Thread(target=self._resolve_play, args=(self.checked_path, dict(self.cfg), True),
                                     daemon=True).start()
                if not alive():
                    rc = self.popen.returncode if self.popen is not None else None
                    dur = (self.file_info or {}).get("duration") or 0
                    finished_ok = (rc == 0) or (rc is None and dur and last["out_us"] / 1e6 >= dur - 3)
                    reason = "ended" if finished_ok and not cfg.get("loop") else "crash"
                    break
                if self.dead:
                    reason = "dead"
                elif not self.cfg.get("enabled"):
                    reason = "stopped"
                elif self._restart_requested:
                    reason = "cfg"
                elif end_at and now_ts() >= end_at:
                    reason = "timeup"
                if reason:
                    break
                now = time.time()
                if last["progress"]:
                    if self.state != "live":
                        if not self.live_since:
                            self.live_since = now_ts()
                            self.agent.set_runtime(self.sid, live_since=self.live_since)
                        self._set("live", "Đang live")
                        if self.restarts and not adopted:
                            self._event("info", "Luồng đã phát lại bình thường")
                    if now - last["progress"] > STALL_SECONDS:
                        reason = "stall"
                    elif now - t0 > START_GRACE and self.speed is not None and self.speed < SLOW_SPEED:
                        slow_since = slow_since or now
                        if now - slow_since > SLOW_SECONDS:
                            reason = "slow"
                    else:
                        slow_since = None
                elif now - t0 > START_GRACE:
                    reason = "stall"
        finally:
            stop_rx.set()
            rx_thread.join(3)  # chờ nhả hẳn cổng UDP
            sock.close()
        read_err()
        if reason == "detached":
            return reason
        if reason not in ("ended", "crash"):
            self._kill()
        else:
            with self.lock:
                self.proc = self.popen = None
            self.agent.set_runtime(self.sid, pid=None)
        if reason == "crash":
            rc = proc and getattr(self.popen, "returncode", None)
            self.add_log("ffmpeg đã thoát" + (f" (mã {rc})" if rc is not None else ""))
            text = " ".join(errs).lower()
            if not last["progress"] and ("error opening output" in text or "connection refused" in text
                                         or "cannot open connection" in text or "timed out" in text):
                reason = "connect"
            elif "input/output error" in text or "broken pipe" in text or "connection reset" in text:
                reason = "dropped"
        return reason

    def _kill(self):
        with self.lock:
            p, po = self.proc, self.popen
            self.proc = self.popen = None
        if p is None:
            rt = self.agent.runtime(self.sid)
            p = find_process(rt.get("pid"), rt.get("ctime"), None)
        if p is not None:
            try:
                p.terminate()
                p.wait(5)
            except psutil.TimeoutExpired:
                try:
                    p.kill()
                except psutil.Error:
                    pass
            except psutil.Error:
                pass
        if po is not None:
            try:
                po.wait(1)
            except Exception:  # noqa
                pass
        if self.agent.runtime(self.sid).get("pid"):
            self.agent.set_runtime(self.sid, pid=None)
