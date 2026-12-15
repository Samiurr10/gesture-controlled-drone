"""pyrite stand-in for firmware/tools/harness.py: the same names the tests import."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("harness_orig", ROOT / "firmware/tools/harness.py")
_orig = importlib.util.module_from_spec(_spec)
sys.modules["harness_orig"] = _orig
_spec.loader.exec_module(_orig)

FLEX, ENABLE_GPIO, ADC_MV_TOLERANCE = _orig.FLEX, _orig.ENABLE_GPIO, _orig.ADC_MV_TOLERANCE
ExternalInputs = accept_repl_files = build_platform = load_overlay = None   # Simantic-only; unused on pyrite


class PalmPilotSim(_orig.PalmPilotSim):
    """One hand (or anything on one ESP32-S3) driven by the pyrite driver."""

    def __init__(self, *args, **kwargs):
        import pp_driver
        self.d = pp_driver.driver()
        self.name = self.d.cfg["machines"][0]
        self.out = Path(self.d.cfg["out"])
        self.stream = self.d.consoles[self.name].stream

    entered = 0

    def __enter__(self):
        # A test that boots again (s1d's wrong-sensor phase) gets a software reboot of the one
        # machine instead of a fresh process: the same init path, not a cold boot.
        if PalmPilotSim.entered:
            self.stream.clear()
            self.d.consoles[self.name]._line_start = 0
            self.send_line("reboot")
            self.run_for(0.05)
        PalmPilotSim.entered += 1
        return self

    def __exit__(self, *exc):
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "uart.txt").write_bytes(bytes(self.stream))
        return False

    def set_channel_uv(self, channel, microvolts):
        self.d.volts[self.name][channel] = microvolts / 1e6

    def set_enable(self, pressed):
        self.d.level[self.name] = 0 if pressed else 1

    def run_for(self, seconds):
        return self.d.run_for(seconds)

    def send_line(self, text):
        self.d.tx[self.name] += text.encode() + b"\n"
