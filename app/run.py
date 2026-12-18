"""Bộ giám sát Long LiveStream.

Chạy:  python run.py agent [...]   hoặc   python run.py panel [...]
- Tự chạy lại tiến trình chính nếu bị thoát (cập nhật / lỗi).
- Khi vừa cập nhật: nếu bản mới không chạy ổn trong 150 giây (hoặc lỗi 3 lần liền) thì tự QUAY VỀ BẢN CŨ.
- Nếu bản mới cần thêm thư viện thì tự cài.
File này cố ý KHÔNG import gói long_livestream, để vẫn quay về được khi code bản mới bị hỏng.
"""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

APP = os.path.dirname(os.path.abspath(__file__))
TRIAL_SECONDS = 150
MAX_ATTEMPTS = 3
EXIT_UPDATE = 3
EXIT_ALREADY_RUNNING = 2


def arg_value(args, name, default):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return args[i + 1]
    return default


def read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def say(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S") + " [run] " + msg, flush=True)


def rollback(upd, pend, reason):
    backup = os.path.join(upd, "backup")
    if os.path.isdir(backup):
        for name in os.listdir(backup):
            src, dst = os.path.join(backup, name), os.path.join(APP, name)
            if os.path.isdir(src):
                if name == "tools":
                    for f in os.listdir(src):
                        shutil.copy2(os.path.join(src, f), os.path.join(dst, f))
                    continue
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
    write(os.path.join(upd, "rollback.json"),
          {"failed": pend.get("to"), "back_to": pend.get("from"), "reason": reason, "ts": time.time()})
    try:
        os.remove(os.path.join(upd, "pending.json"))
    except OSError:
        pass
    say(f"ĐÃ QUAY VỀ bản {pend.get('from')} vì bản {pend.get('to')} lỗi: {reason}")


def ensure_requirements(upd):
    req = os.path.join(APP, "requirements.txt")
    try:
        h = hashlib.sha256(open(req, "rb").read()).hexdigest()
    except OSError:
        return
    mark = os.path.join(upd, "requirements.sha")
    old = open(mark).read().strip() if os.path.exists(mark) else None
    if old == h:
        return
    if old is not None:
        say("Bản mới cần thư viện mới, đang cài...")
        subprocess.call([sys.executable, "-m", "pip", "install", "-q", "-r", req])
    os.makedirs(upd, exist_ok=True)
    with open(mark, "w") as fh:
        fh.write(h)


def main():
    args = sys.argv[1:]
    if not args or args[0] not in ("agent", "panel"):
        print("Cách dùng: python run.py agent [...]  |  python run.py panel [...]")
        sys.exit(1)
    role = args[0]
    data = arg_value(args, "--data", "data_agent" if role == "agent" else "data_panel")
    if not os.path.isabs(data):
        data = os.path.join(APP, data)
        args = [a if a != arg_value(args, "--data", None) else data for a in args]
        if "--data" not in args:
            args += ["--data", data]
    upd = os.path.join(data, "update")
    env = dict(os.environ, LONG_SUPERVISED="1", PYTHONUNBUFFERED="1")
    state = {"child": None, "stop": False}

    def on_term(signum, frame):
        state["stop"] = True
        c = state["child"]
        if c and c.poll() is None:
            c.send_signal(signum)

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    fast_fails = 0
    while not state["stop"]:
        pend = read(os.path.join(upd, "pending.json"))
        if pend and not pend.get("ok"):
            pend["attempts"] = pend.get("attempts", 0) + 1
            write(os.path.join(upd, "pending.json"), pend)
            if pend["attempts"] > MAX_ATTEMPTS:
                rollback(upd, pend, "khởi động lỗi nhiều lần")
                continue
            say(f"Đang thử bản mới {pend.get('to')} (lần {pend['attempts']})")
        ensure_requirements(upd)
        t0 = time.time()
        child = subprocess.Popen([sys.executable, "-m", "long_livestream"] + args, cwd=APP, env=env)
        state["child"] = child
        rolled = False
        while child.poll() is None:
            time.sleep(1)
            if pend and os.path.exists(os.path.join(upd, "pending.json")) and time.time() - t0 > TRIAL_SECONDS:
                say("Bản mới không chạy ổn sau 150 giây")
                child.kill()  # kill thẳng tiến trình trạm, KHÔNG đụng tới ffmpeg đang live
                child.wait()
                rollback(upd, pend, "không kết nối/khởi động được trong 150 giây")
                rolled = True
                break
        if state["stop"]:
            break
        rc = child.returncode
        if rolled or rc == EXIT_UPDATE:
            continue
        if rc == EXIT_ALREADY_RUNNING:
            sys.exit(EXIT_ALREADY_RUNNING)
        fast_fails = fast_fails + 1 if time.time() - t0 < 30 else 0
        wait = min(30, 3 * max(1, fast_fails))
        say(f"Tiến trình thoát (mã {rc}), chạy lại sau {wait}s")
        time.sleep(wait)


if __name__ == "__main__":
    main()
