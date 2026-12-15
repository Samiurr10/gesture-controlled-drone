"""Peers on every ESP32-S3 of the full-system scenario: console (and the hub's bridge), ADC pads, GPIO7.

Unlike shim/pp_peers.py nothing here waits on a script thread: the stimulus is in gd_state, written by the
conductor, and each peer keeps only its own parse state (so snapshot() is a pickle of vars minus the handles).
"""
import json
import pickle

import gd_state
import rc_link

TICK_US = 1000
MAX_LINE = 4096


def _own_state(peer):
    return pickle.dumps({k: v for k, v in vars(peer).items() if k not in ("ctx", "pin")})


class ConsolePeer:
    """UART0: collects the console as lines. The hub's (BRIDGE) feeds every line to rc_link, the computer bridge."""
    NAME = ""
    BRIDGE = False

    def __init__(self, ctx):
        self.ctx = ctx
        self.line = bytearray()
        self.ticks = 0
        ctx.schedule_periodic(TICK_US)

    def on_byte(self, b):
        if b != 0x0A:
            if len(self.line) < MAX_LINE:
                self.line.append(b)
            return
        text = self.line.decode("utf-8", errors="replace").strip()
        self.line.clear()
        if "Guru Meditation" in text:
            gd_state.panic[self.NAME] = True
        if text.startswith("{"):
            try:
                record = json.loads(text)
            except json.JSONDecodeError:
                record = {"type": "malformed"}
            seen = gd_state.records[self.NAME]
            kind = record.get("type")
            seen["count"][kind] = seen["count"].get(kind, 0) + 1
            seen["last"][kind] = record
        if self.BRIDGE:
            gd_state.bridge[self.NAME].append((self.ctx.now_us, text))   # the conductor's tick applies it, whatever order the peers ran in

    def on_timer(self):
        self.ticks += 1
        data = b"".join(item[1] for item in gd_state.due(gd_state.tx[self.NAME], self.ticks * TICK_US))
        if data:
            self.ctx.send(data)

    def snapshot(self):
        return _own_state(self)

    def restore(self, data):
        vars(self).update(pickle.loads(data))


class AdcPeer:
    NAME = ""

    def __init__(self, ctx):
        self.ctx = ctx
        self.ticks = 0
        ctx.schedule_periodic(TICK_US)

    def on_timer(self):
        self.ticks += 1
        for _, channel, volts in gd_state.due(gd_state.volts[self.NAME], self.ticks * TICK_US):
            self.ctx.set_property("sens", f"ch{channel}", volts)

    def on_access(self, req):
        req.value = 0

    def snapshot(self):
        return _own_state(self)

    def restore(self, data):
        vars(self).update(pickle.loads(data))


class GpioPeer:
    """GPIO7 (ENABLE on the left hand, CALIBRATE on the hub), active low: idles released (high)."""
    NAME = ""

    def __init__(self, ctx):
        self.ctx = ctx
        self.pin = ctx.gpio(0)
        self.pin.set(1)
        self.ticks = 0
        ctx.schedule_periodic(TICK_US)

    def on_timer(self):
        self.ticks += 1
        for _, level in gd_state.due(gd_state.level[self.NAME], self.ticks * TICK_US):
            self.pin.set(level)

    def snapshot(self):
        return _own_state(self)

    def restore(self, data):
        vars(self).update(pickle.loads(data))
