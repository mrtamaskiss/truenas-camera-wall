#!/bin/sh
set -eu
if [ "$(id -u)" -eq 0 ]; then
    echo 'Run as the desktop user; sudo installs the system recovery service.' >&2
    exit 1
fi
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
sudo -v
sudo install -d -m 755 /usr/local/lib/camwall-recovery
sudo install -m 644 "$source_dir/recovery_guard.py" /usr/local/lib/camwall-recovery/recovery_guard.py
sudo install -m 644 "$source_dir/camwall-recovery.service" /etc/systemd/system/camwall-recovery.service
sudo install -d /etc/systemd/system.conf.d /etc/systemd/system/reboot.target.d
sudo install -m 644 "$source_dir/camwall-watchdog.conf" /etc/systemd/system.conf.d/camwall-watchdog.conf
sudo install -m 644 "$source_dir/camwall-reboot-timeout.conf" /etc/systemd/system/reboot.target.d/camwall-timeout.conf
printf 'CAMWALL_UID=%s\n' "$(id -u)" | sudo tee /etc/default/camwall-recovery >/dev/null
sudo systemctl daemon-reload
sudo systemctl daemon-reexec
sudo systemctl enable --now camwall-recovery.service
sudo systemctl restart camwall-recovery.service
