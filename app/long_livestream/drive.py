"""Tải video từ Google Drive về bộ nhớ đệm của trạm.

- Mỗi file chỉ tải một lần cho mỗi trạm (dùng chung cho mọi luồng cùng file).
- Tải tiếp từ chỗ dừng khi mạng rớt (HTTP Range).
- Kiểm tra dung lượng ổ trước khi tải, kiểm tra md5 sau khi tải.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import requests

log = logging.getLogger("drive")

API_BASE = os.environ.get("LONG_DRIVE_API", "https://www.googleapis.com/drive/v3/files")
PUBLIC_DL = os.environ.get("LONG_DRIVE_PUBLIC", "https://drive.usercontent.google.com/download")
CHUNK = 1024 * 1024
DISK_RESERVE = 1 * 1024 ** 3  # luôn chừa lại 1 GB


class DriveError(Exception):
    def __init__(self, msg, retry_after=60):
        super().__init__(msg)
        self.msg = msg
        self.retry_after = retry_after


def parse_file_id(link: str):
    link = (link or "").strip()
    for pat in (r"/file/d/([A-Za-z0-9_\-]{10,})", r"[?&]id=([A-Za-z0-9_\-]{10,})", r"/d/([A-Za-z0-9_\-]{10,})"):
        m = re.search(pat, link)
        if m:
            return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_\-]{20,}", link):
        return link
    return None


def local_path_from_link(link: str):
    link = (link or "").strip()
    if link.startswith("file://"):
        return link[7:]
    return None


def find_tool(name: str):
    exe = name + (".exe" if sys.platform.startswith("win") else "")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for d in (os.path.join(here, "tools"), os.path.join(os.path.dirname(here), "tools"),
              os.path.join(os.getcwd(), "tools")):
        p = os.path.join(d, exe)
        if os.path.exists(p):
            return p
    return shutil.which(name)


def probe(path: str):
    """Đọc thông số file bằng ffprobe. Trả về dict hoặc None nếu không có ffprobe."""
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height,avg_frame_rate,bit_rate:format=duration,bit_rate",
             "-of", "json", path],
            capture_output=True, text=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(out.stdout or "{}")
    except Exception as e:  # noqa
        log.warning("ffprobe lỗi: %s", e)
        return None
    info = {"vcodec": None, "acodec": None, "width": None, "height": None, "fps": None,
            "duration": None, "bitrate": None}
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info["vcodec"]:
            info["vcodec"] = s.get("codec_name")
            info["width"], info["height"] = s.get("width"), s.get("height")
            fr = s.get("avg_frame_rate") or "0/1"
            try:
                a, b = fr.split("/")
                info["fps"] = round(float(a) / float(b), 2) if float(b) else None
            except ValueError:
                pass
        elif s.get("codec_type") == "audio" and not info["acodec"]:
            info["acodec"] = s.get("codec_name")
    fmt = data.get("format", {})
    try:
        info["duration"] = float(fmt.get("duration")) if fmt.get("duration") else None
        info["bitrate"] = int(fmt.get("bit_rate")) if fmt.get("bit_rate") else None
    except ValueError:
        pass
    return info


def check_compat(info):
    """Trả về (ok, lời nhắn). Phát kiểu không encode lại cần H.264 + AAC/MP3."""
    if info is None:
        return True, "Không có ffprobe nên chưa kiểm tra được định dạng file"
    if not info["vcodec"]:
        return False, "File không có hình (video)"
    if info["vcodec"] != "h264":
        return False, f"Video đang là {info['vcodec']}, cần H.264 để phát lên YouTube"
    if info["acodec"] and info["acodec"] not in ("aac", "mp3"):
        return False, f"Âm thanh đang là {info['acodec']}, cần AAC"
    if not info["acodec"]:
        return True, "File không có âm thanh"
    return True, ""


class Downloader:
    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._locks = {}
        self._glock = threading.Lock()
        self.active = set()  # file id đang tải
        self.progress = {}   # file id -> (đã tải, tổng)

    def _lock(self, fid):
        with self._glock:
            return self._locks.setdefault(fid, threading.Lock())

    def paths(self, fid):
        base = os.path.join(self.cache_dir, fid)
        return base + ".video", base + ".part", base + ".json"

    def cached_path(self, link):
        lp = local_path_from_link(link)
        if lp:
            return lp if os.path.exists(lp) else None
        fid = parse_file_id(link)
        if not fid:
            return None
        final, _, meta = self.paths(fid)
        return final if os.path.exists(final) and os.path.exists(meta) else None

    def ensure(self, link: str, api_key: str, stop_event: threading.Event):
        """Đảm bảo file có trong bộ nhớ đệm, trả về đường dẫn. Ném DriveError nếu lỗi."""
        lp = local_path_from_link(link)
        if lp:
            if not os.path.exists(lp):
                raise DriveError(f"Không thấy file trên máy: {lp}", 300)
            return lp
        fid = parse_file_id(link)
        if not fid:
            raise DriveError("Link Google Drive không đúng định dạng", 3600)
        final, part, meta_path = self.paths(fid)
        with self._lock(fid):
            if os.path.exists(final) and os.path.exists(meta_path):
                return final
            self.active.add(fid)
            try:
                self._download(fid, api_key, final, part, meta_path, stop_event)
            finally:
                self.active.discard(fid)
                self.progress.pop(fid, None)
            return final

    def _metadata(self, fid, api_key, sess):
        if not api_key:
            return {}
        r = sess.get(f"{API_BASE}/{fid}", params={"fields": "name,size,md5Checksum",
                                                  "supportsAllDrives": "true", "key": api_key}, timeout=30)
        if r.status_code == 404:
            raise DriveError("Không tìm thấy file. Kiểm tra link và quyền chia sẻ (Bất kỳ ai có đường liên kết)", 1800)
        if r.status_code in (400, 403):
            txt = r.text.lower()
            if "api key not valid" in txt or "keyinvalid" in txt:
                raise DriveError("Google API key không hợp lệ (xem phần Cài đặt)", 1800)
            if "quota" in txt or "ratelimit" in txt:
                raise DriveError("Google Drive đang giới hạn lượt truy cập, sẽ thử lại sau", 900)
            raise DriveError("Không đọc được file. Hãy chia sẻ ở chế độ 'Bất kỳ ai có đường liên kết'", 1800)
        r.raise_for_status()
        return r.json()

    def _download(self, fid, api_key, final, part, meta_path, stop_event):
        sess = requests.Session()
        try:
            meta = self._metadata(fid, api_key, sess)
        except requests.RequestException as e:
            raise DriveError(f"Lỗi mạng khi đọc thông tin file: {e}", 60)
        size = int(meta["size"]) if meta.get("size") else None
        md5 = meta.get("md5Checksum")

        have = os.path.getsize(part) if os.path.exists(part) else 0
        free = shutil.disk_usage(self.cache_dir).free
        if size and free < (size - have) + DISK_RESERVE:
            raise DriveError(
                f"Ổ cứng không đủ chỗ: cần {(size - have) / 1024**3:.1f} GB, còn trống {free / 1024**3:.1f} GB", 1800)

        if api_key:
            url = f"{API_BASE}/{fid}"
            params = {"alt": "media", "supportsAllDrives": "true", "acknowledgeAbuse": "true", "key": api_key}
        else:
            url = PUBLIC_DL
            params = {"id": fid, "export": "download", "confirm": "t"}

        attempts = 0
        log.info("Bắt đầu tải file %s (%s)", fid, f"{size / 1024**3:.2f} GB" if size else "chưa rõ dung lượng")
        while True:
            if stop_event.is_set():
                raise DriveError("Đã dừng", 0)
            have = os.path.getsize(part) if os.path.exists(part) else 0
            if size and have >= size:
                break
            headers = {"Range": f"bytes={have}-"} if have else {}
            try:
                with sess.get(url, params=params, headers=headers, stream=True, timeout=(20, 60)) as r:
                    ctype = r.headers.get("Content-Type", "")
                    if r.status_code == 416 and size and have >= size:
                        break
                    if r.status_code in (403, 429) or "text/html" in ctype:
                        body = r.text[:4000].lower() if "text/html" in ctype or r.status_code != 200 else ""
                        if "quota" in body or "too many users" in body or r.status_code == 429:
                            raise DriveError("Google Drive tạm khóa tải file này (vượt giới hạn tải). Sẽ tự thử lại sau 30 phút", 1800)
                        raise DriveError("Link không tải được: hãy chia sẻ file ở chế độ 'Bất kỳ ai có đường liên kết' "
                                         "hoặc nhập Google API key trong Cài đặt", 1800)
                    if r.status_code == 404:
                        raise DriveError("Không tìm thấy file trên Google Drive", 1800)
                    r.raise_for_status()
                    if r.status_code == 200 and have:
                        have = 0  # máy chủ không hỗ trợ tải tiếp, tải lại từ đầu
                    if not size:
                        cr = r.headers.get("Content-Range")
                        if cr and "/" in cr and cr.split("/")[-1].isdigit():
                            size = int(cr.split("/")[-1])
                        elif r.headers.get("Content-Length", "").isdigit():
                            size = have + int(r.headers["Content-Length"])
                        if size and shutil.disk_usage(self.cache_dir).free < (size - have) + DISK_RESERVE:
                            raise DriveError("Ổ cứng không đủ chỗ để tải file", 1800)
                    mode = "ab" if have else "wb"
                    with open(part, mode) as fh:
                        got = have
                        for chunk in r.iter_content(CHUNK):
                            if stop_event.is_set():
                                raise DriveError("Đã dừng", 0)
                            if chunk:
                                fh.write(chunk)
                                got += len(chunk)
                                self.progress[fid] = (got, size)
                    if not size:
                        size = got
                    attempts = 0
            except DriveError:
                raise
            except requests.RequestException as e:
                attempts += 1
                if attempts > 8:
                    raise DriveError(f"Mạng lỗi liên tục khi tải file: {e}", 300)
                wait = min(60, 2 ** attempts)
                log.warning("Tải file %s bị ngắt (%s), tải tiếp sau %ss", fid, e, wait)
                if stop_event.wait(wait):
                    raise DriveError("Đã dừng", 0)

        if md5:
            h = hashlib.md5()
            with open(part, "rb") as fh:
                for chunk in iter(lambda: fh.read(CHUNK * 4), b""):
                    h.update(chunk)
            if h.hexdigest() != md5:
                os.remove(part)
                raise DriveError("File tải về bị lỗi (sai md5), sẽ tải lại", 30)
        os.replace(part, final)
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump({"id": fid, "name": meta.get("name"), "size": size, "md5": md5,
                       "downloaded_at": time.time()}, fh)
        log.info("Tải xong file %s", fid)

    def cleanup(self, links_in_use):
        """Xóa file đệm không còn luồng nào dùng."""
        import hashlib as _h
        keep = {parse_file_id(l) for l in links_in_use if not local_path_from_link(l)}
        keep |= {"local_" + _h.sha1(os.path.abspath(local_path_from_link(l)).encode()).hexdigest()[:16]
                 for l in links_in_use if local_path_from_link(l)}
        removed = 0
        for name in os.listdir(self.cache_dir):
            fid = name.split(".")[0]
            if fid in keep or fid in self.active:
                continue
            try:
                os.remove(os.path.join(self.cache_dir, name))
                removed += 1
            except OSError:
                pass
        if removed:
            log.info("Đã dọn %d file đệm không còn dùng", removed)
        return removed
