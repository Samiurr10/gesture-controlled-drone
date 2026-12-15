#!/usr/bin/env python3
"""Runs the drone on pyrite: stock ArduCopter 4.7.1 on a Matek F405-Wing, flown by quad_plant.

    PYRITE_SIM=<pyrite>/target/release/sim PYRITE_FIXTURES=<sim-fixtures checkout> \
    PYRITE_PYSITE=<dir with pymavlink> python3 simulation/pyrite/run.py drone

Stages: `drone` is S3-A/S3-B's flight-controller half with the hub's command records played by
peers/flight_peer.py (the hub's own ESP32-S3 images need ESP-IDF, not installed yet).
The board is the sim-fixtures matek-f405-wing board with its IMU and barometer swapped for the
plant's (simulation/drone/imu_plant.py, baro_plant.py), a motor tap and the ground station.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DRONE = ROOT / "simulation/drone"
ELF = ROOT / "tmp/drone/matekf405-wing-arducopter.elf"      # simulation/drone/fetch_arducopter.sh


def board(fixtures: Path) -> Path:
    base = fixtures / "tests/stm/matek-f405-wing"
    text = (base / "f405-wing-v2.board").read_text()
    text = text.replace("{TEST_DIR}/peers/icm42688.py", str(DRONE / "imu_plant.py"))
    text = text.replace("{TEST_DIR}/peers/dps310.py", str(DRONE / "baro_plant.py"))
    text = text.replace("{TEST_DIR}/peers/sd_spi.py", str(DRONE / "sd_card.py"))
    text = text.replace("{TEST_DIR}", str(base))
    text = re.sub(r"^rx: UART\.ScriptedUartPeer.*\n.*\n", "", text, flags=re.M)      # no S.Bus receiver: RC is MAVLink
    text += f'''
// Ground station on TELEM1 (SERIAL1, 57600), wired by the scenario's uart medium.
gcs: UART.ScriptedUartPeer @ sysbus 0x60200000
    file: "{HERE / "peers/flight_peer.py"}"
    baudRate: 57600

// Reads the motor timers for quad_plant (not bus-addressed; parked on a 4-byte window).
tap: Scripted.ScriptedPeripheral @ sysbus 0xA0000400
    size: 0x4
    file: "{HERE / "peers/motor_tap.py"}"
'''
    out = HERE.parents[1] / "tmp/pyrite"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "f405-drone.board"
    path.write_text(text)
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["drone"])
    ap.add_argument("--timeout", type=float, default=75, help="virtual seconds")
    args = ap.parse_args()
    sim = os.environ.get("PYRITE_SIM") or sys.exit("set PYRITE_SIM to pyrite's target/release/sim")
    fixtures = Path(os.environ.get("PYRITE_FIXTURES") or sys.exit("set PYRITE_FIXTURES to a sim-fixtures checkout"))
    if not ELF.exists():
        sys.exit(f"{ELF} missing: run sh simulation/drone/fetch_arducopter.sh")
    scenario = ROOT / "tmp/pyrite/drone.yaml"
    scenario.write_text(f"""machines:
  fc:
    mcu: STM32F405RG
    elf: {ELF}
    overlay: {board(fixtures)}
media:
  - type: uart
    connect: [fc.usart1, fc.gcs]
timeout: {args.timeout}
expect:
  - "RESULT: PASS"
expect_absent:
  - "HardFault"
""")
    env = dict(os.environ, PALMPILOT_DRONE="f405", PALMPILOT_DRONE_BOARD=str(fixtures / "tests/stm/matek-f405-wing"),
               PYTHONPATH=os.pathsep.join(filter(None, [str(DRONE), os.environ.get("PYRITE_PYSITE")])))
    start = time.monotonic()
    code = subprocess.run([sim, "run", "--scenario", str(scenario), "--ascii"], env=env).returncode
    print(f"wall {time.monotonic() - start:.0f} s, exit {code}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
