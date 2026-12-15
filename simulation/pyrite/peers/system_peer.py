# The conductor of the full-system scenario (run.py system): left + right + hub + F405 + plant, no script thread.
# It is flight_peer's ground station (MAVLink on USART1, rc_link, the plant verdict) plus the hands' stimulus, as
# the explicit state machine PROGRAM: hand flex volts, ENABLE, hand IMU tilt (imu_state), hub/hand console queries.
# Everything it writes is saved by snapshot(): gd_state (stimulus, console records), imu_state's hands, rc_link, the
# MAVLink parser. The hub's console peer (gd_peers.py) is the host bridge into rc_link.
# The flight is fly.py's gesture flight (firmware/probes/drone-flight/fly.py) minus the pitch leg.
import math
import pickle

import flight_peer
import gd_state
import imu_state
import quad_plant
import rc_link
from pymavlink.dialects.v20 import ardupilotmega as mavlink

MACHINES = ("left", "right", "hub")
EXTENDED_UV, CURLED_UV = 2154000, 1055000
FLEX = {"thumb": 0, "index": 1, "middle": 3, "ring": 4, "little": 5}      # channels, as firmware/tools/harness.py
FOUR = ("index", "middle", "ring", "little")
TILT = 16384 // 2
PLANT = quad_plant.PLANT
POLL_TICKS = 12                       # hub "status" query every 0.24 s while waiting for the links

# Limits, from fly.py's gesture flight (log tmp/pyrite-fly.log) and S3-A: climb to 3.23 m after 6 s at 75% curl, 3.89 m peak,
# roll +7.1 deg, yaw 148 deg then past 180 (a full turn), landed at 52.9 s, disarmed; the climb and roll limits are flight_peer's.
MIN_CLIMB_M, MIN_PEAK_M, MIN_ROLL_DEG, MIN_YAW_DEG = 1.0, 3.0, 1.0, 90.0


def _angle(a, b):
    return (a - b + 180.0) % 360.0 - 180.0


