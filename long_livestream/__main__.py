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


if __name__ == "__main__":
    main()
