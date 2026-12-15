"""pyrite stand-in for firmware/tools/controller.py: ControllerSim over the pyrite driver."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
import harness  # noqa: E402  (this directory's, first on PYTHONPATH)

_spec = importlib.util.spec_from_file_location("controller_orig", ROOT / "firmware/tools/controller.py")
_orig = importlib.util.module_from_spec(_spec)
sys.modules["controller_orig"] = _orig
_spec.loader.exec_module(_orig)

quad_plant, rc_link, imu_state = _orig.quad_plant, _orig.rc_link, _orig.imu_state
ENABLE_GPIO, FLEX = harness.ENABLE_GPIO, harness.FLEX


class ControllerSim(_orig.ControllerSim):
    def __init__(self, out=None, drone=False, plant=False, hands=True, **_):
        import pp_driver
        self.d = pp_driver.driver()
        self.names = tuple(n for n in self.d.cfg["machines"] if n != "drone")
        self.drone, self.plant = drone, plant
        self.out = Path(self.d.cfg["out"])
        self.console = self.d.consoles

    def __enter__(self):
        for hand in ("left", "right"):
            imu_state.for_hand(hand).reset()
        rc_link.reset()
        if self.drone:
            quad_plant.PLANT.reset()
            quad_plant.BARO_SET = None
            self.console["hub"].on_line = rc_link.apply_line     # the computer bridge
        return self

    def __exit__(self, *exc):
        self.out.mkdir(parents=True, exist_ok=True)
        for name, console in self.console.items():
            (self.out / f"uart-{name}.txt").write_bytes(bytes(console.stream))
        return False

    def set_flex_uv(self, hand, finger, microvolts):
        self.d.volts[hand][FLEX[finger]["channel"]] = microvolts / 1e6

    def set_enable(self, pressed):
        self.d.level["left"] = 0 if pressed else 1

    def set_calibrate(self, pressed):
        self.d.level["hub"] = 0 if pressed else 1

    def send_line(self, machine, text):
        self.d.tx[machine] += text.encode() + b"\n"

    def run_for(self, seconds):
        return self.d.run_for(seconds)

    def time(self):
        return self.d.now_us / 1e6
