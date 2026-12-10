#!/bin/sh
set -eu
if [ "$(id -u)" -eq 0 ]; then
    echo 'Run as the desktop user; sudo is used only for the GPU collector installation.' >&2
    exit 1
fi
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
bind_address=${1:-127.0.0.1}
port=${2:-8090}
python3 -c 'import ipaddress,sys; ipaddress.ip_address(sys.argv[1]); assert 1024 <= int(sys.argv[2]) <= 65535' "$bind_address" "$port"
sudo -v
sudo test -d /sys/kernel/tracing/events/vc4/vc4_submit_cl
sudo install -d -m 755 /usr/local/lib/camwall-analytics
for name in gpu_trace.py dashboard.py index.html; do
    sudo install -m 644 "$source_dir/$name" "/usr/local/lib/camwall-analytics/$name"
done
sudo install -m 644 "$source_dir/camwall-gpu-collector.service" /etc/systemd/system/camwall-gpu-collector.service
mkdir -p "$HOME/.config/systemd/user" "$HOME/.config/camwall-player"
install -m 644 "$source_dir/camwall-analytics.service" "$HOME/.config/systemd/user/camwall-analytics.service"
config="$HOME/.config/camwall-player/analytics.conf"
if [ -f "$config" ]; then
    cp -p "$config" "$config.backup-$(date +%Y%m%d-%H%M%S)"
fi
printf 'ANALYTICS_BIND=%s\nANALYTICS_PORT=%s\n' "$bind_address" "$port" > "$config"
chmod 600 "$config"
sudo systemctl daemon-reload
sudo systemctl enable camwall-gpu-collector.service
sudo systemctl restart camwall-gpu-collector.service
systemctl --user daemon-reload
systemctl --user enable camwall-analytics.service
systemctl --user restart camwall-analytics.service
printf 'Analytics: http://%s:%s\n' "$bind_address" "$port"
