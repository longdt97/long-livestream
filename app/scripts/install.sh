#!/usr/bin/env bash
# Long LiveStream - trình cài đặt cho Ubuntu/Debian. Cài cố định vào /opt/long-livestream.
#   sudo bash install.sh            -> menu: trang điều khiển (+ trạm) / chỉ trang điều khiển / gỡ cài đặt
#   sudo bash install.sh panel      -> chỉ trang điều khiển
#   sudo bash install.sh both       -> trang điều khiển + trạm phát trên máy này
#   sudo bash install.sh uninstall  -> gỡ cài đặt
# Lệnh một dòng do trang điều khiển tạo (curl ... | sudo bash) đặt sẵn LL_MODE=agent, LL_PANEL, LL_ID, LL_TOKEN, LL_PACKAGE_URL.
set -euo pipefail

ROOT=/opt/long-livestream
PORT=8800
MODE="${LL_MODE:-${1:-}}"
SVC_PANEL=long-livestream-panel
SVC_AGENT=long-livestream-agent

say()  { printf '%s\n' "$*"; }
step() { printf '\n\033[36m>> %s\033[0m\n' "$*"; }
ok()   { printf '\033[32m%s\033[0m\n' "$*"; }
die()  { printf '\033[31mLỖI: %s\033[0m\n' "$*"; exit 1; }
ask()  { local a; read -r -p "$1 " a </dev/tty || true; printf '%s' "$a"; }

[ "$(id -u)" = "0" ] || die "Hãy chạy bằng sudo"

if [ -z "$MODE" ]; then
  say ""; say "   LONG LIVESTREAM - CÀI ĐẶT (thư mục cài: $ROOT)"; say ""
  say "   [1] Trang điều khiển + trạm phát trên máy này"
  say "   [2] Chỉ trang điều khiển"
  say "   [3] Gỡ cài đặt"
  say "   [0] Thoát"; say ""
  say "   Muốn thêm VPS làm trạm phát: mở trang điều khiển -> \"+ Thêm VPS\" -> dán lệnh trên VPS đó."
  case "$(ask 'Chọn:')" in
    1) MODE=both ;; 2) MODE=panel ;; 3) MODE=uninstall ;; *) exit 0 ;;
  esac
fi

stop_services() { # chế độ cài trạm: chỉ dừng trạm, không đụng tới trang điều khiển nếu máy này cũng có
  local list="$SVC_PANEL $SVC_AGENT"
  [ "$MODE" = "agent" ] && list="$SVC_AGENT"
  for s in $list; do systemctl stop "$s" 2>/dev/null || true; done
}

if [ "$MODE" = "uninstall" ]; then
  a="$(ask 'Gỡ Long LiveStream? Các luồng đang live trên máy này sẽ dừng (c/k):')"
  [[ "$a" =~ ^(c|co|y|yes)$ ]] || exit 0
  for s in $SVC_PANEL $SVC_AGENT; do
    systemctl disable --now "$s" 2>/dev/null || true
    rm -f "/etc/systemd/system/$s.service"
  done
  systemctl daemon-reload 2>/dev/null || true
  pkill -f "$ROOT/" 2>/dev/null || true
  a="$(ask 'Xóa luôn dữ liệu (danh sách luồng, mật khẩu, video đã tải)? (c/k):')"
  if [[ "$a" =~ ^(c|co|y|yes)$ ]]; then rm -rf "$ROOT"; ok "Đã gỡ và xóa dữ liệu."
  else find "$ROOT" -mindepth 1 -maxdepth 1 ! -name 'data_*' -exec rm -rf {} +; ok "Đã gỡ. Dữ liệu vẫn giữ trong $ROOT."; fi
  exit 0
fi

case "$MODE" in panel|both|agent) ;; *) die "Chế độ không hợp lệ: $MODE" ;; esac

step "Cài gói hệ thống (python3, ffmpeg)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip ffmpeg curl unzip >/dev/null

# ---------- lấy mã nguồn ----------
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if [ -n "${LL_PACKAGE_URL:-}" ]; then
  step "Tải bộ cài từ trang điều khiển"
  curl -fsSL "$LL_PACKAGE_URL" -o "$TMP/goi.zip" || die "Không tải được bộ cài từ trang điều khiển"
  unzip -q "$TMP/goi.zip" -d "$TMP/x"
  SRC="$(dirname "$(dirname "$(find "$TMP/x" -path '*/long_livestream/__init__.py' | head -1)")")"
else
  SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fi
[ -f "$SRC/long_livestream/__init__.py" ] || die "Không tìm thấy mã nguồn để cài"

