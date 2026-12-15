"""The peers the pyrite runner puts on every ESP32-S3 machine: console, ADC pads, GPIO7."""
import pp_driver


class ConsolePeer:
    """UART0: captures the console and sends the script's bytes. The first machine's console is the master."""
    NAME = ""

    def __init__(self, ctx):
        self.ctx = ctx
        self.d = pp_driver.driver()
        self.master = self.NAME == self.d.cfg["master"]
        self.ticks = 0
        ctx.schedule_periodic(pp_driver.TICK_US)

    def on_byte(self, b):
        self.d.consoles[self.NAME].feed(b)

    def on_timer(self):
        self.ticks += 1
        d = self.d
        if self.master:
            d.pump(self.ticks * pp_driver.TICK_US)
            if d.finished and not getattr(self, "said", False):
                self.said = True
                self.ctx.send(f"\r\nRESULT: {d.verdict}\r\n".encode())
        if d.tx[self.NAME]:
            data, d.tx[self.NAME] = bytes(d.tx[self.NAME]), bytearray()
            self.ctx.send(data)


class AdcPeer:
    NAME = ""

    def __init__(self, ctx):
        self.ctx = ctx
        self.d = pp_driver.driver()
        ctx.schedule_periodic(pp_driver.TICK_US)

    def on_timer(self):
        pending = self.d.volts[self.NAME]
        while pending:
            channel, volts = pending.popitem()
            self.ctx.set_property("sens", f"ch{channel}", volts)

    def on_access(self, req):
        req.value = 0


class GpioPeer:
    """GPIO7 (ENABLE on the left hand, CALIBRATE on the hub), active low: idles released (high)."""
    NAME = ""

    def __init__(self, ctx):
        self.ctx = ctx
        self.d = pp_driver.driver()
        self.pin = ctx.gpio(0)
        self.pin.set(1)
        ctx.schedule_periodic(pp_driver.TICK_US)

    def on_timer(self):
        level = self.d.level[self.NAME]
        if level is not None:
            self.d.level[self.NAME] = None
            self.pin.set(level)
