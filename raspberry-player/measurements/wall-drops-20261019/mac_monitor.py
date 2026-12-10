import argparse
import json
from pathlib import Path
import re
import socket
import subprocess
import time

parser=argparse.ArgumentParser()
parser.add_argument('--label',default='mac')
parser.add_argument('--seconds',type=int,default=210)
args=parser.parse_args()
directory = Path('/private/tmp/camwall-drop-diagnostics')
endpoint = directory / (args.label+'-vlc.sock')
log_path=directory/(args.label+'-vlc.log')
report_path=directory/(args.label+'-monitor.json')
report = {'samples': [], 'error': None}

def stats():
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(.3)
        connection.connect(str(endpoint))
        connection.sendall(b'stats\n')
        connection.shutdown(socket.SHUT_WR)
        data = b''
        while len(data) < 65536:
            chunk = connection.recv(8192)
            if not chunk:
                break
            data += chunk
    text = data.decode(errors='replace')
    result = {}
    for label, key in [('video decoded','decoded'),('frames displayed','displayed'),('frames lost','lost')]:
        match = re.search(r'\|\s*'+label+r'\s*:\s*(\d+)', text)
        if match:
            result[key] = int(match.group(1))
    return result

endpoint.unlink(missing_ok=True)
with log_path.open('w') as log:
    process = subprocess.Popen([
        '/Applications/VLC.app/Contents/MacOS/VLC', '--ignore-config',
        '--intf=dummy', '--extraintf=oldrc', '--rc-fake-tty', '--rc-unix='+str(endpoint),
        '--no-audio', '--vout=dummy', '--no-video-title-show', '--rtsp-tcp',
        '--network-caching=300', '--run-time='+str(args.seconds+30), '--play-and-exit',
        'rtsp://192.168.64.10:8554/camera_wall'], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        deadline = time.monotonic()+20
        while True:
            if process.poll() is not None:
                raise RuntimeError('Mac VLC exited: '+log_path.read_text()[-1500:])
            try:
                before = stats()
                if before.get('decoded',0)>2:
                    break
            except OSError:
                pass
            if time.monotonic()>deadline:
                raise RuntimeError('Mac VLC did not begin decoding')
            time.sleep(.2)
        print('MAC_MONITOR_READY',before,flush=True)
        for index in range(args.seconds):
            row = {'timestamp': time.time(), 'counts': stats()}
            report['samples'].append(row)
            report_path.write_text(json.dumps(report,indent=2)+'\n')
            if index % 30 == 0:
                print('MAC',row,flush=True)
            time.sleep(1)
    except BaseException as exc:
        report['error'] = repr(exc)
        print('MAC_MONITOR_ERROR',repr(exc),flush=True)
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        endpoint.unlink(missing_ok=True)
        report_path.write_text(json.dumps(report,indent=2)+'\n')
