#!/bin/sh
set -eu

if [ "$(id -u)" -eq 0 ]; then
    echo "Run this installer as the desktop user, without sudo." >&2
    exit 1
fi
for dependency in cvlc systemctl python3 wlrctl wlr-randr labwc; do
    if ! command -v "$dependency" >/dev/null 2>&1; then
        echo "Missing dependency: $dependency. See README.md." >&2
        exit 1
    fi
done
python3 -c 'import evdev' || {
    echo "Install touchscreen support: sudo apt install python3-evdev" >&2
    exit 1
}
python3 -c 'import cairo, gi; gi.require_foreign("cairo"); gi.require_version("Gtk", "3.0"); gi.require_version("GtkLayerShell", "0.1")' || {
    echo "Install the loading indicator: sudo apt install python3-gi python3-cairo python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1" >&2
    exit 1
}
systemctl --user show-environment >/dev/null

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python3 "$source_dir/setup_labwc.py" "$@"
backup_dir="$HOME/.local/state/camwall-player/backup-$(date +%Y%m%d-%H%M%S)-$$"

copy_file() {
    source_name=$1
    destination=$2
    permissions=$3
    mkdir -p "$(dirname -- "$destination")"
    if [ -e "$destination" ]; then
        mkdir -p "$backup_dir"
        cp -p "$destination" "$backup_dir/$(basename -- "$destination")"
    fi
    install -m "$permissions" "$source_dir/$source_name" "$destination"
}

copy_file camwall-player.service "$HOME/.config/systemd/user/camwall-player.service" 644
copy_file camwall-display.service "$HOME/.config/systemd/user/camwall-display.service" 644
copy_file camwall-player-start "$HOME/.local/bin/camwall-player-start" 755
copy_file camwall-player.desktop "$HOME/.config/autostart/camwall-player.desktop" 644
copy_file camwall_player.py "$HOME/.local/lib/camwall-player/camwall_player.py" 644
copy_file grid_player.py "$HOME/.local/lib/camwall-player/grid_player.py" 644
copy_file loading_indicator.py "$HOME/.local/lib/camwall-player/loading_indicator.py" 644
copy_file zoom_client.py "$HOME/.local/lib/camwall-player/zoom_client.py" 644
copy_file screen_power.py "$HOME/.local/lib/camwall-player/screen_power.py" 644
copy_file display_guard.py "$HOME/.local/lib/camwall-player/display_guard.py" 644
if [ ! -e "$HOME/.config/camwall-player/player.conf" ]; then
    copy_file player.conf.example "$HOME/.config/camwall-player/player.conf" 600
fi
systemctl --user daemon-reload

echo "Installed. Existing player.conf was preserved."
if [ -d "$backup_dir" ]; then
    echo "Previous files: $backup_dir"
fi
echo "Edit ~/.config/camwall-player/player.conf to select the stream."
echo "With the desktop running, start playback: ~/.local/bin/camwall-player-start"
echo "Playback will also start automatically at the next desktop login."
