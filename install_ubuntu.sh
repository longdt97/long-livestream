#!/usr/bin/env bash
# Long LiveStream - cai dat tren Ubuntu, chay nen nhu mot dich vu (tu bat lai khi VPS khoi dong lai)
#   Tram phat:          sudo bash install_ubuntu.sh --panel http://IP:8800 --id vps-xxxx --token XXXX
#   Trang dieu khien:   sudo bash install_ubuntu.sh panel [--port 8800]
set -euo pipefail
[ "$(id -u)" = "0" ] || { echo "Hay chay voi sudo"; exit 1; }

MODE=agent; PANEL=""; AID=""; TOKEN=""; PORT=8800
while [ $# -gt 0 ]; do
  case "$1" in
    panel) MODE=panel ;;
    --panel) PANEL="$2"; shift ;;
    --id) AID="$2"; shift ;;
    --token) TOKEN="$2"; shift ;;
    --port) PORT="$2"; shift ;;
    *) echo "Tham so khong hop le: $1"; exit 1 ;;
  esac; shift
done

DIR=/opt/long-livestream
SRC="$(cd "$(dirname "$0")" && pwd)"
echo ">> Cai goi he thong (python3, ffmpeg)..."
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv python3-pip ffmpeg >/dev/null

echo ">> Chep ma nguon vao $DIR ..."
mkdir -p "$DIR"
if [ "$SRC" != "$DIR" ]; then
  cp -r "$SRC/long_livestream" "$SRC/run.py" "$SRC/requirements.txt" "$DIR/"
  cp "$SRC"/*.md "$DIR/" 2>/dev/null || true
fi
[ -d "$DIR/.venv" ] || python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

if [ "$MODE" = "panel" ]; then
  SVC=long-livestream-panel
  EXEC="$DIR/.venv/bin/python $DIR/run.py panel --port $PORT --data $DIR/data_panel"
else
  SVC=long-livestream-agent
  mkdir -p "$DIR/data_agent"
  if [ -n "$PANEL" ]; then
    [ -n "$AID" ] && [ -n "$TOKEN" ] || { echo "Thieu --id hoac --token"; exit 1; }
    PANEL="$PANEL" AID="$AID" TOKEN="$TOKEN" "$DIR/.venv/bin/python" - <<'PY'
import json, os
p = "/opt/long-livestream/data_agent/agent.json"
json.dump({"panel": os.environ["PANEL"], "id": os.environ["AID"], "token": os.environ["TOKEN"]}, open(p, "w"))
os.chmod(p, 0o600)
PY
  fi
  [ -f "$DIR/data_agent/agent.json" ] || { echo "Lan dau can --panel --id --token"; exit 1; }
  EXEC="$DIR/.venv/bin/python $DIR/run.py agent --data $DIR/data_agent"
fi

cat > /etc/systemd/system/$SVC.service <<UNIT
[Unit]
Description=Long LiveStream ($MODE)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$EXEC
Restart=always
RestartSec=3
# chỉ gửi tín hiệu tắt cho run.py; run.py tự xử lý ffmpeg (cập nhật không làm rớt live)
KillMode=process
TimeoutStopSec=20
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now $SVC >/dev/null 2>&1
systemctl restart $SVC
sleep 2
systemctl --no-pager --lines=5 status $SVC || true
echo
if [ "$MODE" = "panel" ]; then
  echo "Xong! Mo trinh duyet: http://<IP-VPS>:$PORT  (nho mo cong $PORT tren tuong lua neu can)"
else
  echo "Xong! Tram phat da chay nen va se tu bat lai khi VPS khoi dong lai."
fi
echo "Xem log: journalctl -u $SVC -f"
