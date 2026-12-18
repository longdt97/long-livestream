"""Trang điều khiển chung: quản lý nhiều VPS (trạm phát) và toàn bộ luồng live."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from . import APP_NAME, VERSION, updater
from .release import ReleaseManager
from .common import (VN_TZ, dec, enc, fernet_from_secret, load_or_create_secret, mask_key,
                     setup_logging)
from .drive import local_path_from_link, parse_file_id
from .normalize import bitrate_limit

log = logging.getLogger("panel")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SESSION_DAYS = 30
OFFLINE_ALERT_AFTER = 30


# ======================= Lưu trữ =======================
class Store:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.data_dir = data_dir
        self.f = fernet_from_secret(load_or_create_secret(os.path.join(data_dir, "secret.key")))
        self.db = sqlite3.connect(os.path.join(data_dir, "panel.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS sessions(h TEXT PRIMARY KEY, expires REAL);
            CREATE TABLE IF NOT EXISTS agents(id TEXT PRIMARY KEY, name TEXT, token_enc TEXT, created_at REAL,
                last_seen REAL, hostname TEXT, os TEXT, version TEXT);
            CREATE TABLE IF NOT EXISTS streams(id TEXT PRIMARY KEY, name TEXT, channel TEXT, agent_id TEXT,
                key_enc TEXT, drive_link TEXT, ingest TEXT, loop INTEGER, max_minutes INTEGER,
                schedule_utc TEXT, enabled INTEGER, rev INTEGER, created_at REAL, updated_at REAL);
            CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, level TEXT,
                agent_id TEXT, stream_id TEXT, msg TEXT, seen INTEGER DEFAULT 0);
            """)
            for table, col, decl in (("streams", "normalize", "INTEGER DEFAULT 1"),
                                     ("streams", "target_kbps", "INTEGER DEFAULT 0"),
                                     ("agents", "upload_mbps", "REAL DEFAULT 0")):
                cols = [r[1] for r in self.db.execute(f"PRAGMA table_info({table})").fetchall()]
                if col not in cols:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            self.db.commit()

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def get(self, k, default=""):
        r = self.q("SELECT v FROM settings WHERE k=?", (k,))
        return r[0]["v"] if r else default

    def put(self, k, v):
        self.x("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    # --- mật khẩu ---
    def set_password(self, pw):
        salt = secrets.token_bytes(16)
        h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
        self.put("pw", salt.hex() + ":" + h.hex())
        self.x("DELETE FROM sessions")

    def check_password(self, pw):
        v = self.get("pw")
        if not v:
            return False
        salt, h = v.split(":")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(got.hex(), h)

    # --- phiên đăng nhập ---
    def new_session(self):
        tok = secrets.token_urlsafe(32)
        self.x("INSERT INTO sessions(h,expires) VALUES(?,?)",
               (hashlib.sha256(tok.encode()).hexdigest(), time.time() + SESSION_DAYS * 86400))
        return tok

    def valid_session(self, tok):
        if not tok:
            return False
        r = self.q("SELECT expires FROM sessions WHERE h=?", (hashlib.sha256(tok.encode()).hexdigest(),))
        return bool(r) and r[0]["expires"] > time.time()

    def drop_session(self, tok):
        if tok:
            self.x("DELETE FROM sessions WHERE h=?", (hashlib.sha256(tok.encode()).hexdigest(),))

    def agent_token(self, agent_id):
        r = self.q("SELECT token_enc FROM agents WHERE id=?", (agent_id,))
        return dec(self.f, r[0]["token_enc"]) if r else ""

    def alert(self, level, msg, agent_id=None, stream_id=None):
        self.x("INSERT INTO alerts(ts,level,agent_id,stream_id,msg) VALUES(?,?,?,?,?)",
               (time.time(), level, agent_id, stream_id, msg))
        self.x("DELETE FROM alerts WHERE id NOT IN (SELECT id FROM alerts ORDER BY id DESC LIMIT 1000)")


# ======================= Kết nối trạm =======================
class AgentConn:
    def __init__(self, ws, agent_id, token):
        self.ws = ws
        self.id = agent_id
        self.wire = fernet_from_secret(token)
        self.status = {}
        self.stats = {}
        self.connected_at = time.time()
        self.waiters = {}
        self.send_lock = asyncio.Lock()
        self.version = ""
        self.supervised = False
        self.rolled_back = False

    async def send(self, obj):
        async with self.send_lock:
            await self.ws.send_text(json.dumps(obj))


class Hub:
    def __init__(self, store: Store):
        self.store = store
        self.conns = {}
        self.offline_alerted = set()

    def stream_rows(self, agent_id=None):
        if agent_id:
            return self.store.q("SELECT * FROM streams WHERE agent_id=? ORDER BY created_at", (agent_id,))
        return self.store.q("SELECT * FROM streams ORDER BY created_at")

    async def sync(self, agent_id):
        c = self.conns.get(agent_id)
        if not c:
            return
        api_key = dec(self.store.f, self.store.get("google_api_key_enc"))
        streams = []
        for s in self.stream_rows(agent_id):
            streams.append({
                "id": s["id"], "rev": s["rev"], "name": s["name"],
                "key_wire": enc(c.wire, dec(self.store.f, s["key_enc"])),
                "drive_link": s["drive_link"], "ingest": s["ingest"], "loop": bool(s["loop"]),
                "max_minutes": s["max_minutes"] or 0, "schedule_utc": s["schedule_utc"],
                "enabled": bool(s["enabled"]), "normalize": bool(s["normalize"]),
                "target_kbps": s["target_kbps"] or 0,
            })
        try:
            await c.send({"type": "sync", "streams": streams, "google_api_key": enc(c.wire, api_key),
                          "normalize_kbps": int(self.store.get("normalize_kbps") or 6000)})
        except Exception as e:  # noqa
            log.warning("Gửi cấu hình tới %s lỗi: %s", agent_id, e)

    async def sync_all(self):
        for aid in list(self.conns):
            await self.sync(aid)

    async def request_log(self, agent_id, stream_id):
        c = self.conns.get(agent_id)
        if not c:
            return None
        req = secrets.token_hex(6)
        fut = asyncio.get_running_loop().create_future()
        c.waiters[req] = fut
        await c.send({"type": "get_log", "id": stream_id, "req": req})
        try:
            return await asyncio.wait_for(fut, 6)
        except asyncio.TimeoutError:
            return None
        finally:
            c.waiters.pop(req, None)

    async def watch_offline(self):
        while True:
            await asyncio.sleep(10)
            now = time.time()
            for a in self.store.q("SELECT * FROM agents"):
                if a["id"] in self.conns:
                    continue
                if a["last_seen"] and now - a["last_seen"] > OFFLINE_ALERT_AFTER and a["id"] not in self.offline_alerted:
                    n = len(self.store.q("SELECT id FROM streams WHERE agent_id=? AND enabled=1", (a["id"],)))
                    self.store.alert("error", f"VPS \"{a['name']}\" mất kết nối"
                                     + (f" ({n} luồng đang bật trên VPS này)" if n else ""), a["id"])
                    self.offline_alerted.add(a["id"])


# ======================= Ứng dụng web =======================
def create_app(data_dir):
    store = Store(data_dir)
    hub = Hub(store)
    rm = ReleaseManager(store, hub, data_dir)
    app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)
    fails = {}

    def require(request: Request):
        if not store.valid_session(request.cookies.get("lls")):
            raise HTTPException(401, "Chưa đăng nhập")

    def _heal_scripts():
        """Máy cập nhật từ bản cũ (<=1.2) chưa có thư mục scripts: lấy từ gói cập nhật đã tải."""
        import zipfile
        sd = os.path.join(updater.APP_DIR, "scripts")
        if os.path.isdir(sd):
            return
        z = os.path.join(data_dir, "updates", f"long-livestream-{VERSION}.zip")
        if not os.path.exists(z):
            return
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                if "/app/scripts/" in "/" + n and not n.endswith("/"):
                    os.makedirs(sd, exist_ok=True)
                    with open(os.path.join(sd, os.path.basename(n)), "wb") as fh:
                        fh.write(zf.read(n))
        log.info("Đã bổ sung thư mục scripts từ gói cập nhật")

    @app.on_event("startup")
    async def _startup():
        try:
            _heal_scripts()
        except Exception as e:  # noqa
            log.warning("Không bổ sung được scripts: %s", e)
        asyncio.create_task(hub.watch_offline())
        asyncio.create_task(rm.loop())
        updater.mark_ok(data_dir)
        notes = updater.pop_notes(data_dir)
        if notes.get("last"):
            store.alert("info", f"Trang điều khiển đã cập nhật lên v{VERSION}")
        if notes.get("rollback"):
            rb = notes["rollback"]
            store.alert("error", f"Trang điều khiển: bản v{rb.get('failed')} lỗi nên đã tự quay về v{rb.get('back_to')}")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/")
    async def index():
        return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-store"})

    # ---------- đăng nhập ----------
    @app.get("/api/me")
    async def me(request: Request):
        return {"setup_needed": not store.get("pw"),
                "logged_in": store.valid_session(request.cookies.get("lls")),
                "version": VERSION}

    def _login_resp(request):
        tok = store.new_session()
        resp = JSONResponse({"ok": True})
        resp.set_cookie("lls", tok, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
        return resp

    @app.post("/api/setup")
    async def setup(request: Request, body: dict):
        if store.get("pw"):
            raise HTTPException(400, "Đã có mật khẩu")
        pw = body.get("password", "")
        if len(pw) < 8:
            raise HTTPException(400, "Mật khẩu cần ít nhất 8 ký tự")
        store.set_password(pw)
        return _login_resp(request)

    @app.post("/api/login")
    async def login(request: Request, body: dict):
        ip = request.client.host if request.client else "?"
        n, until = fails.get(ip, (0, 0))
        if until > time.time():
            raise HTTPException(429, f"Sai quá nhiều lần, thử lại sau {int(until - time.time()) // 60 + 1} phút")
        if not store.check_password(body.get("password", "")):
            n += 1
            fails[ip] = (n, time.time() + 600 if n >= 5 else 0)
            await asyncio.sleep(1)
            raise HTTPException(401, "Sai mật khẩu")
        fails.pop(ip, None)
        return _login_resp(request)

    @app.post("/api/logout")
    async def logout(request: Request):
        store.drop_session(request.cookies.get("lls"))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("lls")
        return resp

    @app.post("/api/password")
    async def change_pw(request: Request, body: dict):
        require(request)
        if not store.check_password(body.get("old", "")):
            raise HTTPException(400, "Mật khẩu cũ không đúng")
        if len(body.get("new", "")) < 8:
            raise HTTPException(400, "Mật khẩu mới cần ít nhất 8 ký tự")
        store.set_password(body["new"])
        return _login_resp(request)

    # ---------- băng thông ----------
    def _default_kbps():
        return int(store.get("normalize_kbps") or 6000)

    def _planned_kbps(s, st=None):
        """Bitrate dự kiến của một luồng (kbps), kể cả phần dư cho giao thức (~5%)."""
        if st is None:
            c = hub.conns.get(s["agent_id"])
            st = (c.status.get(s["id"]) if c else None) or {}
        info = st.get("file_info") or {}
        if info.get("bitrate"):
            kb = info["bitrate"] / 1000
        elif s["normalize"]:
            kb = s["target_kbps"] or _default_kbps()
        else:
            return 0
        return kb * 1.05

    def _agent_load(aid, extra=None, exclude=None):
        total = 0.0
        for s in store.q("SELECT * FROM streams WHERE agent_id=? AND enabled=1", (aid,)):
            if s["id"] != exclude:
                total += _planned_kbps(s)
        if extra:
            total += extra
        return total / 1000

    def _bw_warning(aid, extra_kbps, exclude=None):
        a = store.q("SELECT name, upload_mbps FROM agents WHERE id=?", (aid,))
        if not a or not a[0]["upload_mbps"]:
            return None
        load, cap = _agent_load(aid, extra_kbps, exclude), a[0]["upload_mbps"]
        if load > cap * 0.85:
            return (f"VPS \"{a[0]['name']}\" sẽ dùng khoảng {load:.1f} / {cap:.0f} Mbps upload (trên 85%). "
                    "Các luồng có thể bị giật. Nên chuyển luồng sang VPS khác hoặc giảm bitrate.")
        return None

    # ---------- trạng thái tổng ----------
    @app.get("/api/state")
    async def state(request: Request):
        require(request)
        now = time.time()
        agents = []
        streams_db = store.q("SELECT * FROM streams ORDER BY created_at")
        for a in store.q("SELECT * FROM agents ORDER BY created_at"):
            c = hub.conns.get(a["id"])
            mine = [s for s in streams_db if s["agent_id"] == a["id"]]
            agents.append({
                "id": a["id"], "name": a["name"], "online": bool(c), "hostname": a["hostname"],
                "os": a["os"], "version": a["version"], "last_seen": a["last_seen"],
                "outdated": rm.outdated(a["version"]), "supervised": c.supervised if c else None,
                "upload_mbps": a["upload_mbps"] or 0, "load_mbps": round(_agent_load(a["id"]), 1),
                "stats": c.stats if c else None,
                "streams": len(mine), "enabled": sum(1 for s in mine if s["enabled"]),
            })
        streams = []
        for s in streams_db:
            c = hub.conns.get(s["agent_id"])
            st = (c.status.get(s["id"]) if c else None) or {}
            if not c:
                state_code = "offline"
            elif not st:
                state_code = "syncing"
            else:
                state_code = st.get("state")
                if st.get("rev") != s["rev"]:
                    state_code = "syncing"
            sched = None
            if s["schedule_utc"]:
                sched = datetime.fromisoformat(s["schedule_utc"]).astimezone(VN_TZ).strftime("%Y-%m-%dT%H:%M")
            streams.append({
                "id": s["id"], "name": s["name"], "channel": s["channel"], "agent_id": s["agent_id"],
                "key_masked": mask_key(dec(store.f, s["key_enc"])), "drive_link": s["drive_link"],
                "ingest": s["ingest"], "loop": bool(s["loop"]), "max_minutes": s["max_minutes"],
                "schedule_vn": sched, "enabled": bool(s["enabled"]),
                "state": state_code, "message": st.get("message", ""), "speed": st.get("speed"),
                "bitrate_kbps": st.get("bitrate_kbps"), "live_since": st.get("live_since"),
                "restarts": st.get("restarts", 0), "download": st.get("download"),
                "file_info": st.get("file_info"), "normalize": bool(s["normalize"]),
                "target_kbps": s["target_kbps"] or 0, "normalized": st.get("normalized"),
                "norm_reasons": st.get("norm_reasons") or [], "norm_progress": st.get("norm_progress"),
                "norm_pending": st.get("norm_pending"), "norm_ready": st.get("norm_ready"),
                "source_bitrate": st.get("source_bitrate"),
                "high_bitrate": bool(st.get("file_info") and (st["file_info"].get("bitrate") or 0) / 1000
                                     > bitrate_limit(st["file_info"]) * 1.1),
            })
        alerts = store.q("SELECT * FROM alerts ORDER BY id DESC LIMIT 100")
        return {"now": now, "agents": agents, "streams": streams, "alerts": alerts, "update": rm.status(),
                "unseen": store.q("SELECT COUNT(*) n FROM alerts WHERE seen=0")[0]["n"],
                "has_api_key": bool(store.get("google_api_key_enc")), "normalize_kbps": _default_kbps(),
                "public_url": store.get("public_url")}

    # ---------- VPS / trạm ----------
    def _commands(request, aid, tok):
        base = (store.get("public_url") or str(request.base_url)).rstrip("/")
        return {
            "linux": f'curl -fsSL "{base}/cai/{aid}/{tok}.sh" | sudo bash',
            "windows": f'irm "{base}/cai/{aid}/{tok}.ps1" | iex',
        }

    @app.post("/api/agents")
    async def add_agent(request: Request, body: dict):
        require(request)
        name = (body.get("name") or "").strip() or "VPS"
        aid = "vps-" + secrets.token_hex(3)
        tok = secrets.token_urlsafe(24)
        store.x("INSERT INTO agents(id,name,token_enc,created_at) VALUES(?,?,?,?)",
                (aid, name, enc(store.f, tok), time.time()))
        return {"id": aid, "token": tok, "commands": _commands(request, aid, tok)}

    @app.put("/api/agents/{aid}")
    async def rename_agent(aid: str, request: Request, body: dict):
        require(request)
        if "name" in body:
            store.x("UPDATE agents SET name=? WHERE id=?", ((body.get("name") or "VPS").strip(), aid))
        if "upload_mbps" in body:
            try:
                up = float(body.get("upload_mbps") or 0)
                assert 0 <= up <= 100000
            except (ValueError, AssertionError):
                raise HTTPException(400, "Băng thông không hợp lệ")
            store.x("UPDATE agents SET upload_mbps=? WHERE id=?", (up, aid))
        return {"ok": True, "warning": _bw_warning(aid, 0)}

    @app.post("/api/agents/{aid}/token")
    async def new_token(aid: str, request: Request):
        require(request)
        if not store.q("SELECT id FROM agents WHERE id=?", (aid,)):
            raise HTTPException(404, "Không có VPS này")
        tok = secrets.token_urlsafe(24)
        store.x("UPDATE agents SET token_enc=? WHERE id=?", (enc(store.f, tok), aid))
        c = hub.conns.pop(aid, None)
        if c:
            await c.ws.close()
        return {"id": aid, "token": tok, "commands": _commands(request, aid, tok)}

    @app.delete("/api/agents/{aid}")
    async def del_agent(aid: str, request: Request):
        require(request)
        if store.q("SELECT id FROM streams WHERE agent_id=?", (aid,)):
            raise HTTPException(400, "VPS này còn luồng. Hãy xóa hoặc chuyển các luồng sang VPS khác trước")
        store.x("DELETE FROM agents WHERE id=?", (aid,))
        c = hub.conns.pop(aid, None)
        if c:
            await c.ws.close()
        return {"ok": True}

    # ---------- luồng ----------
    def _pick_agent():
        agents = store.q("SELECT id FROM agents")
        if not agents:
            raise HTTPException(400, "Chưa có VPS nào. Hãy thêm VPS trước")
        load = {a["id"]: 0 for a in agents}
        for s in store.q("SELECT agent_id FROM streams WHERE enabled=1"):
            if s["agent_id"] in load:
                load[s["agent_id"]] += 1
        online = [a for a in load if a in hub.conns] or list(load)
        caps = {a["id"]: a["upload_mbps"] or 0 for a in store.q("SELECT id, upload_mbps FROM agents")}
        with_cap = [a for a in online if caps.get(a)]
        if with_cap:  # ưu tiên VPS còn trống nhiều băng thông nhất
            return max(with_cap, key=lambda a: caps[a] - _agent_load(a))
        return min(online, key=lambda a: load[a])

    def _validate(body, sid=None):
        name = (body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "Chưa nhập tên luồng")
        link = (body.get("drive_link") or "").strip()
        if not (parse_file_id(link) or local_path_from_link(link)):
            raise HTTPException(400, "Link Google Drive không đúng định dạng")
        ingest = body.get("ingest", "primary")
        if ingest not in ("primary", "backup"):
            raise HTTPException(400, "Cổng phát không hợp lệ")
        try:
            mm = int(body.get("max_minutes") or 0)
            assert mm >= 0
        except (ValueError, AssertionError):
            raise HTTPException(400, "Thời gian live tối đa không hợp lệ")
        sched = None
        if body.get("schedule_vn"):
            try:
                d = datetime.fromisoformat(body["schedule_vn"]).replace(tzinfo=VN_TZ)
            except ValueError:
                raise HTTPException(400, "Giờ hẹn không hợp lệ")
            sched = d.astimezone(timezone.utc).isoformat()
        return name, link, ingest, mm, sched

    def _target(body):
        try:
            t = int(body.get("target_kbps") or 0)
            assert t == 0 or 1000 <= t <= 51000
            return t
        except (ValueError, AssertionError):
            raise HTTPException(400, "Bitrate chuẩn hóa phải từ 1000 đến 51000 kbps (để trống = mặc định)")

    def _check_key(key, ingest, agent_id, sid=None):
        warn = None
        for s in store.q("SELECT * FROM streams WHERE id!=?", (sid or "",)):
            if dec(store.f, s["key_enc"]) != key:
                continue
            if s["ingest"] == ingest:
                raise HTTPException(400, f"Khóa luồng này đã dùng ở luồng \"{s['name']}\" cùng cổng "
                                         f"{'dự phòng' if ingest == 'backup' else 'chính'}")
            if s["agent_id"] == agent_id:
                warn = ("Luồng chính và luồng dự phòng của cùng khóa đang nằm chung một VPS. "
                        "Nên đặt ở 2 VPS khác nhau để thực sự dự phòng.")
        return warn

    @app.post("/api/streams")
    async def add_stream(request: Request, body: dict):
        require(request)
        name, link, ingest, mm, sched = _validate(body)
        key = (body.get("key") or "").strip()
        if not key:
            raise HTTPException(400, "Chưa nhập khóa luồng")
        aid = body.get("agent_id") or "auto"
        if aid == "auto":
            aid = _pick_agent()
        elif not store.q("SELECT id FROM agents WHERE id=?", (aid,)):
            raise HTTPException(400, "VPS không tồn tại")
        warn = _check_key(key, ingest, aid)
        tk = _target(body)
        nz = 1 if body.get("normalize", True) else 0
        start_now = 1 if body.get("start_now", True) else 0
        if start_now and nz:
            warn = warn or _bw_warning(aid, (tk or _default_kbps()) * 1.05)
        sid = secrets.token_hex(4)
        now = time.time()
        store.x("""INSERT INTO streams(id,name,channel,agent_id,key_enc,drive_link,ingest,loop,max_minutes,
                   schedule_utc,enabled,rev,created_at,updated_at,normalize,target_kbps)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, name, (body.get("channel") or "").strip(), aid, enc(store.f, key), link, ingest,
                 1 if body.get("loop", True) else 0, mm, sched, start_now, 1, now, now, nz, tk))
        await hub.sync(aid)
        return {"id": sid, "agent_id": aid, "warning": warn}

    @app.put("/api/streams/{sid}")
    async def edit_stream(sid: str, request: Request, body: dict):
        require(request)
        rows = store.q("SELECT * FROM streams WHERE id=?", (sid,))
        if not rows:
            raise HTTPException(404, "Không có luồng này")
        old = rows[0]
        name, link, ingest, mm, sched = _validate(body, sid)
        key = (body.get("key") or "").strip() or dec(store.f, old["key_enc"])
        aid = body.get("agent_id") or old["agent_id"]
        if aid == "auto":
            aid = _pick_agent()
        warn = _check_key(key, ingest, aid, sid)
        tk = _target(body)
        nz = 1 if body.get("normalize", True) else 0
        if old["enabled"]:
            extra = (tk or _default_kbps()) * 1.05 if nz else _planned_kbps(old)
            warn = warn or _bw_warning(aid, extra, exclude=sid)
        store.x("""UPDATE streams SET name=?,channel=?,agent_id=?,key_enc=?,drive_link=?,ingest=?,loop=?,
                   max_minutes=?,schedule_utc=?,normalize=?,target_kbps=?,rev=rev+1,updated_at=? WHERE id=?""",
                (name, (body.get("channel") or "").strip(), aid, enc(store.f, key), link, ingest,
                 1 if body.get("loop", True) else 0, mm, sched, nz, tk, time.time(), sid))
        await hub.sync(aid)
        if aid != old["agent_id"]:
            await hub.sync(old["agent_id"])
        return {"ok": True, "warning": warn}

    async def _set_enabled(sid, val):
        rows = store.q("SELECT * FROM streams WHERE id=?", (sid,))
        if not rows:
            raise HTTPException(404, "Không có luồng này")
        warn = _bw_warning(rows[0]["agent_id"], _planned_kbps(rows[0]) or _default_kbps(), exclude=sid) if val else None
        store.x("UPDATE streams SET enabled=?, rev=rev+1, updated_at=? WHERE id=?", (val, time.time(), sid))
        await hub.sync(rows[0]["agent_id"])
        return {"ok": True, "warning": warn}

    @app.post("/api/streams/{sid}/start")
    async def start_stream(sid: str, request: Request):
        require(request)
        return await _set_enabled(sid, 1)

    @app.post("/api/streams/{sid}/stop")
    async def stop_stream(sid: str, request: Request):
        require(request)
        return await _set_enabled(sid, 0)

    @app.delete("/api/streams/{sid}")
    async def del_stream(sid: str, request: Request):
        require(request)
        rows = store.q("SELECT agent_id FROM streams WHERE id=?", (sid,))
        if not rows:
            raise HTTPException(404, "Không có luồng này")
        store.x("DELETE FROM streams WHERE id=?", (sid,))
        await hub.sync(rows[0]["agent_id"])
        return {"ok": True}

    @app.get("/api/streams/{sid}/log")
    async def stream_log(sid: str, request: Request):
        require(request)
        rows = store.q("SELECT agent_id FROM streams WHERE id=?", (sid,))
        if not rows:
            raise HTTPException(404, "Không có luồng này")
        lines = await hub.request_log(rows[0]["agent_id"], sid)
        if lines is None:
            raise HTTPException(503, "VPS đang mất kết nối nên chưa xem được log")
        return {"lines": lines}

    # ---------- cài đặt & cảnh báo ----------
    @app.put("/api/settings")
    async def settings(request: Request, body: dict):
        require(request)
        if "google_api_key" in body:
            k = (body.get("google_api_key") or "").strip()
            store.put("google_api_key_enc", enc(store.f, k) if k else "")
            await hub.sync_all()
        if "public_url" in body:
            store.put("public_url", (body.get("public_url") or "").strip().rstrip("/"))
        if "normalize_kbps" in body:
            try:
                nk = int(body.get("normalize_kbps") or 6000)
                assert 1000 <= nk <= 51000
            except (ValueError, AssertionError):
                raise HTTPException(400, "Bitrate chuẩn hóa phải từ 1000 đến 51000 kbps")
            store.put("normalize_kbps", str(nk))
            await hub.sync_all()
        recheck = False
        if "github_repo" in body:
            store.put("github_repo", (body.get("github_repo") or "").strip())
            recheck = True
        if "github_token" in body:
            t = (body.get("github_token") or "").strip()
            store.put("github_token_enc", enc(store.f, t) if t else "")
            recheck = True
        if recheck and rm.token():
            await rm.check()
        return {"ok": True}

    # ---------- cập nhật phiên bản ----------
    @app.post("/api/update/check")
    async def update_check(request: Request):
        require(request)
        await rm.check()
        if rm.error:
            raise HTTPException(400, rm.error)
        return rm.status()

    @app.post("/api/update/start")
    async def update_start(request: Request, body: dict):
        require(request)
        try:
            rm.start(body.get("agent_id"))
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    # ---------- cài trạm bằng một lệnh (VPS tải mọi thứ từ chính trang điều khiển) ----------
    def _check_install(aid, tok):
        real = store.agent_token(aid)
        if not real or not hmac.compare_digest(real, tok):
            raise HTTPException(404, "Không tìm thấy")

    def _pkg_path():
        import zipfile
        path = os.path.join(data_dir, "updates", f"goi-cai-{VERSION}.zip")
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for dirpath, dirnames, files in os.walk(updater.APP_DIR):
                    dirnames[:] = [d for d in dirnames if d != "__pycache__" and not d.startswith(".")]
                    rel = os.path.relpath(dirpath, updater.APP_DIR)
                    top = rel.split(os.sep)[0]
                    if rel != "." and top not in ("long_livestream", "scripts"):
                        continue
                    for f in files:
                        if rel == "." and f not in ("run.py", "requirements.txt"):
                            continue
                        full = os.path.join(dirpath, f)
                        z.write(full, os.path.join("app", os.path.relpath(full, updater.APP_DIR)))
            os.replace(tmp, path)
        return path

    def _script(name):
        with open(os.path.join(updater.APP_DIR, "scripts", name), encoding="utf-8-sig") as fh:
            return fh.read()

    @app.get("/cai/{aid}/{tok}.sh")
    async def install_sh(aid: str, tok: str, request: Request):
        _check_install(aid, tok)
        import shlex
        base = str(request.base_url).rstrip("/")
        head = (f"LL_MODE=agent\nLL_PANEL={shlex.quote(base)}\nLL_ID={shlex.quote(aid)}\n"
                f"LL_TOKEN={shlex.quote(tok)}\nLL_PACKAGE_URL={shlex.quote(f'{base}/cai/{aid}/{tok}/goi.zip')}\n"
                "export LL_MODE LL_PANEL LL_ID LL_TOKEN LL_PACKAGE_URL\n")
        body = _script("install.sh")
        if body.startswith("#!"):
            first, _, rest = body.partition("\n")
            body = first + "\n" + head + rest
        return Response(body, media_type="text/x-shellscript; charset=utf-8", headers={"Cache-Control": "no-store"})

    @app.get("/cai/{aid}/{tok}.ps1")
    async def install_ps1(aid: str, tok: str, request: Request):
        _check_install(aid, tok)
        base = str(request.base_url).rstrip("/")
        q = lambda v: "'" + v.replace("'", "''") + "'"
        head = (f"$Global:LL_Mode='agent'\r\n$Global:LL_Panel={q(base)}\r\n$Global:LL_AgentId={q(aid)}\r\n"
                f"$Global:LL_Token={q(tok)}\r\n$Global:LL_PackageUrl={q(f'{base}/cai/{aid}/{tok}/goi.zip')}\r\n")
        return Response(head + _script("caidat.ps1"), media_type="text/plain; charset=utf-8",
                        headers={"Cache-Control": "no-store"})

    @app.get("/cai/{aid}/{tok}/goi.zip")
    async def install_pkg(aid: str, tok: str):
        _check_install(aid, tok)
        return FileResponse(await asyncio.to_thread(_pkg_path), media_type="application/zip",
                            filename=f"long-livestream-{VERSION}.zip")

    @app.get("/api/agent/update/{ver}.zip")
    async def agent_download(ver: str, request: Request):
        aid = request.headers.get("X-Agent-Id", "")
        tok = store.agent_token(aid)
        expect = hmac.new(tok.encode(), f"update:{ver}".encode(), hashlib.sha256).hexdigest() if tok else ""
        if not tok or not hmac.compare_digest(expect, request.headers.get("X-Agent-Proof", "")):
            raise HTTPException(403, "Không có quyền")
        if not rm.file or not rm.latest or rm.latest["version"] != ver or not os.path.exists(rm.file):
            raise HTTPException(404, "Không có gói cập nhật này")
        return FileResponse(rm.file, media_type="application/zip")

    @app.post("/api/alerts/seen")
    async def alerts_seen(request: Request):
        require(request)
        store.x("UPDATE alerts SET seen=1 WHERE seen=0")
        return {"ok": True}

    # ---------- kênh kết nối của trạm ----------
    @app.websocket("/ws/agent")
    async def ws_agent(ws: WebSocket):
        await ws.accept()
        nonce = secrets.token_hex(16)
        await ws.send_text(json.dumps({"type": "challenge", "nonce": nonce}))
        try:
            hello = json.loads(await asyncio.wait_for(ws.receive_text(), 15))
        except Exception:
            await ws.close()
            return
        aid = hello.get("id", "")
        tok = store.agent_token(aid)
        expect = hmac.new(tok.encode(), nonce.encode(), hashlib.sha256).hexdigest() if tok else ""
        if not tok or not hmac.compare_digest(expect, hello.get("proof", "")):
            await ws.send_text(json.dumps({"type": "rejected", "reason": "Mã trạm hoặc mã bí mật không đúng"}))
            await ws.close()
            log.warning("Từ chối trạm %s (sai mã)", aid)
            return
        old = hub.conns.get(aid)
        if old:
            try:
                await old.ws.close()
            except Exception:
                pass
        c = AgentConn(ws, aid, tok)
        c.version = hello.get("version") or ""
        c.supervised = bool(hello.get("supervised"))
        notes = hello.get("notes") or {}
        c.rolled_back = bool(notes.get("rollback"))
        hub.conns[aid] = c
        name = store.q("SELECT name FROM agents WHERE id=?", (aid,))[0]["name"]
        if notes.get("last"):
            store.alert("info", f"VPS \"{name}\" đã cập nhật lên v{c.version} (các luồng không bị gián đoạn)", aid)
        if notes.get("rollback"):
            rb = notes["rollback"]
            store.alert("error", f"VPS \"{name}\": bản v{rb.get('failed')} lỗi nên đã tự quay về v{rb.get('back_to')}"
                                 f" ({rb.get('reason')})", aid)
        store.x("UPDATE agents SET last_seen=?, hostname=?, os=?, version=? WHERE id=?",
                (time.time(), hello.get("hostname"), hello.get("os"), hello.get("version"), aid))
        if aid in hub.offline_alerted:
            hub.offline_alerted.discard(aid)
            store.alert("info", f"VPS \"{name}\" đã kết nối lại", aid)
        log.info("Trạm %s (%s) đã kết nối", name, aid)
        await hub.sync(aid)
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                t = msg.get("type")
                store.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), aid))
                if t == "status":
                    c.status = {s["id"]: s for s in msg.get("streams", [])}
                    c.stats = msg.get("stats", {})
                elif t == "event":
                    sname = store.q("SELECT name FROM streams WHERE id=?", (msg.get("id"),))
                    prefix = f"[{sname[0]['name']}] " if sname else ""
                    store.alert(msg.get("level", "info"), prefix + msg.get("msg", ""), aid, msg.get("id"))
                elif t == "finished":
                    rows = store.q("SELECT rev FROM streams WHERE id=?", (msg.get("id"),))
                    if rows and rows[0]["rev"] == msg.get("rev"):
                        store.x("UPDATE streams SET enabled=0, rev=rev+1 WHERE id=?", (msg["id"],))
                        await hub.sync(aid)
                elif t == "update_result":
                    fut = c.waiters.pop("update", None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                    if not msg.get("ok"):
                        store.alert("error", f"VPS \"{name}\" không cài được bản mới: {msg.get('msg')}", aid)
                elif t == "log":
                    fut = c.waiters.get(msg.get("req"))
                    if fut and not fut.done():
                        fut.set_result(msg.get("lines", []))
        except (WebSocketDisconnect, RuntimeError, json.JSONDecodeError):
            pass
        finally:
            if hub.conns.get(aid) is c:
                hub.conns.pop(aid, None)
                store.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), aid))
                log.info("Trạm %s đã ngắt kết nối", aid)

    return app


def run_panel(host, port, data_dir):
    setup_logging(os.path.join(data_dir, "logs"), "panel")
    app = create_app(data_dir)
    log.info("%s %s — mở trình duyệt tới http://<IP>:%s", APP_NAME, VERSION, port)
    uvicorn.run(app, host=host, port=port, log_level="warning", ws_ping_interval=20, ws_ping_timeout=20)
