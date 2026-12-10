import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from evdev import InputDevice, ecodes, list_devices

root=Path('/home/pi/raspberry-player')
sys.path[:0]=[str(root)]
from camwall_player import parse_video_stats
directory=root/'measurements/offline-skip-20261028'
state_file=Path('/run/user/1000/camwall-player.json')
hud_file=Path('/run/user/1000/camwall-loading.json')
report={'transitions':[],'max_vlc_processes':0,'error':None}
device=None
last_release=0

def read(path):
    return json.loads(path.read_text())

def wait_for(predicate,timeout=40):
    deadline=time.monotonic()+timeout
    last=None
    while time.monotonic()<deadline:
        s=read(state_file)
        report['max_vlc_processes']=max(report['max_vlc_processes'],s['vlc_processes'])
        assert s['vlc_processes']<=2
        signature=(s['index'],s['loading_index'],s.get('preloaded_index'),tuple(s.get('unavailable_indices',[])))
        if signature!=last:
            report['transitions'].append({'time':time.monotonic(),
                **{k:s.get(k) for k in ['index','loading_index','preloaded_index','unavailable_indices','last_error']},
                'overlay':read(hud_file)})
            last=signature
        if predicate(s):return s
        time.sleep(.05)
    raise RuntimeError('Timeout: '+json.dumps(s))

def active(index):
    return wait_for(lambda s:s['index']==index and s['player_running'] and s['loading_index'] is None)

def tap(direction):
    global last_release
    remaining=.5-(time.monotonic()-last_release)
    if remaining>0:time.sleep(remaining)
    axis=device.absinfo(ecodes.ABS_X)
    x=axis.min+int((axis.max-axis.min)*(.8 if direction>0 else .2))
    device.write(ecodes.EV_ABS,ecodes.ABS_X,x)
    device.write(ecodes.EV_KEY,ecodes.BTN_TOUCH,1);device.syn();time.sleep(.08)
    last_release=time.monotonic()
    device.write(ecodes.EV_KEY,ecodes.BTN_TOUCH,0);device.syn()
    return last_release

def stats(name):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():continue
        try:
            args=(proc/'cmdline').read_bytes().split(b'\0')
            if not any(a.endswith(('/'+name).encode()) for a in args):continue
            endpoint=next(os.fsdecode(a).split('=',1)[1] for a in args if a.startswith(b'--rc-unix='))
            with socket.socket(socket.AF_UNIX) as c:
                c.settimeout(.4);c.connect(endpoint);c.sendall(b'stats\n');c.shutdown(socket.SHUT_WR);data=b''
                while len(data)<65536:
                    chunk=c.recv(8192)
                    if not chunk:break
                    data+=chunk
                return parse_video_stats(data.decode(errors='replace'))
        except (OSError,StopIteration):continue
    raise RuntimeError('Missing active stream '+name)

try:
    for path in list_devices():
        candidate=InputDevice(path)
        if 'BTT-HDMI7' in candidate.name:device=candidate;break
        candidate.close()
    assert device is not None
    active(1)
    wait_for(lambda s:s.get('preloaded_index')==2 and s['preload_ready'])
    tap(1);active(2)
    wait_for(lambda s:s.get('preloaded_index')==3 and s['preload_ready'])
    tap(1);active(3)
    before=stats('cam_3_S')
    began=tap(1)
    wait_for(lambda s:s.get('loading_index') in (4,5) or s['index'] in (4,5))
    time.sleep(.8)
    if read(state_file)['index']==3:
        during=stats('cam_3_S')
        report['old_picture_frames_during_failure']=during['displayed']-before['displayed']
    result=wait_for(lambda s:s['index'] in (4,5) and s['player_running'] and s['loading_index'] is None)
    if result['index']==4:
        report['camera4_recovered_during_test']=True
        tap(1);active(5)
    else:
        report['first_failed_selection_skipped_to_wall_ms']=round((time.monotonic()-began)*1000,1)
        assert 4 in result['unavailable_indices']
        report['actual_offline_skip_verified']=True
        began=tap(-1)
        result=active(3)
        report['known_offline_reverse_ms']=round((time.monotonic()-began)*1000,1)
        assert 4 in result['unavailable_indices']
        began=tap(1)
        active(5)
        report['known_offline_forward_ms']=round((time.monotonic()-began)*1000,1)
    # Restore the user's original visible camera 3 after the navigation checks.
    tap(-1)
    s=wait_for(lambda s:s['index'] in (3,4) and s['player_running'] and s['loading_index'] is None)
    if s['index']==4:tap(-1);active(3)
    time.sleep(.5)
    report['final_state']=read(state_file)
    report['final_overlay']=read(hud_file)
except BaseException as exc:
    report['error']=repr(exc)
    raise
finally:
    if device is not None:device.close()
    (directory/'validation.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    print('VALIDATION',json.dumps({k:v for k,v in report.items() if k!='transitions'},ensure_ascii=False),flush=True)
