"""State the full-system scenario's peers share (the snapshot-capable counterpart of shim/pp_driver.py).

The conductor (system_peer.py) owns this module: it writes the stimulus and saves/restores all of it.
Console peers write `records` and `panic`; ADC and GPIO peers consume `volts` and `level`.
"""
import pickle

# Stimulus is queued with the time it takes effect (the conductor's tick plus 1 ms), and each consumer applies an entry on its own
# first 1 ms tick at or after that time. Which of two machines' peers runs first within one time slice differs between the
# interpreter and the JIT (and after a restore), so the order of a same-slice hand-over must never matter.
volts = {}       # machine -> [(effective us, channel, volts)], applied by the machine's ADC peer
level = {}       # machine -> [(effective us, GPIO7 level)]
tx = {}          # machine -> [(effective us, bytes)] for its console
records = {}     # machine -> {"count": {type: n}, "last": {type: record}}
panic = {}       # machine -> True once the console printed "Guru Meditation"
bridge = {}      # machine -> [(us the line's last byte arrived, line)] from the hub console, applied by the conductor's next tick
margin = {}      # machine -> bridge statistics: n, min and max us a line waited for the tick, a histogram per ms


def reset(machines):
    for table, empty in ((volts, list), (level, list), (tx, list), (panic, lambda: False),
                         (records, lambda: {"count": {}, "last": {}}), (bridge, list),
                         (margin, lambda: {"n": 0, "min": None, "max": 0, "ms": [0] * 20})):
        table.clear()
        table.update({m: empty() for m in machines})


def due(queue, now_us):
    """Pops and returns the entries of `queue` (a list in effective-time order) that take effect by `now_us`."""
    n = 0
    while n < len(queue) and queue[n][0] <= now_us:
        n += 1
    taken, queue[:n] = queue[:n], []
    return taken


def count(machine, kind):
    return records[machine]["count"].get(kind, 0)


def last(machine, kind):
    return records[machine]["last"].get(kind)


def snapshot_state():
    return pickle.dumps({k: dict(v) for k, v in (("volts", volts), ("level", level), ("tx", tx),
                                                   ("records", records), ("panic", panic),
                                                   ("bridge", bridge), ("margin", margin))})


def restore_state(data):
    for name, table in (("volts", volts), ("level", level), ("tx", tx), ("records", records), ("panic", panic),
                          ("bridge", bridge), ("margin", margin)):
        table.clear()
        table.update(pickle.loads(data)[name])


def note_margin(machine, wait_us):
    m = margin[machine]
    m["n"] += 1
    m["min"] = wait_us if m["min"] is None else min(m["min"], wait_us)
    m["max"] = max(m["max"], wait_us)
    m["ms"][min(wait_us // 1000, 19)] += 1
