#!/usr/bin/env python3
"""Recover a persistently disabled display session or a VideoCore kernel stall.

Run separately from the user service: an unkillable decoder can prevent that
service from restarting. Reboot remains restricted to recognized kernel waits
plus an unhealthy player. Never contact the firmware from this monitor.
"""
import argparse
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess
import time

LOG = logging.getLogger('camwall-recovery')
MARKERS = ('rpi_firmware_property_list', 'vc_sm_cma_vchi_send_msg',
           'v4l2_m2m_fop_poll', 'drm_mode_getconnector')


def read_state(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def unhealthy(state, now):
    heartbeat = state.get('heartbeat_monotonic')
    # Missing state also permits diagnosis, but never by itself a reboot.
    return (not isinstance(heartbeat, (int, float)) or now - heartbeat > 45
            or not state.get('player_running', False)
            or (state.get('frame_age_seconds') or 0) > 45)


def blocked_tasks(proc=Path('/proc')):
    found = {}
    for task in proc.glob('[0-9]*/task/[0-9]*'):
        try:
            status = (task / 'status').read_text()
            state = next(line for line in status.splitlines() if line.startswith('State:'))
            if state.split()[1] != 'D':
                continue
            stack = (task / 'stack').read_text()
            if any(marker in stack for marker in MARKERS):
                # Include start time to protect against PID reuse.
                fields = (task / 'stat').read_text().rsplit(')', 1)[1].split()
                found[f'{task.name}:{fields[19]}'] = stack
        except (OSError, StopIteration, IndexError):
            continue
    return found


class Guard:
    def __init__(self):
        self.since = {}

    def observe(self, now, state, blocked):
        if now < 120 or not unhealthy(state, now):
            self.since.clear()
            return False
        self.since = {key: self.since.get(key, now) for key in blocked}
        return any(now - began >= 90 for began in self.since.values())


def disabled_connector(display, drm=Path('/sys/class/drm')):
    """Independently confirm a connected, disabled connector and the same EDID."""
    output, identity = display.get('output'), display.get('edid_sha256')
    if (not isinstance(output, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', output)
            or not isinstance(identity, str) or not re.fullmatch(r'[a-f0-9]{64}', identity)):
        return False
    for connector in drm.glob(f'card*-{output}'):
        try:
            if ((connector / 'status').read_text().strip() != 'connected'
                    or (connector / 'enabled').read_text().strip() != 'disabled'):
                continue
            data = (connector / 'edid').read_bytes()
            if len(data) < 128 or data[:8] != b'\x00\xff\xff\xff\xff\xff\xff\x00':
                continue
            length = 128 * (1 + data[126])
            if len(data) < length or any(sum(data[i:i+128]) % 256 for i in range(0, length, 128)):
                continue
            if hashlib.sha256(data[:length]).hexdigest() == identity:
                return True
        except OSError:
            continue
    return False


class DisplaySessionGuard:
    """Restart the desktop only after independently confirmed failed activation."""
    def __init__(self):
        self.key = None
        self.since = None

    def observe(self, now, display, physical_disabled):
        heartbeat = display.get('heartbeat_monotonic')
        failures, began = display.get('apply_failures'), display.get('apply_failure_since_monotonic')
        eligible = (now >= 120 and physical_disabled
                    and isinstance(heartbeat, (int, float)) and 0 <= now - heartbeat <= 15
                    and display.get('mode_policy') == 'auto'
                    and display.get('connector_status') == 'connected'
                    and display.get('present') is True and display.get('enabled') is False
                    and display.get('configured') is False
                    and display.get('error_operation') == 'apply' and bool(display.get('last_error'))
                    and type(failures) is int and failures >= 1
                    and isinstance(began, (int, float)) and 0 <= began <= now
                    and bool(display.get('target_mode')))
        if not eligible:
            self.key = self.since = None
            return False
        key = (display.get('output'), display.get('edid_sha256'))
        if key != self.key:
            self.key, self.since = key, now
        return failures >= 3 and now - began >= 60 and now - self.since >= 60


def recover_display(directory, player, display, wall_time):
    """Rate-limit desktop resets persistently, including across guard restarts."""
    previous = read_state(directory / 'last-display-restart.json').get('timestamp', 0)
    if wall_time - previous < 600:
        return False
    incident = directory / f'display-{int(wall_time)}'
    save_evidence(incident, player, {})
    (incident / 'display.json').write_text(json.dumps(display, indent=2) + '\n')
    (directory / 'last-display-restart.json').write_text(json.dumps({'timestamp': wall_time}) + '\n')
    LOG.error('Connected display remained disabled with repeated activation failures; restarting desktop session')
    try:
        subprocess.run(['systemctl', 'restart', 'display-manager.service', '--no-block'], check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        LOG.exception('Desktop restart failed; cooldown remains active')
    return True


def save_evidence(directory, state, blocked):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'incident.json').write_text(json.dumps({
        'timestamp': time.time(), 'player': state, 'blocked_tasks': blocked}, indent=2) + '\n')
    for name, command in (
        ('kernel.log', ['dmesg', '-T']),
        ('player.log', ['journalctl', '_SYSTEMD_USER_UNIT=camwall-player.service', '-n', '150', '--no-pager']),
    ):
        with (directory / name).open('w') as output:
            try:
                subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=5)
            except subprocess.TimeoutExpired:
                LOG.warning('Diagnostic command timed out: %s', name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--check', action='store_true', help='Print diagnosis without taking action')
    args = parser.parse_args()
    player_path = Path(f'/run/user/{args.uid}/camwall-player.json')
    display_path = Path(f'/run/user/{args.uid}/camwall-display.json')
    directory = Path('/var/lib/camwall-recovery')
    guard = Guard()
    display_guard = DisplaySessionGuard()
    acted = False
    while True:
        now = time.monotonic()
        state = read_state(player_path)
        display = read_state(display_path)
        physical_disabled = disabled_connector(display) if display.get('enabled') is False else False
        blocked = blocked_tasks() if unhealthy(state, now) else {}
        if args.check:
            print(json.dumps({'player_unhealthy': unhealthy(state, now), 'blocked_tasks': blocked,
                              'display_physically_disabled': physical_disabled,
                              'display_apply_failures': display.get('apply_failures', 0)}))
            return
        if display_guard.observe(now, display, physical_disabled):
            if recover_display(directory, state, display, time.time()):
                display_guard = DisplaySessionGuard()
        if guard.observe(now, state, blocked) and not acted:
            previous = read_state(directory / 'last-reboot.json').get('timestamp', 0)
            if time.time() - previous < 1800:
                LOG.error('Persistent firmware wait; automatic reboot suppressed by 30-minute cooldown')
                acted = True
            else:
                LOG.error('Player stalled and VideoCore kernel task blocked for 90s; saving diagnostics and rebooting')
                save_evidence(directory, state, blocked)
                (directory / 'last-reboot.json').write_text(json.dumps({'timestamp': time.time()}) + '\n')
                subprocess.run(['systemctl', 'reboot', '--no-block'], check=True, timeout=10)
                acted = True
        time.sleep(5)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    main()
