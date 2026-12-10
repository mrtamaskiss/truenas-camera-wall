import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import time
from urllib.parse import urlsplit

sys.path[:0] = ['/home/pi/raspberry-player', '/home/pi/.local/lib/camwall-player']
from camwall_player import camera_urls, parse_video_stats
from measure_resources import snapshot

output = Path('/home/pi/raspberry-player/measurements/wall-added-20261019')
state_file = Path('/run/user/1000/camwall-player.json')
config_file = Path('/home/pi/.config/camwall-player/player.conf')
target_url = 'rtsp://192.168.64.10:8554/camera_wall'
report = {'switches': [], 'measurements': [], 'error': None}

def save():
    (output / 'verification.json').write_text(json.dumps(report, indent=2) + '\n')

def state():
    return json.loads(state_file.read_text())

def wait_for(predicate, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = state()
        if value.get('vlc_processes', 0) > 2:
            raise RuntimeError('More than two managed decoders')
        if predicate(value):
            return value
        time.sleep(0.1)
    raise RuntimeError('Player readiness timeout: ' + json.dumps(state()))

def select(delta, expected):
    signum = 'SIGUSR1' if delta > 0 else 'SIGUSR2'
    began = time.monotonic()
    subprocess.run(['systemctl', '--user', 'kill', '--kill-whom=main', '--signal='+signum,
                    'camwall-player.service'], check=True, timeout=3)
    value = wait_for(lambda s: s.get('player_running') and s.get('index') == expected
                              and s.get('loading_index') is None)
    row = {'target_index': expected, 'request_to_observed_ms': round((time.monotonic()-began)*1000, 1),
           'controller_switch_ms': value['last_switch_ms']}
    report['switches'].append(row)
    save()
    print('SWITCH', json.dumps(row), flush=True)

def counters():
    result = {}
    for path in Path('/run/user/1000').glob('camwall-*-*.sock'):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(.4)
            connection.connect(str(path))
            connection.sendall(b'stats\n')
            connection.shutdown(socket.SHUT_WR)
            data = b''
            while len(data) < 65536:
                chunk = connection.recv(8192)
                if not chunk:
                    break
                data += chunk
            result[path.name] = parse_video_stats(data.decode(errors='replace'))
    return result

def measure(label, seconds):
    row = {'label': label, 'initial_state': state(), 'before': counters(), 'samples': []}
    report['measurements'].append(row)
    previous = snapshot()
    began = time.monotonic()
    ticks = os.sysconf('SC_CLK_TCK')
    for _ in range(seconds):
        time.sleep(1)
        current = snapshot()
        total = current['cpu_total'] - previous['cpu_total']
        idle = current['cpu_idle'] - previous['cpu_idle']
        elapsed = current['time'] - previous['time']
        process_ticks = sum(max(0, v['ticks'] - previous['processes'][pid]['ticks'])
                            for pid, v in current['processes'].items() if pid in previous['processes'])
        sample = {'system_cpu_pct': 100*(total-idle)/total,
                  'player_cpu_one_core_pct': 100*process_ticks/ticks/elapsed,
                  'vlc_count': sum(p['vlc'] for p in current['processes'].values()),
                  **{k: current[k] for k in ('available_mib', 'cma_free_mib', 'temperature_c')}}
        if sample['vlc_count'] != 2:
            raise RuntimeError('Expected two stable VLC processes')
        row['samples'].append(sample)
        previous = current
        save()
    row['elapsed_seconds'] = round(time.monotonic()-began, 2)
    row['after'], row['final_state'] = counters(), state()
    row['summary'] = {k: {op: round(fn(r[k] for r in row['samples']), 2)
                         for op, fn in [('mean', statistics.mean), ('min', min), ('max', max)]}
                      for k in row['samples'][0]}
    if row['before'].keys() != row['after'].keys():
        raise RuntimeError('A player restarted during measurement')
    row['frame_deltas'] = {key: {k: row['after'][key][k] - before[k] for k in before}
                           for key, before in row['before'].items()}
    if any(value.get('displayed', 0) <= 0 for value in row['frame_deltas'].values()):
        raise RuntimeError('A stream stopped progressing')
    save()
    print('MEASUREMENT', json.dumps({k:v for k,v in row.items() if k!='samples'}), flush=True)

original = config_file.read_bytes()
report['initial_state'] = state()
environment = {}
for line in original.decode().splitlines():
    parts = shlex.split(line, comments=True)
    if parts and '=' in parts[0]:
        key, value = parts[0].split('=', 1)
        environment[key] = value
urls = camera_urls(environment)
if target_url not in urls:
    urls.append(target_url)
report['order'] = [urlsplit(url).path.rsplit('/', 1)[-1] for url in urls]
if len(urls) != 5 or urls[-1] != target_url:
    raise RuntimeError('Unexpected stream list; refusing to overwrite it')
backup = Path('/home/pi/.local/state/camwall-player') / ('backup-wall-20261019-'+str(time.monotonic_ns()))
backup.mkdir(mode=0o700, parents=True)
shutil.copy2(config_file, backup / 'player.conf')
report['backup_directory'] = str(backup)
assignment = 'STREAM_URLS="' + ' '.join(urls).replace('\\', '\\\\').replace('"', '\\"') + '"'
lines = original.decode().splitlines()
positions = [i for i, line in enumerate(lines) if line.lstrip().startswith('STREAM_URLS=')]
if len(positions) != 1:
    raise RuntimeError('Expected one STREAM_URLS assignment')
lines[positions[0]] = assignment
temporary = config_file.with_suffix('.conf.wall-update')
temporary.write_text('\n'.join(lines)+'\n')
temporary.chmod(0o600)
temporary.replace(config_file)
try:
    subprocess.run(['systemctl', '--user', 'restart', 'camwall-player.service'], check=True, timeout=15)
    wait_for(lambda s: s.get('player_running') and s.get('index') == 1 and s.get('count') == 5)
except BaseException:
    config_file.write_bytes(original)
    subprocess.run(['systemctl', '--user', 'restart', 'camwall-player.service'], timeout=15)
    raise
try:
    select(-1, 5)
    wait_for(lambda s: s.get('preloaded_index') == 1 and s.get('preload_ready'))
    measure('wall-visible-plus-vigi1', 20)
    select(-1, 4)
    wait_for(lambda s: s.get('preloaded_index') == 5 and s.get('preload_ready'))
    measure('tapo-visible-plus-wall', 20)
    select(1, 5)
    wait_for(lambda s: s.get('preloaded_index') == 1 and s.get('preload_ready'))
    # Restore the user's original visible camera (Tapo) with the new wall preloaded.
    select(-1, 4)
    wait_for(lambda s: s.get('preloaded_index') == 5 and s.get('preload_ready'))
except BaseException as exc:
    report['error'] = repr(exc)
    raise
finally:
    report['final_state'] = state()
    save()
    print('FINAL', json.dumps(report['final_state']), flush=True)
