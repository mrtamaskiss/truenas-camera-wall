import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from evdev import InputDevice, ecodes, list_devices

root=Path('/home/pi/raspberry-player')
sys.path[:0]=[str(root),'/home/pi/.local/lib/camwall-player']
from camwall_player import parse_video_stats

directory=root/'measurements/loading-20261028'
state_file=Path('/run/user/1000/camwall-player.json')
hud_file=Path('/run/user/1000/camwall-loading.json')
report={'touches':[],'max_vlc_processes':0,'error':None}
for line in subprocess.check_output(['systemctl','--user','show-environment'],text=True).splitlines():
    if '=' in line:
        key,value=line.split('=',1)
        os.environ[key]=value

def read(path):
    return json.loads(path.read_text()) if path.exists() else {}

def wait_for(predicate,timeout=25):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        state,hud=read(state_file),read(hud_file)
        report['max_vlc_processes']=max(report['max_vlc_processes'],state.get('vlc_processes',0))
        assert state.get('vlc_processes',0)<=2
        if predicate(state,hud):
            return state,hud
        time.sleep(.02)
    raise RuntimeError('Timed out: '+json.dumps([state,hud]))

def active(index,count):
    return wait_for(lambda s,h:s.get('player_running') and s.get('index')==index
                    and s.get('loading_index') is None and s.get('vlc_processes')==count
                    and not h.get('visible') and (s.get('preload_ready') if count==2 else True))

devices=[InputDevice(path) for path in list_devices()]
device=next(d for d in devices if 'BTT-HDMI7' in d.name)
for other in devices:
    if other is not device:
        other.close()
axis=device.absinfo(ecodes.ABS_X)

def tap(direction):
    x=axis.min+int((axis.max-axis.min)*(.8 if direction>0 else .2))
    device.write(ecodes.EV_ABS,ecodes.ABS_X,x)
    device.write(ecodes.EV_KEY,ecodes.BTN_TOUCH,1)
    device.syn()
    time.sleep(.08)
    began=time.monotonic()
    device.write(ecodes.EV_KEY,ecodes.BTN_TOUCH,0)
    device.syn()
    return began

def shown(text,began):
    state,hud=wait_for(lambda s,h:h.get('visible') and h.get('text')==text,timeout=5)
    row={'text':text,'release_to_observed_feedback_ms':round((time.monotonic()-began)*1000,1),
         'visible_camera_at_feedback':state.get('index')}
    report['touches'].append(row)
    print('FEEDBACK',row,flush=True)
    return row

def stream_stats(name):
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args=(proc/'cmdline').read_bytes().split(b'\0')
            if not any(arg.endswith(('/'+name).encode()) for arg in args):
                continue
            endpoint=next(os.fsdecode(arg).split('=',1)[1] for arg in args if arg.startswith(b'--rc-unix='))
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(.4)
                connection.connect(endpoint)
                connection.sendall(b'stats\n')
                connection.shutdown(socket.SHUT_WR)
                data=b''
                while len(data)<65536:
                    chunk=connection.recv(8192)
                    if not chunk:break
                    data+=chunk
                return parse_video_stats(data.decode(errors='replace'))
        except (OSError,StopIteration):
            continue
    raise RuntimeError('Missing stream '+name)

try:
    active(1,2)
    before=stream_stats('cam_1_S')
    began=tap(-1)
    shown('Kamerafal betöltése…',began)
    time.sleep(.3)
    subprocess.run(['grim','-g','200,480 624x112','/tmp/camwall-touch-loading.png'],check=True,timeout=5)
    during=stream_stats('cam_1_S')
    assert during['displayed']>before['displayed']
    report['old_picture_frame_progress_during_loading']=during['displayed']-before['displayed']
    active(5,1)
    time.sleep(.2)
    subprocess.run(['grim','-g','200,480 624x112','/tmp/camwall-touch-loaded.png'],check=True,timeout=5)
    report['cold_touch_to_wall_ms']=round((time.monotonic()-began)*1000,1)
    began=tap(1)
    shown('1. kamera betöltése…',began)
    active(1,2)
    began=tap(1)
    active(2,2)
    report['warm_touch_to_stable_ms']=round((time.monotonic()-began)*1000,1)
    began=tap(-1)
    shown('1. kamera betöltése…',began)
    time.sleep(.5)
    began=tap(-1)
    shown('Kamerafal betöltése…',began)
    active(5,1)
    time.sleep(2)
    pid=read(hud_file)['pid']
    def ticks():
        fields=Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()
        return int(fields[11])+int(fields[12])
    first=ticks()
    before=stream_stats('camera_wall')
    started=time.monotonic()
    time.sleep(20)
    elapsed=time.monotonic()-started
    report['hidden_overlay_idle_cpu_one_core_pct']=round(100*(ticks()-first)/os.sysconf('SC_CLK_TCK')/elapsed,3)
    report['hidden_overlay_pss_mib']=round(sum(int(line.split()[1]) for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines() if line.startswith('Pss:'))/1024,2)
    after=stream_stats('camera_wall')
    report['wall_lost_increment_during_idle_check']=after['lost']-before['lost']
    report['final_state']=read(state_file)
    report['final_overlay']=read(hud_file)
except BaseException as exc:
    report['error']=repr(exc)
    raise
finally:
    device.close()
    (directory/'validation.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    print('VALIDATION',json.dumps(report,ensure_ascii=False),flush=True)
