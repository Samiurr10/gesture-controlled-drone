# Samples the motor timers every millisecond for quad_plant. A pyrite peer reads the bus only from
# its own on_timer (ctx.bus_read raises elsewhere), so the IMU peer, which advances the plant,
# reads this cache instead of the timers.
import pickle

import quad_plant

PERIOD_US = 1000


class Peripheral:
    def __init__(self, ctx):
        self.ctx = ctx
        self.cache = {}
        quad_plant.BUS_READ = lambda address, size: self.cache.get(address, 0)
        ctx.schedule_periodic(PERIOD_US)

    def on_timer(self):
        for base, channel in quad_plant.MOTOR_CHANNELS:
            for address in (base + quad_plant.PSC, base + quad_plant.CCR1 + 4 * (channel - 1)):
                self.cache[address] = self.ctx.bus_read(address, 4)

    def on_access(self, req):
        req.value = 0

    def snapshot(self):
        return pickle.dumps(self.cache)

    def restore(self, data):
        self.cache.update(pickle.loads(data))      # in place: BUS_READ reads self.cache
