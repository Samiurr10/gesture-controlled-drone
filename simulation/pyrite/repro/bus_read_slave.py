# Repro: an SPI/I2C slave's ctx has no bus_read (AttributeError); on a Scripted.ScriptedPeripheral it
# works only inside that peripheral's own on_timer (RuntimeError elsewhere). Reads TIM4 CCR2, as quad_plant does.
class Slave:
    def __init__(self, ctx):
        self.ctx = ctx
        ctx.schedule_periodic(1000, self.tick)

    def tick(self):
        self.ctx.bus_read(0x40000800 + 0x38, 4)

    def on_transmit(self, b):
        return 0xFF