class Peer(flight_peer.Peer):
    PROGRAM = None                    # set below

    def __init__(self, ctx):
        super().__init__(ctx)
        gd_state.reset(MACHINES)
        for hand in ("left", "right"):
            imu_state.for_hand(hand).reset()
        self.polling = False
        self.want = None              # (machine, record type, count before): what is_record waits for
        self.t_mark = 0.0
        self.linked_at = None
        self.max_alt = self.max_roll = 0.0
        self.yaw_turned = self.yaw_last = 0.0

    def on_timer(self):
        tick_us = (self.ticks + 1) * flight_peer.TICK_US
        for arrived_us, line in gd_state.due(gd_state.bridge["hub"], tick_us):
            gd_state.note_margin("hub", tick_us - arrived_us)
            rc_link.apply_line(line)
        roll, _, yaw = PLANT.euler_deg()
        self.max_alt, self.max_roll = max(self.max_alt, -PLANT.pos[2]), max(self.max_roll, roll)
        self.yaw_turned += _angle(yaw, self.yaw_last)
        self.yaw_last = yaw
        super().on_timer()                # counts the tick, then runs the script
        if self.polling and self.ticks % POLL_TICKS == 0:
            gd_state.tx["hub"].append((self.effective(), b"status\n"))

    # ---- stimulus
    def effective(self):
        """When a stimulus takes effect: one consumer tick after this one, whatever order the machines ran in."""
        return self.ticks * flight_peer.TICK_US + 1000

    def hand_uv(self, hand, microvolts, fingers=tuple(FLEX)):
        for finger in fingers:
            gd_state.volts[hand].append((self.effective(), FLEX[finger], microvolts / 1e6))

    def enable(self, pressed):
        gd_state.level["left"].append((self.effective(), 0 if pressed else 1))

    def throttle(self, milli):
        """Left four-finger curl for a hub throttle of about `milli` (fly.py's mapping)."""
        curl = 0.031 + milli / 1000 * 0.938
        self.hand_uv("left", round(EXTENDED_UV - curl * (EXTENDED_UV - CURLED_UV)), FOUR)

    def tilt(self, hand, roll=0, pitch=0):
        imu_state.for_hand(hand).set_tilt(roll_component=roll, pitch_component=pitch)

    def console_send(self, machine, line, kind):
        gd_state.tx[machine].append((self.effective(), line.encode() + b"\n"))
        self.want = (machine, kind, gd_state.count(machine, kind))

    def set_polling(self, on):
        self.polling = on

    def mark_time(self):
        self.t_mark = self.now()

    # ---- waits
    def is_record(self):
        machine, kind, before = self.want
        return gd_state.count(machine, kind) > before

    def is_ready(self):
        return gd_state.count("hub", "ready") > 0

    def is_linked(self):
        status = gd_state.last("hub", "status")
        ok = bool(status) and all(h["ready"] and h["accepted"] for h in status["hands"])
        if ok and self.linked_at is None:
            self.linked_at = self.now() - self.t_mark
        return ok

    def is_valid_command(self):
        command = gd_state.last("hub", "command")
        return bool(command) and command["valid"] == 1

    def is_on_ground(self):
        return PLANT.on_ground

    # ---- checks
    def check_linked(self):
        self.check("both hands linked to the hub within 5 s", self.linked_at is not None and self.linked_at <= 5.0,
                   f"at {self.linked_at}")

    def check_profile(self, hand):
        result = gd_state.last(hand, "calibration") or {}
        self.check(f"{hand} profile valid", result.get("valid") == 1, str(result.get("reason")))

    def check_command_valid(self):
        self.check("hub command valid after ENABLE", self.is_valid_command(), str(gd_state.last("hub", "command")))

    def check_rc_hover(self):
        self.check(f"ArduCopter's RC channels match the hub command (+-{flight_peer.RC_TOLERANCE_US} us)", self.is_rc_matches(),
                   f"sent {rc_link.channels[:4]} reported {rc_link.rc_reported and rc_link.rc_reported[:4]}")

    def check_climb(self):
        self.check("climbs under the left fingers", -PLANT.pos[2] > MIN_CLIMB_M, f"alt {-PLANT.pos[2]:.2f} m")

    def check_roll(self):
        self.check("rolls right with the right hand", PLANT.euler_deg()[0] > MIN_ROLL_DEG, f"roll {PLANT.euler_deg()[0]:+.1f} deg")

    def check_landed(self):
        self.check("landed", PLANT.on_ground, f"alt {-PLANT.pos[2]:.2f} m")

    def check_disarmed(self):
        armed = bool(rc_link.heartbeat and rc_link.heartbeat["base_mode"] & mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
        self.check("disarmed", not armed, str(rc_link.heartbeat))

    def check_flight(self):
        self.check(f"peak altitude >= {MIN_PEAK_M} m", self.max_alt >= MIN_PEAK_M, f"{self.max_alt:.2f} m")
        self.check(f"yawed through >= {MIN_YAW_DEG:.0f} deg", abs(self.yaw_turned) >= MIN_YAW_DEG, f"{self.yaw_turned:+.1f} deg")
        margin = gd_state.margin["hub"]
        self.say(f"BRIDGE margin: {margin['n']} lines waited {margin['min']}..{margin['max']} us for the 20 ms tick; per ms {margin['ms']}")
        panics = [m for m in MACHINES if gd_state.panic[m]]
        self.check("no firmware panic on any ESP32-S3", not panics, str(panics))

    # ---- snapshot: the base saves rc_link and the MAVLink parser; this adds the stimulus and the hands' motion state
    def snapshot(self):
        hands = {h: vars(imu_state.for_hand(h)) for h in ("left", "right")}
        return pickle.dumps({"base": super().snapshot(), "gd": gd_state.snapshot_state(), "hands": hands})

    def restore(self, data):
        d = pickle.loads(data)
        super().restore(d["base"])
        gd_state.restore_state(d["gd"])
        for hand, saved in d["hands"].items():
            vars(imu_state.for_hand(hand)).update(saved)


def _program():
    s = []
    do = lambda *a: s.append(("do", *a))
    hold = lambda t: s.append(("hold", t))
    wait = lambda name, t: s.append(("wait", name, t))
    for hand in ("left", "right"):
        do("hand_uv", hand, EXTENDED_UV)
    do("enable", False)
    do("mark_time")
    wait("ready", 5.0)                                         # bytes sent before the hub's console driver is up are lost
    do("set_polling", True)
    wait("linked", 5.0)
    do("set_polling", False)
    do("check_linked")
    for hand in ("left", "right"):                             # the bench calibration over each hand's own console
        do("hand_uv", hand, EXTENDED_UV)
        hold(0.1)
        do("console_send", hand, "cal extended", "capture")
        wait("record", 3.0)
        do("hand_uv", hand, CURLED_UV)
        hold(0.1)
        do("console_send", hand, "cal curled", "capture")
        wait("record", 3.0)
        do("hand_uv", hand, EXTENDED_UV)
        hold(0.1)
        do("console_send", hand, "cal neutral", "neutral")
        wait("record", 3.0)
        do("console_send", hand, "cal finish", "calibration")
        wait("record", 3.0)
        do("check_profile", hand)
    s += [("do", "forget_heartbeat"), ("wait", "standby", 20.0), ("do", "check_standby"), ("do", "setup_params"),
          ("hold", 1.0), ("do", "reboot"), ("hold", 1.0), ("do", "forget_heartbeat"), ("wait", "standby", 40.0),
          ("do", "forget_rc_reported"), ("hold", 6.0)]         # EKF alignment
    do("throttle", 0)
    do("enable", True)
    wait("valid_command", 1.0)
    do("check_command_valid")
    do("set_alt_hold")
    hold(1.0)
    do("arm")
    hold(3.0)
    do("check_armed")
    do("throttle", 750)
    for _ in range(6):
        hold(1.0)
        do("show", "climb")
    do("check_climb")
    do("throttle", 500)
    for _ in range(2):
        hold(1.0)
        do("show", "hover")
    wait("rc_matches", 1.0)
    do("check_rc_hover")
    do("tilt", "right", TILT // 3)
    for _ in range(3):
        hold(1.0)
        do("show", "roll right")
    do("check_roll")
    do("tilt", "right")
    for _ in range(2):
        hold(1.0)
        do("show", "level")
    do("tilt", "left", TILT // 2)
    for _ in range(3):
        hold(1.0)
        do("show", "yaw right")
    do("tilt", "left")
    hold(1.0)
    do("show", "yaw stop")
    do("throttle", 250)
    for _ in range(4):
        hold(1.0)
        do("show", "descend")
    wait("on_ground", 30.0)
    do("show", "landed")
    do("check_landed")
    do("throttle", 0)
    hold(2.0)
    do("command", mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0, 21196)
    hold(1.0)
    do("enable", False)
    hold(1.0)
    do("show", "disarmed")
    do("check_disarmed")
    do("check_flight")
    hold(0.2)                         # the check text drains first: a verdict sent into a busy line can be split by another machine's record
    do("verdict")
    return s


Peer.PROGRAM = _program()
