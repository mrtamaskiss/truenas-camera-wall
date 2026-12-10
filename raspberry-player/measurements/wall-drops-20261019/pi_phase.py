import argparse
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import time
from urllib.parse import urlsplit

sys.path[:0] = ['/home/pi/raspberry-player', '/home/pi/.local/lib/camwall-player']
from camwall_player import parse_video_stats
from measure_resources import snapshot

parser=argparse.ArgumentParser()
parser.add_argument('--label',required=True)
parser.add_argument('--seconds',type=int,default=60)
args=parser.parse_args()
directory=Path('/home/pi/raspberry-player/measurements/wall-drops-20261019')
directory.mkdir(parents=True,exist_ok=True)
state_file=Path('/run/user/1000/camwall-player.json')

def video_counters():
    paths={}
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            command=(proc/'cmdline').read_bytes().split(b'\0')
            if not command or Path(os.fsdecode(command[0])).name!='vlc':
                continue
            endpoint=next(os.fsdecode(c).split('=',1)[1] for c in command if c.startswith(b'--rc-unix='))
            url=next(os.fsdecode(c) for c in command if c.startswith(b'rtsp://'))
            paths[endpoint]=(urlsplit(url).path.rsplit('/',1)[-1],proc.name)
        except (OSError,StopIteration):
            continue
    result={}
    for endpoint,(name,pid) in paths.items():
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(.3)
            connection.connect(endpoint)
            connection.sendall(b'stats\n')
            connection.shutdown(socket.SHUT_WR)
            data=b''
            while len(data)<65536:
                chunk=connection.recv(8192)
                if not chunk:
                    break
                data+=chunk
            result[name]={'pid':pid,**parse_video_stats(data.decode(errors='replace'))}
    return result

def network():
    root=Path('/sys/class/net/wlan0/statistics')
    return {k:int((root/k).read_text()) for k in ['rx_bytes','rx_packets','rx_errors','rx_dropped','tx_errors']}

report={'label':args.label,'start_timestamp':time.time(),'state_before':json.loads(state_file.read_text()),
        'network_before':network(),'before':video_counters(),'samples':[]}
report['wireless']=Path('/proc/net/wireless').read_text()
previous=snapshot()
began=time.monotonic()
try:
    for index in range(args.seconds):
        time.sleep(1)
        current=snapshot()
        total=current['cpu_total']-previous['cpu_total']
        idle=current['cpu_idle']-previous['cpu_idle']
        row={'timestamp':time.time(),'system_cpu_pct':100*(total-idle)/total,
             'vlc_count':sum(v['vlc'] for v in current['processes'].values()),
             **{k:current[k] for k in ['available_mib','cma_free_mib','temperature_c']},
             'videos':video_counters()}
        report['samples'].append(row)
        previous=current
        (directory/(args.label+'.json')).write_text(json.dumps(report,indent=2)+'\n')
    report['after']=video_counters()
    report['state_after']=json.loads(state_file.read_text())
    report['elapsed_seconds']=round(time.monotonic()-began,2)
    report['end_timestamp']=time.time()
    report['network_delta']={k:value-report['network_before'][k] for k,value in network().items()}
    report['summary']={k:{op:round(fn(row[k] for row in report['samples']),2)
                          for op,fn in [('mean',statistics.mean),('min',min),('max',max)]}
                       for k in ['system_cpu_pct','vlc_count','available_mib','cma_free_mib','temperature_c']}
    report['frame_deltas']={name:{k:after[k]-report['before'][name][k] for k in ['decoded','displayed','lost']}
                            for name,after in report['after'].items()
                            if name in report['before'] and after['pid']==report['before'][name]['pid']}
except BaseException as exc:
    report['error']=repr(exc)
    raise
finally:
    (directory/(args.label+'.json')).write_text(json.dumps(report,indent=2)+'\n')
    print('PHASE',json.dumps({k:v for k,v in report.items() if k!='samples'}),flush=True)
