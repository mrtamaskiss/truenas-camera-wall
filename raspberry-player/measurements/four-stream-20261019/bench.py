import json
import os
from pathlib import Path
import shlex
import socket
import statistics
import subprocess
import sys
import time

sys.path[:0] = ['/home/pi/.local/lib/camwall-player', '/home/pi/raspberry-player']
from camwall_player import Decoder, camera_urls, network_caching_ms, parse_video_stats
from measure_resources import snapshot

output = Path('/home/pi/raspberry-player/measurements/four-stream-20261019')
output.mkdir(parents=True, exist_ok=True)
report = {'stages': [], 'switches': [], 'error': None}
decoders = []

def save():
    (output / 'trial.json').write_text(json.dumps(report, indent=2) + '\n')

def stats(decoder):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(0.4)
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

def measure(label, seconds, active):
    stage = {'label': label, 'before': [stats(d) for d in active], 'samples': []}
    report['stages'].append(stage)
    previous = snapshot()
    for _ in range(seconds):
        time.sleep(1)
        current = snapshot()
        total = current['cpu_total'] - previous['cpu_total']
        idle = current['cpu_idle'] - previous['cpu_idle']
        row = {'system_cpu_pct': 100 * (total-idle) / total,
               'vlc_count': sum(p['vlc'] for p in current['processes'].values()),
               'player_pss_mib': sum(p['pss_kib'] for p in current['processes'].values()) / 1024,
               **{k: current[k] for k in ('available_mib', 'cma_free_mib', 'temperature_c')}}
        if active and not all(d.alive() and d.ready() for d in active):
            raise RuntimeError(label + ': decoder stopped or frame progress stalled')
        stage['samples'].append(row)
        previous = current
        save()
    stage['after'] = [stats(d) for d in active]
    stage['summary'] = {k: {op: round(fn(r[k] for r in stage['samples']), 2)
                              for op, fn in [('mean', statistics.mean), ('min', min), ('max', max)]}
                        for k in stage['samples'][0]}
    stage['frame_deltas'] = [{k: b.get(k, 0) - a.get(k, 0) for k in ('decoded', 'displayed', 'lost')}
                             for a, b in zip(stage['before'], stage['after'])]
    save()
    print(json.dumps({k:v for k,v in stage.items() if k != 'samples'}), flush=True)

try:
    # Copy only configured values into this transient service, never print URLs.
    for line in Path('/home/pi/.config/camwall-player/player.conf').read_text().splitlines():
        parts = shlex.split(line, comments=True)
        if parts and '=' in parts[0]:
            key, value = parts[0].split('=', 1)
            os.environ[key] = value
    urls = camera_urls(os.environ)
    if len(urls) != 4:
        raise RuntimeError('Expected exactly four configured cameras')
    subprocess.run(['systemctl', '--user', 'stop', 'camwall-player.service'], check=True, timeout=15)
    for index, url in enumerate(urls):
        decoder = Decoder(index, url, network_caching_ms(url, os.environ), len(urls), index + 1)
        decoders.append(decoder)
        deadline = time.monotonic() + 20
        while not decoder.ready():
            if not decoder.alive() or time.monotonic() > deadline:
                raise RuntimeError(f'Camera {index+1} failed to become ready')
            time.sleep(0.2)
        if index == 0 and not decoder.activate():
            raise RuntimeError('Cannot activate first trial window')
        print(f'Camera {index+1} ready', flush=True)
        if index == 2:
            measure('three-streams', 45, decoders)
        if index == 3:
            measure('four-streams', 90, decoders)
    for index in [1, 2, 3, 0, 3, 2, 1, 0]:
        if not decoders[index].ready():
            raise RuntimeError('Switch target stopped progressing')
        began = time.monotonic()
        activated = decoders[index].activate()
        report['switches'].append({'index': index+1, 'activated': activated,
                                   'activation_ms': round((time.monotonic()-began)*1000, 1)})
        save()
        if not activated:
            raise RuntimeError('Window activation failed')
        time.sleep(0.6)
    measure('four-streams-after-switching', 30, decoders)
except BaseException as exc:
    report['error'] = repr(exc)
    print('TRIAL ERROR', repr(exc), flush=True)
finally:
    save()
    for decoder in decoders:
        try:
            decoder.stop()
        except Exception as exc:
            print('STOP ERROR', repr(exc), flush=True)
    subprocess.run(['systemctl', '--user', 'start', 'camwall-player.service'], timeout=15)
    print('TRIAL FINISHED', flush=True)
