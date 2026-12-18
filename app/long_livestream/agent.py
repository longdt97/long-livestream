"""Trạm phát: chạy trên từng VPS, tự giữ danh sách luồng của mình và kết nối về trang điều khiển.

Nếu trang điều khiển bị sập, các luồng trên trạm vẫn chạy bình thường.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import platform
import signal
import socket
import sys
import threading
import time

import psutil
import requests
import websockets

from . import VERSION, updater
from .common import (dec, enc, fernet_from_secret, load_or_create_secret, read_json,
                     setup_logging, write_json)
from .drive import Downloader, find_tool
from .runner import StreamRunner

log = logging.getLogger("agent")
CLEANUP_EVERY = 600


class Agent:
    def __init__(self, panel_url, agent_id, token, data_dir):
        self.panel_url = panel_url.rstrip("/")
        self.agent_id = agent_id
        self.token = token
        self.data_dir = data_dir
        self.wire = fernet_from_secret(token)  # mã hóa khóa luồng khi gửi qua mạng
        self.local = fernet_from_secret(load_or_create_secret(os.path.join(data_dir, "secret.key")))
        self.state_path = os.path.join(data_dir, "streams.json")
        self.downloader = Downloader(os.path.join(data_dir, "cache"))
        self.run_dir = os.path.join(data_dir, "run")
        os.makedirs(self.run_dir, exist_ok=True)
        self.detaching = False
        self.updating = False
        self.runners = {}
        self.cfgs = {}
        self.runtimes = {}
        self.google_api_key = ""
        self.normalize_kbps = 6000
        self.lock = threading.RLock()
        self.outbox = []          # sự kiện chờ gửi (giữ lại khi mất kết nối)
        self.loop = None
        self._net = (time.time(), self._bytes_sent())
        self._up_mbps = 0.0
        psutil.cpu_percent(None)

    # ---------- lưu / đọc trạng thái ----------
    def load(self):
        st = read_json(self.state_path, {})
        self.google_api_key = dec(self.local, st.get("google_api_key_enc", ""))
        self.normalize_kbps = int(st.get("normalize_kbps") or 6000)
        self.runtimes = st.get("runtime", {})
        for sid, c in st.get("streams", {}).items():
            c = dict(c)
            c["key"] = dec(self.local, c.pop("key_enc", ""))
            self.cfgs[sid] = c
        for sid, c in self.cfgs.items():
            self._start_runner(c)
        log.info("Đã nạp %d luồng từ máy (chạy được cả khi chưa kết nối trang điều khiển)", len(self.cfgs))
        threading.Timer(25, self.sweep_orphans).start()

    def sweep_orphans(self):
        """Tắt các ffmpeg của trạm này mà không còn luồng nào quản lý (vd luồng bị xóa lúc trạm tắt)."""
        cache = os.path.abspath(self.downloader.cache_dir)
        with self.lock:
            known = {rt.get("pid") for sid, rt in self.runtimes.items() if sid in self.cfgs}
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if "ffmpeg" not in (p.info["name"] or "").lower() or p.info["pid"] in known:
                    continue
                if cache in " ".join(p.info["cmdline"] or []):
                    log.warning("Tắt ffmpeg mồ côi pid %s", p.info["pid"])
                    p.terminate()
            except psutil.Error:
                pass

    def save(self):
        with self.lock:
            streams = {}
            for sid, c in self.cfgs.items():
                c2 = {k: v for k, v in c.items() if k != "key"}
                c2["key_enc"] = enc(self.local, c.get("key", ""))
                streams[sid] = c2
            write_json(self.state_path, {
                "google_api_key_enc": enc(self.local, self.google_api_key),
                "normalize_kbps": self.normalize_kbps,
                "streams": streams,
                "runtime": {k: v for k, v in self.runtimes.items() if k in self.cfgs},
            })

    def runtime(self, sid):
        return dict(self.runtimes.get(sid, {}))

    def set_runtime(self, sid, **kw):
        with self.lock:
            self.runtimes.setdefault(sid, {}).update(kw)
            self.save()

    def mark_finished(self, sid):
        with self.lock:
            if sid in self.cfgs:
                self.cfgs[sid]["enabled"] = False
                self.runners[sid].update_config(self.cfgs[sid])
                self.save()
        self._queue({"type": "finished", "id": sid, "rev": self.cfgs.get(sid, {}).get("rev")})

    # ---------- nhận cấu hình từ trang điều khiển ----------
    def _start_runner(self, c):
        r = StreamRunner(self, c)
        self.runners[c["id"]] = r
        r.start()

    def apply_sync(self, msg):
        with self.lock:
            self.google_api_key = dec(self.wire, msg.get("google_api_key", "")) or ""
            self.normalize_kbps = int(msg.get("normalize_kbps") or 6000)
            incoming = {}
            for c in msg.get("streams", []):
                c = dict(c)
                c["key"] = dec(self.wire, c.pop("key_wire", ""))
                incoming[c["id"]] = c
            for sid in list(self.cfgs):
                if sid not in incoming:
                    self.runners.pop(sid).shutdown()
                    self.cfgs.pop(sid)
                    self.runtimes.pop(sid, None)
                    log.info("Đã xóa luồng %s khỏi trạm", sid)
            for sid, c in incoming.items():
                if sid in self.cfgs:
                    if self.cfgs[sid] != c:
                        self.cfgs[sid] = c
                        self.runners[sid].update_config(c)
                else:
                    self.cfgs[sid] = c
                    self._start_runner(c)
            self.save()
        self.cleanup()

    def cleanup(self):
        with self.lock:
            links = [c.get("drive_link", "") for c in self.cfgs.values()]
        try:
            self.downloader.cleanup(links)
        except Exception as e:  # noqa
            log.warning("Dọn ổ lỗi: %s", e)

    # ---------- báo cáo ----------
    def emit_event(self, level, sid, msg):
        self._queue({"type": "event", "level": level, "id": sid, "msg": msg, "ts": time.time()})

    def _queue(self, item):
        with self.lock:
            self.outbox.append(item)
            del self.outbox[:-200]

    @staticmethod
    def _bytes_sent():
        # bỏ qua card mạng nội bộ (loopback) để chỉ đo lưu lượng thật ra Internet
        total = 0
        for name, c in psutil.net_io_counters(pernic=True).items():
            n = name.lower()
            if n == "lo" or n.startswith("lo") or "loopback" in n:
                continue
            total += c.bytes_sent
        return total

    def stats(self):
        t, sent = time.time(), self._bytes_sent()
        t0, s0 = self._net
        if t - t0 >= 2:
            self._up_mbps = max(0.0, (sent - s0) * 8 / (t - t0) / 1e6)
            self._net = (t, sent)
        du = psutil.disk_usage(os.path.abspath(self.data_dir))
        vm = psutil.virtual_memory()
        return {
            "cpu": psutil.cpu_percent(None), "ram": vm.percent,
            "disk_free": du.free, "disk_total": du.total, "up_mbps": round(self._up_mbps, 2),
            "ffmpeg": bool(find_tool("ffmpeg")),
        }

    def status_msg(self):
        with self.lock:
            streams = [r.snapshot() for r in self.runners.values()]
        return {"type": "status", "streams": streams, "stats": self.stats(), "ts": time.time()}

    # ---------- kết nối trang điều khiển ----------
    def ws_url(self):
        u = self.panel_url
        if u.startswith("https://"):
            u = "wss://" + u[8:]
        elif u.startswith("http://"):
            u = "ws://" + u[7:]
        elif not u.startswith(("ws://", "wss://")):
            u = "ws://" + u
        return u + "/ws/agent"

    async def _session(self, ws):
        ch = json.loads(await ws.recv())
        if ch.get("type") != "challenge":
            raise RuntimeError("Trang điều khiển trả lời không đúng")
        proof = hmac.new(self.token.encode(), ch["nonce"].encode(), hashlib.sha256).hexdigest()
        await ws.send(json.dumps({
            "type": "hello", "id": self.agent_id, "proof": proof, "version": VERSION,
            "hostname": socket.gethostname(), "os": f"{platform.system()} {platform.release()}",
            "supervised": updater.supervised(), "notes": updater.pop_notes(self.data_dir),
        }))
        log.info("Đã kết nối trang điều khiển")

        async def sender():
            while True:
                with self.lock:
                    pending, self.outbox = self.outbox, []
                try:
                    for item in pending:
                        await ws.send(json.dumps(item))
                except Exception:
                    with self.lock:
                        self.outbox = pending + self.outbox
                    raise
                await ws.send(json.dumps(self.status_msg()))
                await asyncio.sleep(3)

        async def receiver():
            async for raw in ws:
                msg = json.loads(raw)
                t = msg.get("type")
                if t == "sync":
                    await asyncio.to_thread(self.apply_sync, msg)
                    await asyncio.to_thread(updater.mark_ok, self.data_dir)
                    await ws.send(json.dumps(self.status_msg()))
                elif t == "update" and not self.updating:
                    self.updating = True
                    try:
                        newv = await asyncio.to_thread(self.do_update, msg)
                    except Exception as e:  # noqa
                        self.updating = False
                        log.error("Cập nhật lỗi: %s", e)
                        await ws.send(json.dumps({"type": "update_result", "ok": False, "msg": str(e)}))
                    else:
                        await ws.send(json.dumps({"type": "update_result", "ok": True, "version": newv}))
                        await asyncio.sleep(0.5)
                        await asyncio.to_thread(self.exit_for_update)
                elif t == "get_log":
                    r = self.runners.get(msg.get("id"))
                    await ws.send(json.dumps({"type": "log", "req": msg.get("req"),
                                              "lines": list(r.logs) if r else []}))
                elif t == "rejected":
                    log.error("Trang điều khiển từ chối trạm: %s", msg.get("reason"))
                    raise PermissionError(msg.get("reason"))

        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for t in pending:
            t.cancel()
        for t in done:
            if t.exception():
                raise t.exception()

    async def connect_forever(self):
        delay = 2
        while True:
            try:
                async with websockets.connect(self.ws_url(), ping_interval=20, ping_timeout=20,
                                              max_size=8 * 1024 * 1024) as ws:
                    delay = 2
                    await self._session(ws)
            except PermissionError:
                delay = 60
            except Exception as e:
                log.warning("Mất kết nối trang điều khiển (%s). Luồng vẫn chạy, thử lại sau %ss",
                            type(e).__name__, delay)
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    async def housekeeping(self):
        while True:
            await asyncio.sleep(CLEANUP_EVERY)
            await asyncio.to_thread(self.cleanup)

    # ---------- cập nhật ----------
    def do_update(self, msg):
        ver, sha = msg.get("version"), msg.get("sha256")
        if not updater.supervised():
            raise RuntimeError("Trạm đang chạy không qua run.py nên không tự cập nhật được. "
                               "Hãy chạy lại bằng chay_tram.bat / install_ubuntu.sh bản mới")
        base = self.panel_url
        if base.startswith("wss://"):
            base = "https://" + base[6:]
        elif base.startswith("ws://"):
            base = "http://" + base[5:]
        proof = hmac.new(self.token.encode(), f"update:{ver}".encode(), hashlib.sha256).hexdigest()
        path = os.path.join(self.data_dir, "update", "download.zip")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        h = hashlib.sha256()
        with requests.get(f"{base}/api/agent/update/{ver}.zip", stream=True, timeout=(15, 120),
                          headers={"X-Agent-Id": self.agent_id, "X-Agent-Proof": proof}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"Không tải được bản cập nhật (mã {r.status_code})")
            with open(path, "wb") as fh:
                for chunk in r.iter_content(1024 * 256):
                    fh.write(chunk)
                    h.update(chunk)
        if sha and h.hexdigest() != sha:
            raise RuntimeError("Gói cập nhật bị lỗi khi tải (sai sha256)")
        newv = updater.apply(path, self.data_dir)
        log.info("Đã cài bản %s, khởi động lại trạm (các luồng vẫn live)", newv)
        return newv

    def exit_for_update(self):
        """Thoát để run.py khởi động bản mới. KHÔNG tắt ffmpeg -> live không gián đoạn."""
        self.detaching = True
        time.sleep(2.5)
        self.save()
        logging.shutdown()
        os._exit(3)

    def shutdown(self):
        log.info("Đang tắt trạm, dừng các ffmpeg...")
        for r in list(self.runners.values()):
            r.dead = True
            r._kill()


def _single_instance(data_dir):
    """Chỉ cho một trạm chạy trên mỗi thư mục dữ liệu, tránh phát trùng một luồng 2 lần."""
    fh = open(os.path.join(data_dir, "agent.lock"), "a+")
    try:
        if sys.platform.startswith("win"):
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Trạm phát đã đang chạy trên máy này (ở cửa sổ khác hoặc chạy nền). Không mở thêm để tránh phát trùng.")
        sys.exit(2)
    return fh


def run_agent(panel, agent_id, token, data_dir):
    os.makedirs(data_dir, exist_ok=True)
    _lock = _single_instance(data_dir)  # noqa: F841 (giữ khóa suốt thời gian chạy)
    setup_logging(os.path.join(data_dir, "logs"), "agent")
    conf_path = os.path.join(data_dir, "agent.json")
    conf = read_json(conf_path, {})
    if panel and agent_id and token:
        conf = {"panel": panel, "id": agent_id, "token": token}
        write_json(conf_path, conf)
        try:
            os.chmod(conf_path, 0o600)
        except OSError:
            pass
    if not conf.get("panel"):
        print("Lần chạy đầu cần: --panel <địa chỉ> --id <mã trạm> --token <mã bí mật> (lấy ở trang điều khiển)")
        sys.exit(1)
    if not find_tool("ffmpeg"):
        log.error("Không tìm thấy ffmpeg! Windows: đặt ffmpeg.exe và ffprobe.exe vào thư mục tools. "
                  "Ubuntu: sudo apt install ffmpeg")
    agent = Agent(conf["panel"], conf["id"], conf["token"], data_dir)
    agent.load()

    def _stop(*_):
        agent.shutdown()
        os._exit(0)

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    async def main():
        agent.loop = asyncio.get_running_loop()
        await asyncio.gather(agent.connect_forever(), agent.housekeeping())

    asyncio.run(main())
