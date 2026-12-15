# The Pixhawk 6X's BMP388 peer (sim-fixtures pixhawk6x/arducopter-sitl-replay), reading quad_plant's pressure
# where the fixture serves a recorded flight. Temperature stays 25 degC.
import importlib.util
import os

import quad_plant

path = os.path.join(os.environ["PALMPILOT_DRONE_BOARD"], "..", "arducopter-sitl-replay", "peers", "bmp388.py")
spec = importlib.util.spec_from_file_location("board_bmp388", path)
_base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(_base)


class _World:
    @staticmethod
    def at(kind, now_us):
        return {"Temp": 25.0, "Press": quad_plant.PLANT.pressure_pa()}


_base.world = _World


class Slave(_base.Slave):
    pass
