"""Áp dụng bản cập nhật (dùng chung cho trạm và trang điều khiển).

Quy ước thư mục (trong thư mục dữ liệu, vd data_agent/update/):
- backup/        bản sao các file của phiên bản cũ (để quay về nếu bản mới lỗi)
- pending.json   đang thử bản mới: {"from","to","ts","attempts","ok"}
- rollback.json  ghi chú: đã quay về bản cũ (run.py ghi)
- last.json      ghi chú: đã cập nhật thành công
run.py (bộ giám sát) đọc các file này nên KHÔNG được đổi định dạng tùy tiện.
"""
import json
import os
import re
import shutil
import time
import zipfile

from . import VERSION

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANAGED = ["long_livestream", "run.py", "requirements.txt", "README.md", "CHANGELOG.md", "install_ubuntu.sh",
           "chay_panel.bat", "chay_tram.bat", "tram_nen.bat", "panel_nen.bat", "cai_tu_chay_windows.bat",
           os.path.join("tools", "HUONG_DAN_FFMPEG.txt")]


class UpdateError(Exception):
    pass


def vtuple(v):
    nums = re.findall(r"\d+", str(v or "0"))[:3]
    return tuple(int(x) for x in nums) + (0,) * (3 - len(nums))


def is_newer(a, b):
    return vtuple(a) > vtuple(b)


def supervised():
    return os.environ.get("LONG_SUPERVISED") == "1"


def _upd(data_dir, *p):
    return os.path.join(os.path.abspath(data_dir), "update", *p)


def read_version(root):
    try:
        with open(os.path.join(root, "long_livestream", "__init__.py"), encoding="utf-8") as fh:
            m = re.search(r'VERSION\s*=\s*"([^"]+)"', fh.read())
            return m.group(1) if m else None
    except OSError:
        return None


def _safe_extract(zip_path, dest):
    dest = os.path.abspath(dest)
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            target = os.path.abspath(os.path.join(dest, info.filename))
            if not (target == dest or target.startswith(dest + os.sep)):
                raise UpdateError("Gói cập nhật có đường dẫn không hợp lệ")
        z.extractall(dest)
    for dirpath, dirnames, filenames in os.walk(dest):
        if os.path.exists(os.path.join(dirpath, "long_livestream", "__init__.py")):
            return dirpath
    raise UpdateError("Gói cập nhật không đúng cấu trúc")


def apply(zip_path, data_dir):
    """Thay code bằng phiên bản trong zip, giữ bản cũ để quay về. Trả về phiên bản mới."""
    stage = _upd(data_dir, "stage")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    root = _safe_extract(zip_path, stage)
    newv = read_version(root)
    if not newv:
        raise UpdateError("Không đọc được số phiên bản trong gói cập nhật")
    # kiểm tra cú pháp toàn bộ code mới trước khi thay
    for dirpath, _, files in os.walk(os.path.join(root, "long_livestream")):
        for f in files:
            if f.endswith(".py"):
                fp = os.path.join(dirpath, f)
                try:
                    with open(fp, encoding="utf-8") as fh:
                        compile(fh.read(), fp, "exec")
                except (SyntaxError, UnicodeDecodeError) as e:
                    raise UpdateError(f"Code bản mới bị lỗi ({f}): {e}")
    backup = _upd(data_dir, "backup")
    shutil.rmtree(backup, ignore_errors=True)
    os.makedirs(backup)
    for m in MANAGED:
        src = os.path.join(APP_DIR, m)
        dst = os.path.join(backup, m)
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        elif os.path.exists(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    for m in MANAGED:
        new = os.path.join(root, m)
        cur = os.path.join(APP_DIR, m)
        if not os.path.exists(new):
            continue
        if os.path.isdir(new):
            shutil.rmtree(cur, ignore_errors=True)
            shutil.copytree(new, cur, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            os.makedirs(os.path.dirname(cur), exist_ok=True)
            shutil.copy2(new, cur)
    _write(_upd(data_dir, "pending.json"),
           {"from": VERSION, "to": newv, "ts": time.time(), "attempts": 0, "ok": False})
    shutil.rmtree(stage, ignore_errors=True)
    return newv


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def mark_ok(data_dir):
    """Gọi khi bản mới đã chạy ổn (trạm kết nối được trang điều khiển / panel đã mở)."""
    p = _read(_upd(data_dir, "pending.json"))
    if p and p.get("to") == VERSION:
        _write(_upd(data_dir, "last.json"), {"from": p.get("from"), "to": VERSION, "ts": time.time()})
        try:
            os.remove(_upd(data_dir, "pending.json"))
        except OSError:
            pass


def pop_notes(data_dir):
    """Lấy (và xóa) ghi chú cập nhật/quay về để báo lên trang điều khiển."""
    notes = {}
    for name in ("last", "rollback"):
        path = _upd(data_dir, f"{name}.json")
        d = _read(path)
        if d:
            notes[name] = d
            try:
                os.remove(path)
            except OSError:
                pass
    return notes
