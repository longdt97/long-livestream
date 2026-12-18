import argparse
import sys


def main():
    p = argparse.ArgumentParser(prog="long_livestream", description="Long LiveStream")
    sub = p.add_subparsers(dest="cmd", required=True)

    pp = sub.add_parser("panel", help="Chạy trang điều khiển")
    pp.add_argument("--host", default="0.0.0.0")
    pp.add_argument("--port", type=int, default=8800)
    pp.add_argument("--data", default="data_panel", help="Thư mục dữ liệu của trang điều khiển")

    pa = sub.add_parser("agent", help="Chạy trạm phát trên VPS")
    pa.add_argument("--panel", help="Địa chỉ trang điều khiển, vd http://1.2.3.4:8800")
    pa.add_argument("--id", help="Mã trạm (lấy ở trang điều khiển)")
    pa.add_argument("--token", help="Mã bí mật của trạm (lấy ở trang điều khiển)")
    pa.add_argument("--data", default="data_agent", help="Thư mục dữ liệu của trạm")

    ps = sub.add_parser("set-password", help="Đặt lại mật khẩu trang điều khiển")
    ps.add_argument("--data", default="data_panel")

    pl = sub.add_parser("add-local-agent", help="(Dùng bởi trình cài đặt) tạo trạm cho chính máy này")
    pl.add_argument("--data", default="data_panel")
    pl.add_argument("--name", default="Máy này")

    a = p.parse_args()
    if a.cmd == "panel":
        from .panel import run_panel
        run_panel(a.host, a.port, a.data)
    elif a.cmd == "agent":
        from .agent import run_agent
        run_agent(a.panel, a.id, a.token, a.data)
    elif a.cmd == "set-password":
        import getpass
        from .panel import Store
        pw = getpass.getpass("Mật khẩu mới (ít nhất 8 ký tự): ")
        if len(pw) < 8:
            print("Mật khẩu quá ngắn"); sys.exit(1)
        Store(a.data).set_password(pw)
        print("Đã đặt mật khẩu.")
    elif a.cmd == "add-local-agent":
        import json
        import secrets
        import time
        from .common import enc
        from .panel import Store
        st = Store(a.data)
        aid = "vps-" + secrets.token_hex(3)
        tok = secrets.token_urlsafe(24)
        st.x("INSERT INTO agents(id,name,token_enc,created_at) VALUES(?,?,?,?)",
             (aid, a.name, enc(st.f, tok), time.time()))
        print(json.dumps({"id": aid, "token": tok}))


if __name__ == "__main__":
    main()
