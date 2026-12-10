#!/usr/bin/env python3
"""Sample Linux CPU and proportional RAM for the running Camwall player(s)."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import time


def snapshot():
    cpu = [int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
    memory = {line.split(':')[0]: int(line.split()[1])
              for line in Path('/proc/meminfo').read_text().splitlines()}
    processes = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / 'cmdline').read_bytes().split(b'\0')
            if not command:
                continue
            is_vlc = Path(os.fsdecode(command[0])).name == 'vlc'
            is_controller = any(v.endswith(b'/camwall_player.py') for v in command)
            if not (is_vlc or is_controller):
                continue
            fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
            pss = sum(int(line.split()[1]) for line in
                      (entry / 'smaps_rollup').read_text().splitlines()
                      if line.startswith('Pss:'))
            processes[entry.name] = {'ticks': int(fields[11]) + int(fields[12]),
                                     'pss_kib': pss, 'vlc': is_vlc}
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return {'time': time.monotonic(), 'cpu_total': sum(cpu),
            'cpu_idle': cpu[3] + cpu[4], 'processes': processes,
            'available_mib': memory['MemAvailable'] / 1024,
            'cma_free_mib': memory.get('CmaFree', 0) / 1024,
            'temperature_c': int(Path('/sys/class/thermal/thermal_zone0/temp').read_text()) / 1000}


def measure(seconds):
    ticks = os.sysconf('SC_CLK_TCK')
    previous = snapshot()
    rows = []
    for _ in range(seconds):
        time.sleep(1)
        current = snapshot()
        elapsed = current['time'] - previous['time']
        total = current['cpu_total'] - previous['cpu_total']
        idle = current['cpu_idle'] - previous['cpu_idle']
        # Only count processes present at both sample boundaries. CPU used by
        # processes which start/exit within an interval is still in system CPU.
        process_ticks = sum(max(0, v['ticks'] - previous['processes'][pid]['ticks'])
                            for pid, v in current['processes'].items()
                            if pid in previous['processes'])
        rows.append({'system_cpu_pct': 100 * (total - idle) / total,
                     'player_cpu_one_core_pct': 100 * process_ticks / ticks / elapsed,
                     'player_pss_mib': sum(v['pss_kib'] for v in current['processes'].values()) / 1024,
                     'vlc_count': sum(v['vlc'] for v in current['processes'].values()),
                     **{k: current[k] for k in ('available_mib', 'cma_free_mib', 'temperature_c')}})
        previous = current
    summary = {key: {'mean': round(statistics.mean(row[key] for row in rows), 2),
                     'max': round(max(row[key] for row in rows), 2),
                     'min': round(min(row[key] for row in rows), 2)} for key in rows[0]}
    return {'seconds': seconds, 'logical_cpus': os.cpu_count(), 'summary': summary,
            'throttled': subprocess.check_output(['vcgencmd', 'get_throttled'], text=True).strip(),
            'samples': rows}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=30)
    parser.add_argument('--label', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error('--seconds must be positive')
    report = {'label': args.label, **measure(args.seconds)}
    Path(args.output).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'samples'}, indent=2))
