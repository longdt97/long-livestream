"""Kiểm tra bản mới trên GitHub (kho riêng tư) và cập nhật lần lượt từng VPS."""
import asyncio
import hashlib
import logging
import os
import time

import requests

from . import VERSION, updater
from .common import dec

log = logging.getLogger("release")
GITHUB_API = os.environ.get("LONG_GITHUB_API", "https://api.github.com")
DEFAULT_REPO = "longdt97/long-livestream"
CHECK_EVERY = 1800
SETTLE_STATES = {"live", "waiting", "finished", "stopped", "error"}


class ReleaseManager:
    def __init__(self, store, hub, data_dir):
        self.store, self.hub, self.data_dir = store, hub, data_dir
        self.dir = os.path.join(data_dir, "updates")
        os.makedirs(self.dir, exist_ok=True)
        self.latest = None
        self.checked_at = None
        self.error = ""
        self.file = None
        self.sha = None
        self.rollout = None
        self.task = None
        self.notified = set()

    # ---------- GitHub ----------
    def repo(self):
        return (self.store.get("github_repo") or DEFAULT_REPO).strip().strip("/")

    def token(self):
        return dec(self.store.f, self.store.get("github_token_enc"))

    def _headers(self, accept="application/vnd.github+json"):
        h = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Long-LiveStream"}
        if self.token():
            h["Authorization"] = f"Bearer {self.token()}"
        return h

    def _check_sync(self):
        if not self.token():
            raise RuntimeError("Chưa nhập mã GitHub trong Cài đặt")
        r = requests.get(f"{GITHUB_API}/repos/{self.repo()}/releases/latest", headers=self._headers(), timeout=20)
        if r.status_code == 404:
            raise RuntimeError("Chưa có bản phát hành nào (hoặc mã GitHub không có quyền đọc kho này)")
        if r.status_code == 401:
            raise RuntimeError("Mã GitHub không đúng hoặc đã hết hạn")
        r.raise_for_status()
        d = r.json()
        assets = {a["name"]: a for a in d.get("assets", [])}
        z = next((a for n, a in assets.items() if n.endswith(".zip")), None)
        if not z:
            raise RuntimeError("Bản phát hành không có gói .zip")
        sha_asset = assets.get(z["name"] + ".sha256")
        return {
            "version": d.get("tag_name", "").lstrip("v"), "notes": d.get("body") or "",
            "published_at": d.get("published_at"), "asset_id": z["id"], "asset_name": z["name"],
            "sha_asset_id": sha_asset["id"] if sha_asset else None,
        }

    async def check(self):
        try:
            self.latest = await asyncio.to_thread(self._check_sync)
            self.error = ""
            v = self.latest["version"]
            if updater.is_newer(v, self.min_version()) and v not in self.notified:
                self.notified.add(v)
                self.store.alert("info", f"Có bản mới v{v}. Bấm \"Cập nhật\" ở đầu trang để cài")
        except Exception as e:  # noqa
            self.error = str(e)
        self.checked_at = time.time()

    async def loop(self):
        await asyncio.sleep(15)
        while True:
            if self.token():
                await self.check()
            await asyncio.sleep(CHECK_EVERY)

    def _download_sync(self, latest):
        path = os.path.join(self.dir, f"long-livestream-{latest['version']}.zip")
        url = f"{GITHUB_API}/repos/{self.repo()}/releases/assets/{latest['asset_id']}"
        h = hashlib.sha256()
        with requests.get(url, headers=self._headers("application/octet-stream"), stream=True, timeout=(20, 120)) as r:
            r.raise_for_status()
            with open(path + ".part", "wb") as fh:
                for chunk in r.iter_content(1024 * 256):
                    fh.write(chunk)
                    h.update(chunk)
        digest = h.hexdigest()
        if latest.get("sha_asset_id"):
            r = requests.get(f"{GITHUB_API}/repos/{self.repo()}/releases/assets/{latest['sha_asset_id']}",
                             headers=self._headers("application/octet-stream"), timeout=20)
            r.raise_for_status()
            expect = r.text.strip().split()[0].lower()
            if expect != digest:
                os.remove(path + ".part")
                raise RuntimeError("Gói tải về không khớp mã kiểm tra sha256")
        os.replace(path + ".part", path)
        return path, digest

    # ---------- phiên bản ----------
    def min_version(self):
        vs = [VERSION] + [a["version"] for a in self.store.q("SELECT version FROM agents") if a["version"]]  # bỏ qua VPS chưa kết nối
        return min(vs, key=updater.vtuple)

    def outdated(self, version):
        return bool(self.latest) and bool(version) and updater.is_newer(self.latest["version"], version)

    def status(self):
        return {
            "panel_version": VERSION, "repo": self.repo(), "has_token": bool(self.token()),
            "latest": self.latest, "checked_at": self.checked_at, "error": self.error,
            "available": bool(self.latest) and updater.is_newer(self.latest["version"], self.min_version()),
            "rollout": self.rollout,
        }

    # ---------- cập nhật lần lượt ----------
    def start(self, only_agent=None):
        if self.rollout and self.rollout.get("running"):
            raise RuntimeError("Đang cập nhật, chờ xong đã")
        if not self.latest:
            raise RuntimeError("Chưa kiểm tra được bản mới")
        self.task = asyncio.create_task(self._rollout(only_agent))

    def _step(self, key, status, msg=""):
        self.rollout["steps"][key] = {"status": status, "msg": msg}

    async def _rollout(self, only_agent):
        target = self.latest["version"]
        agents = self.store.q("SELECT id,name,version FROM agents ORDER BY created_at")
        if only_agent:
            agents = [a for a in agents if a["id"] == only_agent]
        self.rollout = {"version": target, "running": True, "ok": None, "steps": {}, "order": [], "started": time.time()}
        for a in agents:
            self.rollout["order"].append(a["id"])
            self._step(a["id"], "waiting", "Chờ tới lượt")
        if not only_agent:
            self.rollout["order"].append("panel")
            self._step("panel", "waiting", "Cập nhật sau cùng")
        try:
            self._step(self.rollout["order"][0], "running", "Đang tải bản mới từ GitHub")
            self.file, self.sha = await asyncio.to_thread(self._download_sync, self.latest)
            for a in agents:
                ok, fatal = await self._update_agent(a, target)
                if fatal:
                    raise RuntimeError(f"Dừng cập nhật vì VPS \"{a['name']}\" gặp lỗi với bản mới")
            if not only_agent:
                await self._update_panel(target)
            self.rollout["ok"] = all(s["status"] in ("done", "skipped") for s in self.rollout["steps"].values())
        except Exception as e:  # noqa
            log.exception("Cập nhật lỗi")
            self.rollout["ok"] = False
            self.rollout["error"] = str(e)
            self.store.alert("error", f"Cập nhật v{target} dừng lại: {e}")
            for k, st in self.rollout["steps"].items():
                if st["status"] in ("waiting", "running"):
                    st.update(status="skipped", msg="Không cập nhật vì quá trình đã dừng — vẫn chạy bản cũ")
        finally:
            self.rollout["running"] = False

    async def _update_agent(self, a, target):
        aid, name = a["id"], a["name"]
        c = self.hub.conns.get(aid)
        if not c:
            self._step(aid, "skipped", "Đang mất kết nối — cập nhật sau khi VPS kết nối lại")
            return False, False
        if not updater.is_newer(target, c.version):
            self._step(aid, "done", f"Đã là v{c.version}")
            return True, False
        self._step(aid, "running", "Đang gửi bản mới")
        fut = asyncio.get_running_loop().create_future()
        c.waiters["update"] = fut
        await c.send({"type": "update", "version": target, "sha256": self.sha})
        try:
            res = await asyncio.wait_for(fut, 240)
        except asyncio.TimeoutError:
            self._step(aid, "failed", "VPS không phản hồi khi cài bản mới")
            return False, False
        if not res.get("ok"):
            self._step(aid, "failed", res.get("msg", "Lỗi không rõ"))
            return False, False
        self._step(aid, "running", "Đang khởi động lại trạm (các luồng vẫn live)")
        t0 = time.time()
        while time.time() - t0 < 220:
            await asyncio.sleep(2)
            c2 = self.hub.conns.get(aid)
            if c2 and c2 is not c:
                if c2.version == target:
                    break
                if c2.rolled_back:
                    self._step(aid, "failed", f"Bản mới lỗi, VPS đã tự quay về v{c2.version}")
                    return False, True
        else:
            self._step(aid, "failed", "VPS không kết nối lại sau khi cập nhật")
            return False, True
        self._step(aid, "running", "Kiểm tra các luồng sau khi cập nhật")
        t0 = time.time()
        while time.time() - t0 < 120:
            await asyncio.sleep(3)
            c2 = self.hub.conns.get(aid)
            rows = self.store.q("SELECT id FROM streams WHERE agent_id=? AND enabled=1", (aid,))
            sts = [(c2.status.get(r["id"]) or {}).get("state") for r in rows] if c2 else [None]
            if all(s in SETTLE_STATES for s in sts):
                break
        live = sum(1 for s in sts if s == "live")
        self._step(aid, "done", f"Đã lên v{target}" + (f" · {live} luồng đang live" if rows else ""))
        return True, False

    async def _update_panel(self, target):
        self._step("panel", "running", "Đang cài cho trang điều khiển")
        if updater.read_version(updater.APP_DIR) != target:
            await asyncio.to_thread(updater.apply, self.file, self.data_dir)
        if not updater.supervised():
            self._step("panel", "done", "Đã cài. Hãy tự khởi động lại trang điều khiển để dùng bản mới")
            return
        self._step("panel", "done", "Đang khởi động lại trang điều khiển… tải lại trang sau vài giây")
        loop = asyncio.get_running_loop()
        loop.call_later(2, lambda: os._exit(3))
