"""Recheck the two wall pairs after a longer decoder-startup settling period."""
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import time

sys.path[:0] = ['/home/pi/.local/lib/camwall-player', '/home/pi/raspberry-player']
from camwall_player import parse_video_stats
from measure_resources import snapshot

base = Path('/home/pi/.local/state/camwall-player/preload-h264-20261126/followup')
base.mkdir(mode=0o700, exist_ok=True)
state_file = Path('/run/user/1000/camwall-player.json')
report = {'pairs': [], 'switches': [], 'error': None}


def save():
    temporary = base / 'next-pairs.tmp'
    temporary.write_text(json.dumps(report, indent=2) + '\n')
    temporary.replace(base / 'next-pairs.json')


def state():
    return json.loads(state_file.read_text())


def counters():
    result = {}
    for f in state_file.parent.glob('camwall-*-*.sock'):
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(0.25)
                s.connect(str(f))
                s.sendall(b'stats\n')
                s.shutdown(socket.SHUT_WR)
                data = b''
                while len(data) < 65536:
                    chunk = s.recv(8192)
                    if not chunk:
                        break
                    data += chunk
            result[f.name] = parse_video_stats(data.decode(errors='replace'))
        except OSError:
            pass
    return result


def decoder_devices():
    players = []
    for file in Path('/proc').glob('[0-9]*/cmdline'):
        try:
            args = [x.decode(errors='replace') for x in file.read_bytes().split(b'\0') if x]
            if not args or Path(args[0]).name != 'vlc':
                continue
            rc = next(x.split('=', 1)[1] for x in args if x.startswith('--rc-unix='))
            devices = []
            for fd in (file.parent / 'fd').iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if target.startswith(('/dev/video', '/dev/vchiq', '/dev/vcsm', '/dev/dri/')):
                    entry = {'path': target}
                    name = Path('/sys/class/video4linux') / Path(target).name / 'name'
                    if name.exists():
                        entry['device_name'] = name.read_text().strip()
                    devices.append(entry)
            players.append({'pid': int(file.parent.name), 'camera': args[-1].rsplit('/', 1)[-1],
                            'socket': Path(rc).name, 'devices': devices})
        except (OSError, StopIteration):
            pass
    return players


def settled(index, seconds=30):
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        s = state()
        if (s['index'] == index and s['loading_index'] is None
                and s['preloaded_index'] == index % s['count'] + 1
                and s['preload_ready'] and s['vlc_processes'] == 2
                and s['frame_age_seconds'] is not None and s['frame_age_seconds'] < 2):
            return s
        time.sleep(0.2)
    raise RuntimeError(f'Pair for camera {index} did not become ready: {s}')


def measure(index, seconds):
    initial = settled(index)
    # Exclude the initial decoder startup from loss deltas.
    time.sleep(20 if index == 4 else 3)
    pair = {'visible_index': index, 'initial_state': initial, 'before': counters(),
            'decoder_devices': decoder_devices(), 'samples': []}
    report['pairs'].append(pair)
    old = snapshot()
    began = time.monotonic()
    try:
        for _ in range(seconds):
            time.sleep(1)
            cur = snapshot()
            total = cur['cpu_total'] - old['cpu_total']
            idle = cur['cpu_idle'] - old['cpu_idle']
            ticks = sum(max(0, p['ticks'] - old['processes'][pid]['ticks'])
                        for pid, p in cur['processes'].items() if pid in old['processes'])
            s = state()
            row = {'system_cpu_pct': 100 * (total - idle) / total,
                   'player_cpu_one_core_pct': 100 * ticks / os.sysconf('SC_CLK_TCK') / (cur['time'] - old['time']),
                   'player_pss_mib': sum(p['pss_kib'] for p in cur['processes'].values()) / 1024,
                   'vlc_count': sum(p['vlc'] for p in cur['processes'].values()),
                   'frame_age_seconds': s['frame_age_seconds'],
                   **{k: cur[k] for k in ('available_mib', 'cma_free_mib', 'temperature_c')}}
            pair['samples'].append(row)
            save()
            if s['index'] != index or s['loading_index'] is not None or s['vlc_processes'] != 2:
                raise RuntimeError('Selected camera/pair changed during sample')
            if s['frame_age_seconds'] is None or s['frame_age_seconds'] >= 3:
                raise RuntimeError('Visible frame counters became stale')
            if cur['cma_free_mib'] < 10 or cur['temperature_c'] >= 85:
                raise RuntimeError('Production pair reached capacity guard')
            old = cur
    finally:
        pair['elapsed_seconds'] = time.monotonic() - began
        pair['after'] = counters()
        pair['final_state'] = state()
        pair['frame_deltas'] = {
            k: {label: v.get(label, 0) - pair['before'][k].get(label, 0)
                for label in ['decoded', 'displayed', 'lost']}
            for k, v in pair['after'].items() if k in pair['before']}
        pair['displayed_fps'] = {k: round(v['displayed'] / pair['elapsed_seconds'], 2)
                                 for k, v in pair['frame_deltas'].items()}
        if pair['samples']:
            pair['summary'] = {
                k: {op: round(fn(r[k] for r in pair['samples']), 2)
                    for op, fn in [('mean', statistics.mean), ('min', min), ('max', max)]}
                for k in pair['samples'][0]}
        save()
        print(json.dumps({k: v for k, v in pair.items() if k not in ['samples', 'before', 'after']}), flush=True)


try:
    subprocess.run(['systemctl', '--user', 'kill', '--kill-whom=main',
                    '--signal=SIGUSR2', 'camwall-player.service'], check=True, timeout=4)
    for index in [4, 5]:
        measure(index, 55 if index == 5 else 25)
        began = time.monotonic()
        subprocess.run(['systemctl', '--user', 'kill', '--kill-whom=main',
                        '--signal=SIGUSR1', 'camwall-player.service'], check=True, timeout=4)
        target = index % 5 + 1
        deadline = began + 30
        while time.monotonic() < deadline:
            s = state()
            if s['index'] == target and s['loading_index'] is None:
                report['switches'].append({'from': index, 'to': target,
                    'request_to_active_ms': round(1000 * (time.monotonic() - began), 1),
                    'controller_switch_ms': s['last_switch_ms']})
                save()
                break
            time.sleep(0.04)
        else:
            raise RuntimeError(f'Warm switch to {target} did not finish')
    settled(1)
    subprocess.run(['systemctl', '--user', 'kill', '--kill-whom=main',
                    '--signal=SIGUSR2', 'camwall-player.service'], check=True, timeout=4)
    report['final_state'] = settled(5)
except BaseException as exc:
    report['error'] = repr(exc)
finally:
    if state()['index'] == 4:
        subprocess.run(['systemctl', '--user', 'kill', '--kill-whom=main',
                        '--signal=SIGUSR1', 'camwall-player.service'], check=True, timeout=4)
        report['restored_wall'] = settled(5)
    save()
    print('WALL FOLLOWUP FINISHED', report['error'], flush=True)
