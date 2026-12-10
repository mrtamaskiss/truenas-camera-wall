#!/usr/bin/env python3
"""VC4 BCL/RCL job activity estimate; excludes the H.264 codec and scanout."""
import collections
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import time

EVENTS = ('vc4_submit_cl', 'vc4_bcl_end_irq', 'vc4_rcl_end_irq')
PATTERN = re.compile(r'\s(\d+\.\d+):\s+(vc4_\w+):\s+dev=(\d+),\s+(?:(BCL|RCL),\s+)?seqno=(\d+)')


def parse_event(line):
    match = PATTERN.search(line)
    if not match:
        return None
    stamp, event, device, engine, seq = match.groups()
    if event not in EVENTS:
        return None
    engine = engine or ('BCL' if event == 'vc4_bcl_end_irq' else 'RCL')
    return float(stamp), event == 'vc4_submit_cl', (device, engine, seq)


def union_duration(intervals, start, end):
    clipped = sorted((max(a, start), min(b, end)) for a, b in intervals if b > start and a < end)
    total = 0.0
    last = start
    for a, b in clipped:
        if b > last:
            total += b - max(a, last)
            last = b
    return total


class Activity:
    def __init__(self):
        self.active = {}
        self.done = collections.deque()
        self.starts = collections.deque()
        self.invalid_until = 0.0

    def lost(self, now):
        self.active.clear()
        self.done.clear()
        self.invalid_until = now + 6

    def add(self, event):
        stamp, started, key = event
        if started:
            self.active[key] = stamp
            self.starts.append(stamp)
        else:
            began = self.active.pop(key, None)
            if began is not None and stamp >= began:
                self.done.append((began, stamp))

    def sample(self, start, end):
        while self.done and self.done[0][1] < start - 10:
            self.done.popleft()
        while self.starts and self.starts[0] < start:
            self.starts.popleft()
        stale = any(end - stamp > 10 for stamp in self.active.values())
        valid = end >= self.invalid_until and not stale
        intervals = list(self.done) + [(stamp, end) for stamp in self.active.values()]
        return {'busy_pct': round(100 * union_duration(intervals, start, end) / (end - start), 3) if valid else None,
                'jobs_started': len(self.starts), 'valid': valid,
                'reason': 'unfinished_job' if stale else ('trace_loss' if not valid else None)}


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value) + '\n')
    temp.chmod(0o644)
    temp.replace(path)


def run():
    directory = Path('/run/camwall-analytics')
    directory.mkdir(exist_ok=True)
    lock = (directory / 'collector.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    instance = Path('/sys/kernel/tracing/instances/camwall-analytics')
    instance.mkdir(exist_ok=True)
    output = directory / 'gpu.json'
    stop = False

    def stopping(*_):
        nonlocal stop
        stop = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stopping)
    fd = None
    try:
        (instance / 'tracing_on').write_text('0')
        (instance / 'events/enable').write_text('0')
        (instance / 'trace_clock').write_text('mono')
        (instance / 'buffer_size_kb').write_text('256')
        (instance / 'trace').write_text('')
        for event in EVENTS:
            (instance / 'events/vc4' / event / 'enable').write_text('1')
        fd = os.open(instance / 'trace_pipe', os.O_RDONLY | os.O_NONBLOCK)
        (instance / 'tracing_on').write_text('1')
        activity = Activity()
        previous = time.monotonic()
        activity.invalid_until = previous + 2  # Ignore any job already active at attachment.
        last_overruns = 0
        pending = b''
        while not stop:
            select.select([fd], [], [], max(0, min(.25, previous + 2 - time.monotonic())))
            batch = []
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                pending += chunk
                lines = pending.split(b'\n')
                pending = lines.pop()
                for line in lines:
                    decoded = line.decode(errors='replace')
                    if 'LOST' in decoded:
                        activity.lost(time.monotonic())
                    event = parse_event(decoded)
                    if event:
                        batch.append(event)
            for event in sorted(batch):
                activity.add(event)
            now = time.monotonic()
            if now - previous < 2:
                continue
            overruns = 0
            for stats in instance.glob('per_cpu/cpu*/stats'):
                for line in stats.read_text().splitlines():
                    if line.startswith(('overrun:', 'commit overrun:')):
                        overruns += int(line.split(':', 1)[1])
            if overruns != last_overruns:
                activity.lost(now)
            last_overruns = overruns
            atomic_json(output, {'timestamp': time.time(), 'monotonic': now,
                                 'window_seconds': now - previous, 'trace_overruns': overruns,
                                 'method': 'vc4 BCL/RCL submission-to-completion IRQ union',
                                 'decoder_busy_pct': None, **activity.sample(previous, now)})
            previous = now
    finally:
        if fd is not None:
            os.close(fd)
        (instance / 'tracing_on').write_text('0')
        (instance / 'events/enable').write_text('0')
        instance.rmdir()
        atomic_json(output, {'timestamp': time.time(), 'busy_pct': None, 'valid': False, 'reason': 'collector_stopped'})


if __name__ == '__main__':
    run()
