"""Chuẩn hóa file video cho live YouTube (làm một lần, lưu lại để dùng mãi).

Đầu ra: H.264 bitrate đều (mặc định 6 Mbps), keyframe 2 giây, yuv420p,
AAC 320 kbps 48 kHz, độ dài tiếng = độ dài hình (điểm nối khi lặp không bị chồng tiếng).
Chạy ở mức ưu tiên thấp để không ảnh hưởng các luồng đang live.
"""
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading

from .drive import find_tool, probe

log = logging.getLogger("normalize")
IS_WIN = sys.platform.startswith("win")
AUDIO_KBPS = 320
_SEM = threading.Semaphore(1)  # mỗi trạm chỉ chuẩn hóa 1 file một lúc

# Ngưỡng cảnh báo bitrate (kbps) theo độ phân giải và fps, gần với mức YouTube khuyên dùng
LIMITS = [  # (chiều cao tối đa, giới hạn 30fps, giới hạn 60fps)
    (480, 2500, 4000), (720, 6000, 9000), (1080, 9000, 12000), (1440, 16000, 24000), (2160, 35000, 51000),
]


def bitrate_limit(info):
    h = (info or {}).get("height") or 1080
    fps = (info or {}).get("fps") or 30
    for maxh, l30, l60 in LIMITS:
        if h <= maxh:
            return l60 if fps > 40 else l30
    return LIMITS[-1][2]


def effective_target(target_kbps, info):
    """Không chuẩn hóa lên cao hơn mức hợp lý cho độ phân giải nhỏ."""
    lim = bitrate_limit(info)
    return int(min(target_kbps, lim))


def keyframe_gap(path, seconds=90):
    """Khoảng cách lớn nhất giữa 2 keyframe trong 90 giây đầu (giây). None nếu không đo được."""
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
             "-show_entries", "frame=pts_time,best_effort_timestamp_time", "-of", "csv=p=0",
             "-read_intervals", f"%+{seconds}", path],
            capture_output=True, text=True, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        ts = []
        for line in out.splitlines():
            for part in line.split(","):
                try:
                    ts.append(float(part))
                    break
                except ValueError:
                    continue
        ts = sorted(set(ts))
        if len(ts) < 2:
            return float(seconds) if ts else None
        return max(b - a for a, b in zip(ts, ts[1:]))
    except Exception as e:  # noqa
        log.warning("Không đo được keyframe: %s", e)
        return None


def analyze(path, info, target_kbps):
    """Trả về danh sách lý do cần chuẩn hóa (rỗng = file đã ổn)."""
    reasons = []
    if not info:
        return reasons
    if info.get("vcodec") != "h264":
        reasons.append(f"video {info.get('vcodec')} → H.264")
    if info.get("acodec") and info.get("acodec") != "aac":
        reasons.append(f"âm thanh {info.get('acodec')} → AAC")
    br = (info.get("bitrate") or 0) / 1000
    tgt = effective_target(target_kbps, info)
    if br and br > tgt * 1.2:
        reasons.append(f"bitrate {br / 1000:.1f} → {tgt / 1000:.1f} Mbps")
    gap = keyframe_gap(path)
    if gap and gap > 4.2:
        reasons.append(f"keyframe {gap:.0f}s → 2s")
    return reasons


def out_paths(cache_dir, src, target_kbps):
    base = os.path.basename(src).split(".")[0]
    if not base or os.path.dirname(os.path.abspath(src)) != os.path.abspath(cache_dir):
        base = "local_" + hashlib.sha1(os.path.abspath(src).encode()).hexdigest()[:16]
    tag = f"{base}.norm{target_kbps}"
    return os.path.join(cache_dir, tag + ".mp4"), os.path.join(cache_dir, tag + ".json")


def normalize(src, dst, target_kbps, info, progress, stop_event):
    """Chuyển đổi src -> dst. progress(phần trăm). Ném RuntimeError nếu lỗi."""
    ffmpeg = find_tool("ffmpeg")
    tgt = effective_target(target_kbps, info)
    fps = (info or {}).get("fps") or 30
    gop = max(1, int(round(fps * 2)))
    dur = (info or {}).get("duration") or 0
    tmp = dst + ".tmp.mp4"
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-i", src,
           "-map", "0:v:0", "-c:v", "libx264", "-preset", "veryfast",
           "-b:v", f"{tgt}k", "-maxrate", f"{tgt}k", "-bufsize", f"{tgt * 2}k",
           "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-pix_fmt", "yuv420p",
           "-profile:v", "high"]
    if (info or {}).get("acodec"):
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ar", "48000", "-ac", "2",
                "-af", "apad", "-shortest"]
    cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", tmp]
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
              encoding="utf-8", errors="replace")
    if IS_WIN:
        kw["creationflags"] = 0x00004000 | 0x08000000  # BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW
    else:
        kw["preexec_fn"] = lambda: os.nice(10)
    with _SEM:
        if stop_event.is_set():
            raise RuntimeError("Đã dừng")
        log.info("Chuẩn hóa %s -> %d kbps", os.path.basename(src), tgt)
        p = subprocess.Popen(cmd, **kw)
        err_lines = []
        threading.Thread(target=lambda: err_lines.extend(p.stderr.read().splitlines()[-10:]), daemon=True).start()
        for line in p.stdout:
            if stop_event.is_set():
                p.kill()
                break
            k, _, v = line.strip().partition("=")
            if k == "out_time_us" and dur:
                try:
                    progress(min(99.0, int(v) / 1e6 / dur * 100))
                except ValueError:
                    pass
        p.wait()
        if stop_event.is_set():
            _rm(tmp)
            raise RuntimeError("Đã dừng")
        if p.returncode != 0 or not os.path.exists(tmp):
            _rm(tmp)
            raise RuntimeError("Chuẩn hóa lỗi: " + " ".join(err_lines)[-300:])
    os.replace(tmp, dst)
    progress(100.0)
    return probe(dst)


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def read_meta(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_meta(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
