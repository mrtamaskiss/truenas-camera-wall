#!/usr/bin/env python3
"""Bounded live regression for the already-authorized HDMI mode repair."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time

BASE = Path('/home/pi/.local/state/camwall-player/display-auto-20261113')
ENV = os.environ.copy()
ENV.update(dict(line.split('=', 1) for line in subprocess.check_output(
    ['systemctl', '--user', 'show-environment'], text=True).splitlines() if '=' in line))

def run(args):
    return subprocess.check_output(args, text=True, env=ENV, timeout=5)

def read(name):
    return json.loads((Path('/run/user/1000') / name).read_text())

def output():
    return next(item for item in json.loads(run(['wlr-randr', '--json'])) if item['name']=='HDMI-A-1')

def stats():
    result = {}
    for path in Path('/run/user/1000').glob('camwall-*-*.sock'):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(.5)
            conn.connect(str(path))
            conn.sendall(b'stats\n')
            conn.shutdown(socket.SHUT_WR)
            data = b''
            while len(data) < 65536:
                chunk = conn.recv(8192)
                if not chunk:
                    break
                data += chunk
        text = data.decode(errors='replace')
        result[path.name] = {key: int(re.search(r'\|\s*'+label+r'\s*:\s*(\d+)', text)[1])
                            for key, label in [('displayed', 'frames displayed'), ('lost', 'frames lost')]}
    return result

def vlc_pids():
    return run(['pgrep', '-x', 'vlc']).split()

report = {'started': time.time(), 'before_output': output(), 'before_display': read('camwall-display.json'),
          'before_player': read('camwall-player.json'), 'before_stats': stats(), 'before_vlc_pids': vlc_pids()}
assert report['before_display']['configured']
assert report['before_display']['mode_policy'] == 'auto'
assert report['before_display']['detection'] == 'edid_preferred'
initial = report['before_display']['recoveries']
try:
    run(['wlr-randr', '--output', 'HDMI-A-1', '--pos', '168,0'])
    began = time.monotonic()
    report['injected_output'] = output()
    assert report['injected_output']['position'] == {'x':168,'y':0}
    while time.monotonic() - began < 15:
        state = read('camwall-display.json')
        if state['configured'] and state['recoveries'] > initial:
            report['automatic_repair_ms'] = round((time.monotonic() - began) * 1000, 1)
            break
        time.sleep(.1)
    else:
        raise RuntimeError('The display guard did not restore the expected mode')
    report['after_output'] = output()
    assert any(m.get('current') and m['width']==1024 and m['height']==600 for m in report['after_output']['modes'])
    time.sleep(10)
    report.update(after_display=read('camwall-display.json'), after_player=read('camwall-player.json'),
                  after_stats=stats(), after_vlc_pids=vlc_pids())
    assert report['before_vlc_pids'] == report['after_vlc_pids']
    assert report['after_player']['vlc_processes'] <= 2
    assert report['after_player']['player_running']
    report['counter_deltas'] = {name: {key: report['after_stats'][name][key]-values[key] for key in values}
                                for name, values in report['before_stats'].items()}
    report['verified'] = True
except BaseException as exc:
    report['error'] = str(exc)
    run(['wlr-randr', '--output', 'HDMI-A-1', '--on', '--custom-mode', '1024x600@60Hz',
         '--pos', '0,0', '--scale', '1', '--transform', 'normal'])
    raise
finally:
    (BASE / 'validation.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k in ['verified','error','automatic_repair_ms','counter_deltas']}, indent=2))
