#!/usr/bin/env bash
# Sets up Car Watcher on a Raspberry Pi so it runs in the background
# and starts by itself whenever the Pi is switched on.
set -e
cd "$(dirname "$0")"
DIR="$(pwd)"

echo "Installing Python bits..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3-venv python3-pip

python3 -m venv venv
./venv/bin/pip install --upgrade pip -q
./venv/bin/pip install -r requirements.txt -q

echo "Creating the background service..."
sudo tee /etc/systemd/system/carwatcher.service >/dev/null <<EOF
[Unit]
Description=Car Watcher
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python $DIR/watcher.py
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now carwatcher

echo
echo "Done. Car Watcher is running and will start on every boot."
echo "  See what it's doing:   journalctl -u carwatcher -f"
echo "  Restart after edits:   sudo systemctl restart carwatcher"
echo "  Stop it:               sudo systemctl stop carwatcher"
