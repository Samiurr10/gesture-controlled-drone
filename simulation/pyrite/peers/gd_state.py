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


def reset(machines):
    for table, empty in ((volts, list), (level, list), (tx, list), (panic, lambda: False),
                         (records, lambda: {"count": {}, "last": {}})):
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
                                                   ("records", records), ("panic", panic))})


def restore_state(data):
    for name, table in (("volts", volts), ("level", level), ("tx", tx), ("records", records), ("panic", panic)):
        table.clear()
        table.update(pickle.loads(data)[name])