step "Chép chương trình vào $ROOT"
stop_services   # KillMode=process: ffmpeg vẫn chạy -> luồng không rớt, trạm mới nhận lại
mkdir -p "$ROOT"
if [ "$(readlink -f "$SRC")" != "$(readlink -f "$ROOT/app")" ]; then
  rm -rf "$ROOT/app"
  cp -r "$SRC" "$ROOT/app"
  find "$ROOT/app" -name __pycache__ -prune -exec rm -rf {} +
fi
cp "$ROOT/app/scripts/install.sh" "$ROOT/install.sh"
chmod +x "$ROOT/install.sh"

step "Cài Python và thư viện"
[ -x "$ROOT/.venv/bin/python" ] || python3 -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/pip" install -q --upgrade pip
"$ROOT/.venv/bin/pip" install -q -r "$ROOT/app/requirements.txt"

make_unit() { # $1 tên dịch vụ, $2 vai trò, $3 tham số
  cat > "/etc/systemd/system/$1.service" <<UNIT
[Unit]
Description=Long LiveStream ($2)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$ROOT/app
ExecStart=$ROOT/.venv/bin/python $ROOT/app/run.py $3
Restart=always
RestartSec=3
# chỉ gửi tín hiệu tắt cho run.py; ffmpeg không bị tắt theo khi cập nhật -> live không rớt
KillMode=process
TimeoutStopSec=20
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable "$1" >/dev/null 2>&1
  systemctl restart "$1"
}

write_agent_conf() { # $1 panel, $2 id, $3 token
  mkdir -p "$ROOT/data_agent"
  printf '{"panel": "%s", "id": "%s", "token": "%s"}' "$1" "$2" "$3" > "$ROOT/data_agent/agent.json"
  chmod 600 "$ROOT/data_agent/agent.json"
}

if [ "$MODE" = "agent" ]; then
  [ -n "${LL_PANEL:-}" ] && [ -n "${LL_ID:-}" ] && [ -n "${LL_TOKEN:-}" ] || die "Thiếu thông tin kết nối trạm"
  write_agent_conf "$LL_PANEL" "$LL_ID" "$LL_TOKEN"
  step "Cài trạm phát chạy nền (tự bật khi khởi động máy)"
  make_unit $SVC_AGENT agent "agent --data $ROOT/data_agent"
  [ -f "/etc/systemd/system/$SVC_PANEL.service" ] && systemctl restart $SVC_PANEL || true
  say ""; ok "=============================================="
  ok " Xong! Trạm phát đã chạy nền và kết nối về trang điều khiển."
  ok " Quay lại trang điều khiển: VPS này sẽ hiện chấm xanh sau vài giây."
  ok "=============================================="
  say "Xem log: journalctl -u $SVC_AGENT -f"
  exit 0
fi

step "Cài trang điều khiển chạy nền"
make_unit $SVC_PANEL panel "panel --port $PORT --data $ROOT/data_panel"
for i in $(seq 1 60); do curl -fs "http://127.0.0.1:$PORT/api/me" >/dev/null 2>&1 && break; sleep 2; done
curl -fs "http://127.0.0.1:$PORT/api/me" >/dev/null 2>&1 || die "Trang điều khiển không khởi động được (journalctl -u $SVC_PANEL)"

if [ "$MODE" = "both" ]; then
  step "Cài trạm phát cho chính máy này"
  if [ ! -f "$ROOT/data_agent/agent.json" ]; then
    out="$(cd "$ROOT/app" && "$ROOT/.venv/bin/python" -m long_livestream add-local-agent --data "$ROOT/data_panel" --name "$(hostname)" | tail -1)"
    id="$("$ROOT/.venv/bin/python" -c 'import json,sys; print(json.loads(sys.argv[1])["id"])' "$out")"
    tok="$("$ROOT/.venv/bin/python" -c 'import json,sys; print(json.loads(sys.argv[1])["token"])' "$out")"
    write_agent_conf "http://127.0.0.1:$PORT" "$id" "$tok"
  fi
  make_unit $SVC_AGENT agent "agent --data $ROOT/data_agent"
else
  systemctl disable --now $SVC_AGENT 2>/dev/null || true
fi

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  a="$(ask "Tường lửa ufw đang bật. Mở cổng $PORT cho VPS khác kết nối? (c/k):")"
  [[ "$a" =~ ^(c|co|y|yes)$ ]] && ufw allow "$PORT/tcp" >/dev/null && ok "Đã mở cổng $PORT"
fi

IP="$(curl -fs --max-time 5 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
say ""; ok "=============================================="
ok " Xong! Long LiveStream đã chạy nền (tự bật khi khởi động lại VPS)."
ok " Mở trang điều khiển: http://$IP:$PORT"
ok " Lần đầu: tạo mật khẩu trên trang."
ok "=============================================="
