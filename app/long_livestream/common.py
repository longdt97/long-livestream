"""Tiện ích dùng chung: thời gian giờ VN, mã hóa, che khóa luồng, ghi file an toàn, log."""
import base64
import hashlib
import json
import logging
import logging.handlers
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

YT_INGEST = {
    "primary": "rtmps://a.rtmps.youtube.com:443/live2",
    "backup": "rtmps://b.rtmps.youtube.com:443/live2?backup=1",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_ts() -> float:
    return utcnow().timestamp()


def parse_iso(s):
    if not s:
        return None
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def ingest_url(ingest: str, key: str) -> str:
    # Cho phép thử nghiệm bằng máy chủ RTMP riêng (biến môi trường), mặc định là YouTube
    override = os.environ.get("LONG_INGEST_OVERRIDE")
    if override:
        return override.rstrip("/") + "/" + key
    base = YT_INGEST.get(ingest, YT_INGEST["primary"])
    if "?" in base:
        path, q = base.split("?", 1)
        return f"{path}/{key}?{q}"
    return f"{base}/{key}"


def fernet_from_secret(secret: str) -> Fernet:
    k = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(k))


def enc(f: Fernet, text: str) -> str:
    return f.encrypt(text.encode("utf-8")).decode("ascii") if text else ""


def dec(f: Fernet, token: str) -> str:
    if not token:
        return ""
    try:
        return f.decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return ""


def load_or_create_secret(path: str) -> str:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    s = secrets.token_urlsafe(32)
    write_atomic(path, s)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return s


def write_atomic(path: str, text: str):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_json(path: str, obj):
    write_atomic(path, json.dumps(obj, ensure_ascii=False, indent=2))


def read_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


_KEY_RE = re.compile(r"(live2/)([A-Za-z0-9\-_]{4})[A-Za-z0-9\-_]+")


def mask_key(key: str) -> str:
    if not key:
        return ""
    return key[:4] + "••••" + key[-2:] if len(key) > 8 else "••••"


class KeyMasker(logging.Filter):
    """Che mọi khóa luồng xuất hiện trong log."""

    def __init__(self):
        super().__init__()
        self.keys = set()

    def add(self, key):
        if key and len(key) >= 6:
            self.keys.add(key)

    def clean(self, text: str) -> str:
        for k in self.keys:
            if k in text:
                text = text.replace(k, mask_key(k))
        return _KEY_RE.sub(lambda m: m.group(1) + m.group(2) + "••••", text)

    def filter(self, record):
        record.msg = self.clean(record.getMessage())
        record.args = ()
        return True


MASKER = KeyMasker()


def setup_logging(log_dir: str, name: str):
    os.makedirs(log_dir, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Giới hạn dung lượng log: 5 MB x 3 file
    fh = logging.handlers.RotatingFileHandler(
        os.path.join(log_dir, f"{name}.log"), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(MASKER)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.addFilter(MASKER)
    root.handlers = [fh, sh]
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)
