import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time

root=Path('/home/pi/raspberry-player')
directory=root/'measurements/wall-drops-20261019'
installed=Path('/home/pi/.local/lib/camwall-player/camwall_player.py')
config=Path('/home/pi/.config/camwall-player/player.conf')
state_file=Path('/run/user/1000/camwall-player.json')
original_config=Path('/home/pi/.local/state/camwall-player/backup-wall-buffer-20261019-473100387443529/player.conf')
report={'switches':[],'error':None}
backup=Path('/home/pi/.local/state/camwall-player')/('backup-wall-exclude-20261019-'+str(time.monotonic_ns()))
backup.mkdir(mode=0o700,parents=True)
expected='3b61efd19f71f2c6fe63abcbe1010608627b377729c90daa085537001f274274'
assert hashlib.sha256(installed.read_bytes()).hexdigest()==expected,'Installed controller changed since inspection'
copies=[(installed,backup/'installed-player.py'),(root/'camwall_player.py',backup/'source-player.py'),
        (root/'test_player.py',backup/'test_player.py'),(config,backup/'before-deploy.conf'),
        (original_config,backup/'original-player.conf')]
for source,destination in copies:
    shutil.copy2(source,destination)
report['backup_directory']=str(backup)

def save():
    (directory/'deployment.json').write_text(json.dumps(report,indent=2)+'\n')

def state():
    return json.loads(state_file.read_text())

def wait_for(test):
    deadline=time.monotonic()+25
    while time.monotonic()<deadline:
        value=state()
        if value.get('vlc_processes',0)>2:
            raise RuntimeError('More than two managed decoders')
        if test(value):
            return value
        time.sleep(.1)
    raise RuntimeError('Readiness timeout: '+json.dumps(state()))

def stable(index,count):
    return wait_for(lambda s:s.get('player_running') and s.get('index')==index
                    and s.get('loading_index') is None and s.get('vlc_processes')==count
                    and (s.get('preload_ready') if count==2 else s.get('preloaded_index') is None))

def select(delta,index,count):
    began=time.monotonic()
    subprocess.run(['systemctl','--user','kill','--kill-whom=main',
                    '--signal='+('SIGUSR1' if delta>0 else 'SIGUSR2'),'camwall-player.service'],check=True)
    value=wait_for(lambda s:s.get('index')==index and s.get('player_running') and s.get('loading_index') is None)
    report['switches'].append({'index':index,'request_to_active_ms':round((time.monotonic()-began)*1000,1),
                               'controller_switch_ms':value['last_switch_ms']})
    stable(index,count)
    save()
    print('NAVIGATION',report['switches'][-1],flush=True)

try:
    for destination in [installed,root/'camwall_player.py']:
        shutil.copy2(directory/'camwall_player.py',destination)
        destination.chmod(0o644)
    shutil.copy2(directory/'test_player.py',root/'test_player.py')
    test=subprocess.run(['python3','-m','unittest','discover','-s',str(root),'-p','test_*.py','-v'],capture_output=True,text=True,timeout=30)
    report['tests_returncode']=test.returncode
    (directory/'pi-tests.log').write_text(test.stdout+test.stderr)
    if test.returncode:
        raise RuntimeError('Pi unit tests failed')
    # Start with the pre-investigation config, preserving all private settings.
    lines=original_config.read_text().splitlines()
    cache_position=next(i for i,line in enumerate(lines) if line.startswith('NETWORK_CACHING_OVERRIDES='))
    overrides=json.loads(shlex.split(lines[cache_position])[0].split('=',1)[1])
    overrides['camera_wall']=1000
    lines[cache_position]="NETWORK_CACHING_OVERRIDES='"+json.dumps(overrides,separators=(',',':'))+"'"
    replacements={'PRELOAD_NEXT':'1','PRELOAD_EXCLUDE':'camera_wall'}
    for key,value in replacements.items():
        positions=[i for i,line in enumerate(lines) if line.startswith(key+'=')]
        if positions:
            lines[positions[0]]=key+'='+value
        else:
            lines.append(key+'='+value)
    temporary=config.with_suffix('.conf.wall-exclude')
    temporary.write_text('\n'.join(lines)+'\n')
    temporary.chmod(0o600)
    temporary.replace(config)
    subprocess.run(['systemctl','--user','restart','camwall-player.service'],check=True,timeout=15)
    stable(1,2)
    select(-1,5,1)
    select(1,1,2)
    select(1,2,2)
    select(-1,1,2)
    select(-1,5,1)
    select(-1,4,1)
    select(1,5,1)
    time.sleep(5)
    subprocess.run(['python3',str(directory/'pi_phase.py'),'--label','deployed-wall-excluded','--seconds','60'],check=True)
    report['final_state']=state()
    report['installed_sha256']=hashlib.sha256(installed.read_bytes()).hexdigest()
    report['config_mode']=oct(config.stat().st_mode & 0o777)
    report['preload_exclude']='camera_wall'
    report['wall_cache_ms']=1000
except BaseException as exc:
    report['error']=repr(exc)
    for source,destination in [(backup/'installed-player.py',installed),(backup/'source-player.py',root/'camwall_player.py'),
                               (backup/'test_player.py',root/'test_player.py'),(backup/'original-player.conf',config)]:
        shutil.copy2(source,destination)
    subprocess.run(['systemctl','--user','restart','camwall-player.service'],timeout=15)
    raise
finally:
    save()
    print('DEPLOYMENT',json.dumps(report),flush=True)
