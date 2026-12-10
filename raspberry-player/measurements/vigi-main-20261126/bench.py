"""Bounded Pi-only Vigi main-stream trial; never edit production stream URLs."""
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import statistics
import subprocess
import sys
import time

sys.path[:0] = ['/home/pi/.local/lib/camwall-player', '/home/pi/raspberry-player']
from camwall_player import Decoder, camera_urls, parse_video_stats
from measure_resources import snapshot

base = Path('/home/pi/.local/state/camwall-player/vigi-main-20261126')
report = {'stages': [], 'error': None, 'cleanup': [], 'config_changed': False}
decoders = []
production_stopped = False


def save():
    temporary = base / 'trial.tmp'
    temporary.write_text(json.dumps(report, indent=2) + '\n')
    temporary.replace(base / 'trial.json')


def stats(decoder):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(0.3)
        connection.connect(str(decoder.socket_path))
        connection.sendall(b'stats\n')
        connection.shutdown(socket.SHUT_WR)
        data = b''
        while len(data) < 65536:
            chunk = connection.recv(8192)
            if not chunk:
                break
            data += chunk
    return parse_video_stats(data.decode(errors='replace'))


def capacity(current):
    if current['cma_free_mib'] < 10 or current['available_mib'] < 120:
        raise RuntimeError('Capacity guard: low CMA or available memory')
    if current['temperature_c'] >= 85.5:
        raise RuntimeError('Capacity guard: temperature above 85.5 C')


def measure(label, seconds):
    stage = {'label': label, 'before': [stats(d) for d in decoders], 'samples': []}
    report['stages'].append(stage)
    previous = snapshot()
    hz = os.sysconf('SC_CLK_TCK')
    began = time.monotonic()
    busy = 0
    try:
        for _ in range(seconds):
            time.sleep(1)
            current = snapshot()
            dt = current['time'] - previous['time']
            total = current['cpu_total'] - previous['cpu_total']
            idle = current['cpu_idle'] - previous['cpu_idle']
            ticks = sum(max(0, p['ticks'] - previous['processes'][pid]['ticks'])
                        for pid, p in current['processes'].items() if pid in previous['processes'])
            row = {'system_cpu_pct': 100 * (total - idle) / total,
                   'player_cpu_one_core_pct': 100 * ticks / hz / dt,
                   'vlc_count': sum(p['vlc'] for p in current['processes'].values()),
                   'player_pss_mib': sum(p['pss_kib'] for p in current['processes'].values()) / 1024,
                   **{k: current[k] for k in ['available_mib', 'cma_free_mib', 'temperature_c']}}
            stage['samples'].append(row)
            stage['latest'] = [stats(d) for d in decoders]
            save()
            capacity(current)
            busy = busy + 1 if row['system_cpu_pct'] >= 93 else 0
            if busy >= 5:
                raise RuntimeError('Capacity guard: sustained 93% total CPU')
            if not all(d.alive() and d.ready() for d in decoders):
                raise RuntimeError('Decoder exited or displayed frames stopped progressing')
            previous = current
    finally:
        stage['seconds'] = time.monotonic() - began
        stage['after'] = stage.get('latest', stage['before'])
        stage['frame_deltas'] = [{k: b.get(k, 0) - a.get(k, 0)
                                  for k in ['decoded', 'displayed', 'lost']}
                                 for a, b in zip(stage['before'], stage['after'])]
        stage['displayed_fps'] = [round(d['displayed'] / stage['seconds'], 2)
                                  for d in stage['frame_deltas']]
        if stage['samples']:
            stage['summary'] = {
                k: {op: round(fn(r[k] for r in stage['samples']), 2)
                    for op, fn in [('mean', statistics.mean), ('min', min), ('max', max)]}
                for k in stage['samples'][0]}
        save()
        print(json.dumps({k: v for k, v in stage.items()
                          if k not in ['samples', 'before', 'after', 'latest']}), flush=True)
    if any(fps < 20 for fps in stage['displayed_fps']):
        raise RuntimeError('Quality guard: fewer than 20 displayed fps from a 25 fps source')
    if any(delta['lost'] >= 10 for delta in stage['frame_deltas']):
        raise RuntimeError('Quality guard: ten additional lost frames')


def interrupted(signum, _frame):
    raise RuntimeError(f'Trial interrupted by signal {signum}')


for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, interrupted)

try:
    for line in Path('/home/pi/.config/camwall-player/player.conf').read_text().splitlines():
        fields = shlex.split(line, comments=True)
        if fields and '=' in fields[0]:
            key, value = fields[0].split('=', 1)
            os.environ[key] = value
    urls = camera_urls(os.environ)
    if len(urls) != 5 or not all(urls[i].endswith(f'/cam_{i + 1}_S') for i in range(3)):
        raise RuntimeError('Expected the current five-entry production list')
    report['restoring_index'] = json.loads((base / 'before-player.json').read_text())['index']
    subprocess.run(['systemctl', '--user', 'stop', 'camwall-player.service'], check=True, timeout=15)
    production_stopped = True
    for index in [0, 1]:
        capacity(snapshot())
        url = urls[index][:-1] + 'M'
        decoder = Decoder(index, url, 1000, len(urls), index + 1)
        decoders.append(decoder)
        deadline = time.monotonic() + 25
        while not decoder.ready():
            if not decoder.alive() or time.monotonic() > deadline:
                raise RuntimeError(f'Main camera {index + 1} did not become ready within 25 seconds')
            capacity(snapshot())
            time.sleep(0.3)
        if index == 0 and not decoder.activate():
            raise RuntimeError('Cannot activate main-camera preview')
        print(f'READY main camera {index + 1}; active decoders {len(decoders)}', flush=True)
        time.sleep(3)
        measure('one-main' if index == 0 else 'two-mains', 25)
except BaseException as exc:
    report['error'] = repr(exc)
    print('TRIAL STOP', repr(exc), flush=True)
finally:
    for decoder in decoders:
        if decoder.alive():
            decoder.process.terminate()
    for decoder in decoders:
        try:
            decoder.stop()
            report['cleanup'].append({'camera': decoder.index + 1, 'stopped': True})
        except Exception as exc:
            report['cleanup'].append({'camera': decoder.index + 1, 'error': repr(exc)})
    if production_stopped and not any(d.alive() for d in decoders):
        subprocess.run(['systemctl', '--user', 'start', 'camwall-player.service'], check=True, timeout=15)
        began = time.monotonic()
        state_path = Path('/run/user/1000/camwall-player.json')
        for _ in range(50):
            state = json.loads(state_path.read_text())
            if state['heartbeat_monotonic'] >= began:
                break
            time.sleep(0.1)
        if report.get('restoring_index') == 5 and state['index'] == 1:
            subprocess.run(['systemctl', '--user', 'kill', '--kill-whom=main',
                            '--signal=SIGUSR2', 'camwall-player.service'], check=True, timeout=4)
        report['production_restarted'] = True
    save()
    print('TRIAL FINISHED', flush=True)
