# The computer's side of S3-A/S3-B without the hub: a MAVLink ground station on ArduCopter's TELEM1
# (USART1) that sets the vehicle up, then feeds rc_link the hub command records a hub would print,
# flies the plant, and prints each check as a line on the link (the sim's expect: matches them).
# Same MAVLink and rc_link code as the Simantic path (simulation/drone/gcs_peer.py).
import sys

import quad_plant
import rc_link
from pymavlink.dialects.v20 import ardupilotmega as mavlink

TICK_US = 20_000
TICKS_PER_S = 50
ALT_HOLD, STANDBY, ACTIVE, CRITICAL, QUADROTOR = 2, 3, 4, 5, 2
RC_TOLERANCE_US = 5
PLANT = quad_plant.PLANT
FLIGHT = [  # (label, seconds, hub command)
    ("climb", 6, dict(roll=0, pitch=0, yaw=0, throttle=750)),
    ("hover", 4, dict(roll=0, pitch=0, yaw=0, throttle=500)),
    ("roll right", 3, dict(roll=300, pitch=0, yaw=0, throttle=500)),
    ("level", 2, dict(roll=0, pitch=0, yaw=0, throttle=500)),
]


class Peer:
    def __init__(self, ctx):
        self.ctx = ctx
        self.mav = mavlink.MAVLink(None, srcSystem=255, srcComponent=190)
        self.mav.robust_parsing = True
        self.ticks = 0
        self.checks = []
        self.last_beat = 0.0
        self.stream = None            # the hub's command record, repeated every 20 ms as a hub prints it
        rc_link.reset()
        quad_plant.PLANT.reset()
        self.script = self.run()
        self.until = None
        ctx.schedule_periodic(TICK_US)

    # ---- bridge: what gcs_peer does on the Simantic path ---------------------
    def send(self, message):
        self.ctx.send(bytes(message.pack(self.mav)))

    def now(self):
        return self.ticks * TICK_US / 1e6

    def say(self, text):
        self.ctx.send(f"\r\n{text}\r\n".encode())

    def on_timer(self):
        self.ticks += 1
        if self.ticks % TICKS_PER_S == 1:
            self.send(self.mav.heartbeat_encode(mavlink.MAV_TYPE_GCS, mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0))
            if rc_link.rc_reported is None:
                self.send(self.mav.command_long_encode(1, 1, mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
                                                       mavlink.MAVLINK_MSG_ID_RC_CHANNELS, 100_000, 0, 0, 0, 0, 0))
        while rc_link.outbox:
            self.send(rc_link.outbox.pop(0)(self.mav))
        if self.stream is not None:
            rc_link.apply_command(self.stream)
        rc_link.ticks_since_command += 1
        if not rc_link.failsafe and not rc_link.expired():
            self.send(self.mav.rc_channels_override_encode(1, 1, *rc_link.channels, *([0] * 10)))
            rc_link.overrides_sent += 1
        self.advance()

    def on_byte(self, b):
        message = self.mav.parse_char(bytes([b]))
        if message is None:
            return
        kind, now = message.get_type(), self.now()
        if message.get_srcSystem() == 1:
            rc_link.latest[kind] = message
        if kind == "STATUSTEXT":
            rc_link.statustext.append((now, message.severity, message.text))
            self.say(f"ArduCopter t={now:.1f}: {message.text}")
        elif kind == "COMMAND_ACK":
            rc_link.acks.append((now, message.command, message.result))
        elif kind == "RC_CHANNELS":
            rc_link.rc_reported = [getattr(message, f"chan{i}_raw") for i in range(1, 9)]
        elif kind == "HEARTBEAT" and message.get_srcSystem() == 1:
            if rc_link.heartbeat is not None and now - self.last_beat > 1.5:
                self.say(f"STALL heartbeat gap {now - self.last_beat:.1f} s ending t={now:.1f}")
            self.last_beat = now
            rc_link.heartbeat = {"type": message.type, "base_mode": message.base_mode,
                                 "custom_mode": message.custom_mode, "system_status": message.system_status}
            rc_link.heartbeats += 1

    # ---- the test script, as a generator: each yield waits for a condition ------
    def advance(self):
        while True:
            if self.until:
                predicate, deadline = self.until
                if not predicate() and self.now() < deadline:
                    return
                self.until = None
            try:
                self.until = next(self.script)
            except StopIteration:
                return
            if self.until is None:
                continue

    def wait(self, predicate, limit):
        return (predicate, self.now() + limit)

    def check(self, name, ok, detail=""):
        self.checks.append(ok)
        self.say(f"CHECK {'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())

    def standby(self, limit):
        rc_link.heartbeat = None
        start = self.now()
        yield self.wait(lambda: rc_link.heartbeat and rc_link.heartbeat["system_status"] in (STANDBY, ACTIVE), limit)
        return self.now() - start

    def hold(self, seconds):
        end = self.now() + seconds
        yield (lambda: False, end)

    def command(self, cmd, *params):
        params = list(params) + [0] * (7 - len(params))
        rc_link.outbox.append(lambda m: m.command_long_encode(1, 1, cmd, 0, *params))

    def rc_matches(self):
        r = rc_link.rc_reported
        return r is not None and all(abs(r[i] - rc_link.channels[i]) <= RC_TOLERANCE_US for i in range(4))

    def show(self, label):
        r, p, y = PLANT.euler_deg()
        self.say(f"t={self.now():5.1f}s {label:<12} alt={-PLANT.pos[2]:5.2f} m roll={r:+5.1f} pitch={p:+5.1f} "
                 f"yaw={y:+6.1f} motors={[round(x) for x in PLANT.pulses]}")

    def run(self):
        took = yield from self.standby(20.0)
        beat = rc_link.heartbeat or {}
        self.check("ArduCopter heartbeats as a quadrotor", beat.get("type") == QUADROTOR, str(beat))
        self.check("ArduCopter reaches standby within 20 s", beat.get("system_status") in (STANDBY, ACTIVE),
                   f"at {self.now():.1f} s")
        self.check("bridge sends no override while invalid", rc_link.overrides_sent == 0, f"{rc_link.overrides_sent} sent")
        # First-time setup a bench does over MAVLink (ControllerSim.setup_drone), then a reboot.
        params = [("FRAME_CLASS", 1), ("FRAME_TYPE", 1), ("ARMING_SKIPCHK", 0xFFFFE), ("FLTMODE_CH", 0)]
        params += [(f"RC{ch}_{end}", us) for ch in (1, 2, 3, 4) for end, us in (("MIN", 1000), ("MAX", 2000))]
        for name, value in params:
            rc_link.outbox.append(lambda m, n=name, v=value: m.param_set_encode(
                1, 1, n.encode(), v, mavlink.MAV_PARAM_TYPE_REAL32))
        yield from self.hold(1.0)
        self.command(mavlink.MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, 1)
        yield from self.hold(1.0)
        yield from self.standby(40.0)
        rc_link.rc_reported = None                   # the reboot dropped the stream request; the peer asks again
        yield from self.hold(6.0)                    # EKF alignment
        # No ENABLE here: the first valid command is the hub's, so 'valid' is simply the first record.
        self.stream = dict(valid=1, roll=300, pitch=200, yaw=-100, throttle=500)
        yield self.wait(self.rc_matches, 1.0)
        self.check(f"ArduCopter's RC channels match the command (+-{RC_TOLERANCE_US} us)", self.rc_matches(),
                   f"sent {rc_link.channels[:4]} reported {rc_link.rc_reported and rc_link.rc_reported[:4]}")
        self.check("throttle from the left fingers (ch3)", 1350 < rc_link.channels[2] < 1650, str(rc_link.channels[2]))
        self.check("pitch forward is a low ch2", bool(rc_link.rc_reported) and 900 < rc_link.rc_reported[1] < 1500, str(rc_link.rc_reported[:4]))
        self.stream = dict(valid=1, roll=0, pitch=0, yaw=0, throttle=0)
        self.command(mavlink.MAV_CMD_DO_SET_MODE, mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, ALT_HOLD)
        yield from self.hold(1.0)
        self.command(mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1)
        yield from self.hold(3.0)
        armed = bool(rc_link.heartbeat and rc_link.heartbeat["base_mode"] & mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
        self.check("armed in AltHold", armed and rc_link.heartbeat["custom_mode"] == ALT_HOLD,
                   f"{rc_link.heartbeat} acks={rc_link.acks[-2:]}")
        for label, seconds, command in FLIGHT:
            self.stream = dict(valid=1, **command)
            for _ in range(seconds):
                yield from self.hold(1.0)
                self.show(label)
            if label == "climb":
                self.check("climbs under throttle", -PLANT.pos[2] > 1.0, f"alt {-PLANT.pos[2]:.2f} m")
            if label == "roll right":
                self.check("rolls right", PLANT.euler_deg()[0] > 1.0, f"roll {PLANT.euler_deg()[0]:+.1f} deg")
        # A command stream that stops: the receiver-local expiry stops the overrides within 0.2 s.
        self.stream = None
        before = rc_link.overrides_sent
        yield from self.hold(0.5)
        self.check("overrides stop within 0.2 s of the last command", rc_link.overrides_sent - before <= 5,
                   f"{rc_link.overrides_sent - before} sent in 0.5 s")
        yield self.wait(lambda: rc_link.heartbeat["system_status"] == CRITICAL, 4.0)
        self.check("ArduCopter enters failsafe within 4 s", rc_link.heartbeat["system_status"] == CRITICAL)
        self.say(f"RESULT: {'PASS' if all(self.checks) else 'FAIL'} {sum(self.checks)}/{len(self.checks)}")
