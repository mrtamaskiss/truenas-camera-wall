"""Bounded Pi-only decoder trial; production code/config stays unchanged."""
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
from camwall_player import Decoder, camera_urls, network_caching_ms, parse_video_stats
from measure_resources import snapshot

output = Path('/home/pi/.local/state/camwall-player/preload-gles2-20261126')
output.mkdir(mode=0o700, parents=True, exist_ok=True)
report = {'stages': [], 'switches': [], 'error': None, 'cleanup': []}
decoders = []
stopped_production = False
hz = os.sysconf('SC_CLK_TCK')
labwc_pid = subprocess.check_output(['pgrep', '-x', 'labwc'], text=True).strip()


def save():
    target = output / 'trial.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, indent=2) + '\n')
    temporary.replace(target)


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


def compositor_ticks():
    fields = Path(f'/proc/{labwc_pid}/stat').read_text().rsplit(')', 1)[1].split()
    return int(fields[11]) + int(fields[12])


def capacity(row):
    if row['cma_free_mib'] < 10:
        raise RuntimeError('Capacity guard: less than 10 MiB free CMA')
    if row['available_mib'] < 100:
        raise RuntimeError('Capacity guard: less than 100 MiB available RAM')


def measure(label, seconds):
    stage = {'label': label, 'cameras': [d.index + 1 for d in decoders],
             'before': [stats(d) for d in decoders], 'samples': []}
    report['stages'].append(stage)
    previous = snapshot()
    old_labwc = compositor_ticks()
    busy = hot = 0
    started = time.monotonic()
    try:
        for _ in range(seconds):
            time.sleep(1)
            current = snapshot()
            elapsed = current['time'] - previous['time']
            total = current['cpu_total'] - previous['cpu_total']
            idle = current['cpu_idle'] - previous['cpu_idle']
            labwc = compositor_ticks()
            ticks = sum(max(0, v['ticks'] - previous['processes'][pid]['ticks'])
                        for pid, v in current['processes'].items()
                        if pid in previous['processes'])
            row = {'system_cpu_pct': 100 * (total - idle) / total,
                   'player_cpu_one_core_pct': 100 * ticks / hz / elapsed,
                   'labwc_cpu_one_core_pct': 100 * (labwc - old_labwc) / hz / elapsed,
                   'vlc_count': sum(p['vlc'] for p in current['processes'].values()),
                   'player_pss_mib': sum(p['pss_kib'] for p in current['processes'].values()) / 1024,
                   **{k: current[k] for k in ('available_mib', 'cma_free_mib', 'temperature_c')}}
            stage['samples'].append(row)
            stage['latest_counters'] = [stats(d) for d in decoders]
            busy = busy + 1 if row['system_cpu_pct'] > 92 else 0
            hot = hot + 1 if row['temperature_c'] >= 84.5 else 0
            save()
            capacity(row)
            if busy >= 5 or hot >= 5:
                raise RuntimeError('Capacity guard: sustained CPU/temperature limit')
            if not all(d.alive() and d.ready() for d in decoders):
                raise RuntimeError('Decoder exited or frame progress became stale')
            losses = sum(b.get('lost', 0) - a.get('lost', 0)
                         for a, b in zip(stage['before'], stage['latest_counters']))
            if losses >= 10:
                raise RuntimeError('Performance guard: ten additional lost frames')
            previous, old_labwc = current, labwc
    finally:
        stage['elapsed_seconds'] = time.monotonic() - started
        stage['after'] = stage.get('latest_counters', stage['before'])
        if stage['samples']:
            stage['summary'] = {
                k: {op: round(fn(r[k] for r in stage['samples']), 2)
                    for op, fn in [('mean', statistics.mean), ('min', min), ('max', max)]}
                for k in stage['samples'][0]}
        stage['frame_deltas'] = [
            {k: b.get(k, 0) - a.get(k, 0) for k in ('decoded', 'displayed', 'lost')}
            for a, b in zip(stage['before'], stage['after'])]
        save()
        print(json.dumps({k: v for k, v in stage.items()
                          if k not in ['samples', 'before', 'after', 'latest_counters']}), flush=True)


def interrupted(signum, _frame):
    raise RuntimeError(f'Trial interrupted by signal {signum}')


for signum in (signal.SIGTERM, signal.SIGINT):
    signal.signal(signum, interrupted)

try:
    for line in Path('/home/pi/.config/camwall-player/player.conf').read_text().splitlines():
        parts = shlex.split(line, comments=True)
        if parts and '=' in parts[0]:
            key, value = parts[0].split('=', 1)
            os.environ[key] = value
    urls = camera_urls(os.environ)
    if len(urls) != 5 or not urls[-1].endswith('/camera_wall'):
        raise RuntimeError('Expected the five-camera list with the wall last')
    subprocess.run(['systemctl', '--user', 'stop', 'camwall-player.service'], check=True, timeout=15)
    stopped_production = True
    for count, index in enumerate([4, 0, 1, 2, 3], 1):
        capacity(snapshot())
        decoder = Decoder(index, urls[index], network_caching_ms(urls[index], os.environ), len(urls), count)
        decoders.append(decoder)
        deadline = time.monotonic() + 20
        while not decoder.ready():
            if not decoder.alive() or time.monotonic() > deadline:
                raise RuntimeError(f'Camera {index + 1} failed to become ready')
            capacity(snapshot())
            time.sleep(0.25)
        if count == 1 and not decoder.activate():
            raise RuntimeError('Cannot activate wall trial window')
        print(f'READY camera={index + 1} decoders={count}', flush=True)
        measure(['wall-only', 'wall-plus-next', 'three-streams', 'four-streams', 'five-streams'][count - 1],
                [20, 45, 20, 20, 45][count - 1])
    for decoder in [*decoders, *reversed(decoders)]:
        if not decoder.ready():
            raise RuntimeError('Switch target not fresh')
        began = time.monotonic()
        activated = decoder.activate()
        report['switches'].append({'index': decoder.index + 1, 'activated': activated,
                                   'activation_ms': round((time.monotonic() - began) * 1000, 1)})
        save()
        if not activated:
            raise RuntimeError('Cannot activate warmed camera')
        time.sleep(0.5)
    measure('five-streams-after-switching', 20)
except BaseException as exc:
    report['error'] = repr(exc)
    print('TRIAL ERROR', repr(exc), flush=True)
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
    if stopped_production and not any(d.alive() for d in decoders):
        result = subprocess.run(['systemctl', '--user', 'start', 'camwall-player.service'], timeout=15)
        report['production_restart_returncode'] = result.returncode
    save()
    print('TRIAL FINISHED', flush=True)
