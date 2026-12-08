"""Capture evidence outside the workload volume while the simulator is alive."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import mkdtemp
import time


PROGRESS = re.compile(rb'^\*\* Event #(\d+)\s+t=(\S+)', re.MULTILINE)
POLL_SECONDS = 5
MAX_STALL_SAMPLES = 3
PROBE_TIMEOUT = 8
STORAGE_PREDICATE = ('(process == "kernel" OR process == "diskarbitrationd") AND '
                     '(eventMessage CONTAINS[c] "I/O" OR eventMessage CONTAINS[c] "apfs" OR '
                     'eventMessage CONTAINS[c] "USB" OR eventMessage CONTAINS[c] "hardDrive" OR '
                     'eventMessage CONTAINS[c] "G-DRIVE")')


def start_diagnostics(parent, stall_after, cwd, spec, fingerprint, staged_paths):
    parent.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix=f'{spec["config"]}-', dir=parent))
    case = dict(spec=spec, fingerprint=fingerprint, cwd=str(cwd),
                staged_outputs=list(map(str, staged_paths)), stall_after_s=stall_after)
    (directory / 'case.json').write_text(json.dumps(case, indent=2) + '\n', encoding='utf-8')
    print(f'{spec["config"]} stall diagnostics: {directory}', flush=True)
    monitor = StallMonitor(directory, stall_after)
    return monitor.log, monitor.wait


class StallMonitor:
    def __init__(self, directory, stall_after):
        self.directory = directory
        self.log = directory / 'simulator.log'
        self.journal = directory / 'progress.jsonl'
        self.stall_after = stall_after

    def record(self, kind, **fields):
        entry = dict(utc=datetime.now(timezone.utc).isoformat(), kind=kind, **fields)
        with self.journal.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(entry) + '\n')

    def progress(self):
        with self.log.open('rb') as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - 65536))
            matches = PROGRESS.findall(stream.read(65536))
        if matches:
            event, sim_time = matches[-1]
            return int(event), sim_time.decode('ascii', errors='replace'), size
        return None, None, size

    def process_state(self, pid):
        try:
            result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'state=', '-o', 'time=',
                                     '-o', '%cpu=', '-o', 'rss='],
                                    cwd=self.directory, capture_output=True, text=True, errors='replace', timeout=2)
        except (OSError, subprocess.TimeoutExpired) as error:
            return {'ps_error': str(error)}
        columns = result.stdout.split()
        if len(columns) != 4:
            return {'ps_error': result.stderr.strip() or 'process unavailable'}
        return dict(zip(('state', 'cpu_time', 'cpu_percent', 'rss_kib'), columns))

    def probe(self, command, target):
        # Write locally and bound the wait even if a helper gets stuck reading symbols.
        try:
            with target.open('w', encoding='utf-8') as stream:
                helper = subprocess.Popen(command, cwd=self.directory, stdout=stream,
                                          stderr=subprocess.STDOUT)
                try:
                    code = helper.wait(timeout=PROBE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    helper.kill()
                    helper.poll()
                    self.record('probe_timeout', file=target.name)
                    return
            self.record('probe_exit', file=target.name, returncode=code)
        except OSError as error:
            self.record('probe_error', file=target.name, error=str(error))

    def capture(self, pid, label, storage=False):
        if sys.platform != 'darwin':
            self.record('capture_unavailable', reason='macOS stack and storage tools are unavailable')
            return
        stack = self.directory / f'{label}-stack.txt'
        self.probe(['/usr/bin/sample', str(pid), '3', '10', '-mayDie', '-file', str(stack)],
                   self.directory / f'{label}-sample.log')
        if storage:
            self.probe(['/usr/bin/log', 'show', '--last', '3m', '--style', 'compact', '--predicate',
                        STORAGE_PREDICATE], self.directory / f'{label}-storage.log')

    def wait(self, process, timeout):
        started = last_progress = time.monotonic()
        deadline = started + timeout
        last_sim_time = None
        next_sample = started + self.stall_after
        samples = 0
        self.record('start', pid=process.pid, timeout_s=timeout)
        while True:
            try:
                code = process.wait(timeout=max(0, min(POLL_SECONDS, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                event, sim_time, log_bytes = self.progress()
                if sim_time is not None and sim_time != last_sim_time:
                    last_sim_time, last_progress = sim_time, now
                    next_sample = now + self.stall_after
                fields = dict(wall_s=round(now - started, 3), idle_s=round(now - last_progress, 3),
                              event=event, sim_time=sim_time, log_bytes=log_bytes,
                              **self.process_state(process.pid))
                if now >= deadline:
                    self.record('timeout', **fields)
                    self.capture(process.pid, 'timeout', storage=True)
                    raise
                self.record('poll', **fields)
                if now >= next_sample and samples < MAX_STALL_SAMPLES:
                    samples += 1
                    next_sample = now + self.stall_after
                    self.record('stall', sample=samples, **fields)
                    self.capture(process.pid, f'stall-{samples}', storage=samples == 1)
            else:
                event, sim_time, log_bytes = self.progress()
                self.record('exit', wall_s=round(time.monotonic() - started, 3), returncode=code,
                            event=event, sim_time=sim_time, log_bytes=log_bytes)
                return code
