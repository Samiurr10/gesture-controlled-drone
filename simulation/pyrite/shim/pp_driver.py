"""Runs an unmodified Simantic-era test script (firmware/tests/s*.py) inside a pyrite scenario.

The script runs in a worker thread of the engine process. Its blocking `sim.run_for(s)` hands
control back to the engine, which keeps simulating (one 1 ms tick of the master peer at a time)
until the virtual deadline, then hands control back to the script. Stimulus the script requests
(ADC volts, GPIO levels, console bytes) is queued and applied by each machine's own peers at
their next 1 ms tick, so a request lands up to 1 ms of virtual time after the call.
Only one side runs at a time, so the shared state needs no locks.
"""
import json
import os
import runpy
import sys
import threading
import traceback
from pathlib import Path

TICK_US = 1000


class Console:
    """One machine's UART0 bytes, as controller.Console."""

    def __init__(self, name):
        self.name = name
        self.stream = bytearray()
        self.on_line = None
        self._line_start = 0

    def feed(self, value):
        self.stream.append(value)
        if value == 0x0A and self.on_line:
            line = self.stream[self._line_start:].decode("utf-8", errors="replace").strip()
            self._line_start = len(self.stream)
            self.on_line(line)
        elif value == 0x0A:
            self._line_start = len(self.stream)

    @property
    def text(self):
        return self.stream.decode("utf-8", errors="replace")

    def records(self, since=0):
        text = self.stream[since:].decode("utf-8", errors="replace")
        lines = text.split("\n")
        if not text.endswith("\n"):
            lines.pop()
        out = []
        for line in lines:
            if line.startswith("{"):
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"type": "malformed", "line": line})
        return out


class Driver:
    def __init__(self):
        self.cfg = json.loads(Path(os.environ["PP_CONFIG"]).read_text())
        self.consoles = {n: Console(n) for n in self.cfg["machines"]}
        self.tx = {n: bytearray() for n in self.cfg["machines"]}      # console bytes to send
        self.volts = {n: {} for n in self.cfg["machines"]}            # channel -> volts, pending
        self.level = {n: None for n in self.cfg["machines"]}          # GPIO7 level, pending
        self.now_us = 0
        self.target_us = 0
        self.to_thread = threading.Semaphore(0)
        self.to_engine = threading.Semaphore(0)
        self.started = self.finished = False
        self.verdict = None

    # ---- script side (worker thread) ----
    def run_for(self, seconds):
        self.target_us = max(self.target_us, self.now_us - TICK_US) + round(seconds * 1e6)
        self.to_engine.release()
        self.to_thread.acquire()
        return seconds

    def _worker(self):
        code = 0
        try:
            runpy.run_path(self.cfg["script"], run_name="__main__")
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except BaseException:
            traceback.print_exc()
            code = 99
        self.verdict = "PASS" if code == 0 else f"FAIL exit={code}"
        self.finished = True
        self.to_engine.release()

    # ---- engine side (master peer's tick) ----
    def pump(self, now_us):
        self.now_us = now_us
        if self.finished:
            return
        if not self.started:
            self.started = True
            threading.Thread(target=self._worker, daemon=True).start()
            self.to_engine.acquire()
        elif now_us >= self.target_us:
            self.to_thread.release()
            self.to_engine.acquire()


_DRIVER = None


def driver():
    global _DRIVER
    if _DRIVER is None:
        _DRIVER = Driver()
    return _DRIVER
