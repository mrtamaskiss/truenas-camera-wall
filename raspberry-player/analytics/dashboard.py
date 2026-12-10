#!/usr/bin/env python3
"""Read-only LAN dashboard. Metrics stay in RAM; video and credentials are not served."""
import argparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
GPU_FILE = Path('/run/camwall-analytics/gpu.json')


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def video_stats(path):
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(.2)
            connection.connect(str(path))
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
        for label, key in (('video decoded', 'decoded'), ('frames displayed', 'displayed'), ('frames lost', 'lost')):
            match = re.search(r'\|\s*' + label + r'\s*:\s*(\d+)', text)
            if match:
                result[key] = int(match.group(1))
        return result if len(result) == 3 else None
    except OSError:
        return None


class Sampler:
    def __init__(self, runtime):
        self.runtime = runtime
        self.history = deque(maxlen=900)
        self.lock = threading.Lock()
        self.previous_cpu = None
        self.previous_video = {}
        self.camera_names = {}
        self.previous_process_time = time.process_time()
        self.previous_time = time.monotonic()
        self.error = None

    def sample(self):
        now = time.monotonic()
        cpu = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        cpu_pair = (sum(cpu), cpu[3] + cpu[4])
        cpu_pct = None
        if self.previous_cpu:
            total = cpu_pair[0] - self.previous_cpu[0]
            if total > 0:
                cpu_pct = round(100 * (1 - (cpu_pair[1] - self.previous_cpu[1]) / total), 2)
        self.previous_cpu = cpu_pair
        memory = {s.split(':')[0]: int(s.split()[1]) for s in Path('/proc/meminfo').read_text().splitlines()}
        gpu = read_json(GPU_FILE)
        if time.time() - gpu.get('timestamp', 0) > 6:
            gpu.update(busy_pct=None, valid=False, reason='collector_unavailable')
        if not gpu.get('valid'):
            gpu['busy_pct'] = None
        player = read_json(self.runtime / 'camwall-player.json')
        videos = []
        next_video = {}
        paths = [p for p in self.runtime.glob('camwall-*-*.sock')
                 if re.fullmatch(r'camwall-\d+-\d+\.sock', p.name)]
        # Resolve names only when players change, not on every sample.
        if any(str(path) not in self.camera_names for path in paths):
            wanted = {('--rc-unix=' + str(p)).encode(): str(p) for p in paths}
            for entry in Path('/proc').iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    args = (entry / 'cmdline').read_bytes().split(b'\0')
                    match = next((arg for arg in args if arg in wanted), None)
                    if match:
                        url = next(a.decode() for a in args if a.startswith((b'rtsp://', b'rtsps://')))
                        self.camera_names[wanted[match]] = urlsplit(url).path.rsplit('/', 1)[-1]
                except (OSError, StopIteration, UnicodeError):
                    continue
        self.camera_names = {str(p): self.camera_names[str(p)] for p in paths if str(p) in self.camera_names}
        for path in paths:
            name = self.camera_names.get(str(path), path.stem)
            counts = video_stats(path)
            item = {'camera': name, 'displayed_per_second': None, 'lost_delta': None, 'counts': counts}
            if counts is not None:
                before = self.previous_video.get(str(path))
                if before and counts['displayed'] >= before[1]['displayed'] and counts['lost'] >= before[1]['lost']:
                    item['displayed_per_second'] = round((counts['displayed'] - before[1]['displayed']) / (now - before[0]), 1)
                    item['lost_delta'] = counts['lost'] - before[1]['lost']
                next_video[str(path)] = (now, counts)
            videos.append(item)
        self.previous_video = next_video
        # Firmware ioctls can enter uninterruptible kernel sleep. Python's
        # subprocess timeout then blocks while reaping the killed process.
        # Keep the dashboard available during the very fault it diagnoses.
        clocks = {'v3d': None, 'h264': None}
        process_time = time.process_time()
        row = {'timestamp': time.time(), 'cpu_pct': cpu_pct, 'gpu': gpu,
               'available_mib': round(memory['MemAvailable'] / 1024, 1),
               'used_mib': round((memory['MemTotal'] - memory['MemAvailable']) / 1024, 1),
               'cma_free_mib': round(memory.get('CmaFree', 0) / 1024, 1),
               'temperature_c': int(Path('/sys/class/thermal/thermal_zone0/temp').read_text()) / 1000,
               'clocks_mhz': clocks, 'throttled': None,
               'player': {key: player.get(key) for key in ('camera', 'index', 'count', 'preloaded_index', 'preload_ready', 'vlc_processes', 'last_error', 'heartbeat_monotonic', 'frame_age_seconds', 'recoveries', 'last_recovery')},
               'videos': videos, 'web_cpu_one_core_pct': round(100 * (process_time - self.previous_process_time) / (now - self.previous_time), 2)}
        self.previous_time, self.previous_process_time = now, process_time
        with self.lock:
            self.history.append(row)
            self.error = None

    def run(self):
        while True:
            start = time.monotonic()
            try:
                self.sample()
            except Exception as exc:
                with self.lock:
                    self.error = type(exc).__name__ + ': ' + str(exc)
            time.sleep(max(.2, 2 - (time.monotonic() - start)))

    def payload(self):
        with self.lock:
            return {'latest': self.history[-1] if self.history else None,
                    'history': [{'timestamp': x['timestamp'], 'cpu': x['cpu_pct'], 'gpu': x['gpu']['busy_pct']} for x in self.history],
                    'error': self.error}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8090)
    parser.add_argument('--runtime', type=Path, default=Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')))
    args = parser.parse_args()
    sampler = Sampler(args.runtime)
    html = (ROOT / 'index.html').read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/':
                body, content_type = html, 'text/html; charset=utf-8'
            elif path == '/api':
                body, content_type = json.dumps(sampler.payload(), allow_nan=False).encode(), 'application/json'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    server.daemon_threads = True
    threading.Thread(target=sampler.run, daemon=True).start()
    server.serve_forever()


if __name__ == '__main__':
    main()
