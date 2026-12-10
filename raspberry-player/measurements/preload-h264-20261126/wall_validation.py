import pathlib,time,json,os,socket,re,urllib.request,sys,statistics
base=pathlib.Path('/home/pi/.local/state/camwall-player/preload-h264-20261126')
def snap():
 procs={}
 for f in pathlib.Path('/proc').glob('[0-9]*/stat'):
  try:
   s=f.read_text(); fields=s[s.rfind(')')+2:].split(); comm=s[s.find('(')+1:s.rfind(')')]
   if comm in ['vlc','labwc','python3']:
    procs[f.parent.name]={'name':comm,'ticks':int(fields[11])+int(fields[12]),'state':fields[0]}
  except (OSError,ValueError):pass
 out={'mono':time.monotonic(),'cpu':list(map(int,pathlib.Path('/proc/stat').read_text().splitlines()[0].split()[1:9])),'processes':procs,'temperature_c':int(pathlib.Path('/sys/class/thermal/thermal_zone0/temp').read_text())/1000,'cma_free_mib':int(next(x.split()[1] for x in pathlib.Path('/proc/meminfo').read_text().splitlines() if x.startswith('CmaFree:')))/1024,'stats':{},'player':json.loads(pathlib.Path('/run/user/1000/camwall-player.json').read_text()),'freq_khz':pathlib.Path('/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq').read_text().strip()}
 for f in pathlib.Path('/run/user/1000').glob('camwall-*-*.sock'):
  try:
   with socket.socket(socket.AF_UNIX) as s:
    s.settimeout(.35);s.connect(str(f));s.sendall(b'stats\n');s.shutdown(socket.SHUT_WR);b=b''
    while len(b)<65536:
     x=s.recv(4096)
     if not x:break
     b+=x
   out['stats'][f.name]={k:int(v) for k,v in re.findall(r'(video decoded|frames displayed|frames lost)\s*:\s*(\d+)',b.decode(errors='replace'))}
  except OSError:pass
 return out
a=snap();rows=[];hz=os.sysconf('SC_CLK_TCK')
for i in range(int(sys.argv[2])):
 time.sleep(1);b=snap();dt=b['mono']-a['mono'];d=[y-x for x,y in zip(a['cpu'],b['cpu'])]
 row={'seconds':dt,'total_cpu_pct':100*(1-(d[3]+d[4])/sum(d)),'temperature_c':b['temperature_c'],'cma_free_mib':b['cma_free_mib'],'recoveries':b['player']['recoveries'],'freq_khz':b['freq_khz'],'camera':b['player']['camera'],'vlc_processes':b['player']['vlc_processes'],'frame_age_seconds':b['player']['frame_age_seconds'],'process_cpu_one_core':{},'videos':{}}
 for k,v in b['processes'].items():
  if k in a['processes']:
   c=100*(v['ticks']-a['processes'][k]['ticks'])/hz/dt;row['process_cpu_one_core'][v['name']]=row['process_cpu_one_core'].get(v['name'],0)+c
 for k,v in b['stats'].items():
  if k in a['stats']:row['videos'][k]={label:v.get(label,0)-a['stats'][k].get(label,0) for label in v}
 rows.append(row);a=b
summary={k:{'mean':round(statistics.mean(r[k] for r in rows),2),'min':round(min(r[k] for r in rows),2),'max':round(max(r[k] for r in rows),2)} for k in ['total_cpu_pct','temperature_c','cma_free_mib','frame_age_seconds','vlc_processes','recoveries']}
summary['process_cpu_one_core_mean']={k:round(statistics.mean(r['process_cpu_one_core'].get(k,0) for r in rows),2) for k in set().union(*(r['process_cpu_one_core'] for r in rows))}
summary['video_deltas']={k:{label:sum(r['videos'].get(k,{}).get(label,0) for r in rows) for label in ['video decoded','frames displayed','frames lost']} for k in set().union(*(r['videos'] for r in rows))}
summary['seconds']=sum(r['seconds'] for r in rows);summary['camera_names']=sorted({r['camera'] for r in rows})
report={'summary':summary,'samples':rows,'final':a}
try:report['analytics_latest']=json.load(urllib.request.urlopen('http://192.168.65.19:8090/api',timeout=3)).get('latest')
except Exception as e:report['analytics_error']=str(e)
(base/(sys.argv[1]+'.json')).write_text(json.dumps(report,indent=2));print(json.dumps(summary,indent=2),flush=True)
