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


def board(fixtures: Path, gcs: Path = None, plant: bool = True) -> Path:
    base = fixtures / "tests/stm/matek-f405-wing"
    text = (base / "f405-wing-v2.board").read_text()
    if plant:
        text = text.replace("{TEST_DIR}/peers/icm42688.py", str(DRONE / "imu_plant.py"))
        text = text.replace("{TEST_DIR}/peers/dps310.py", str(DRONE / "baro_plant.py"))
    text = text.replace("{TEST_DIR}/peers/sd_spi.py", str(DRONE / "sd_card.py"))
    text = text.replace("{TEST_DIR}", str(base))
    text = re.sub(r"^rx: UART\.ScriptedUartPeer.*\n.*\n", "", text, flags=re.M)      # no S.Bus receiver: RC is MAVLink
    if os.environ.get("PYRITE_SD") == "absent":                  # empty socket (the SD-failsafe experiment)
        text = text.replace(str(DRONE / "sd_card.py"), str(base / "peers/sd_absent.py"))
    text += f'''
// MatekF405-Wing hwdef: OSCILLATOR_HZ 8000000.
rcc:
    hseFrequency: 8000000

// Ground station on TELEM1 (SERIAL1, 57600), wired by the scenario's uart medium.
gcs: UART.ScriptedUartPeer @ sysbus 0x60200000
    file: "{gcs or HERE / "peers/flight_peer.py"}"
    baudRate: 57600
'''
    if plant:
        text += f'''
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


PEERS = HERE / "shim"
HAND_I2C = {0x6A: "lsm6ds3trc.py", 0x1C: "lis3mdl.py"}


def esp_board(name: str, out: Path, hand: str | None, i2c: bool) -> Path:
    """Console, ADC-pad and GPIO7 peers (and the hand's IMU and magnetometer) on one ESP32-S3."""
    gen = out / "peers"
    gen.mkdir(parents=True, exist_ok=True)
    text = ""
    for part, cls, base, decl in (("console", "ConsolePeer", "Peer", "console: UART.ScriptedUartPeer @ uart0\n    baudRate: 115200"),
                            ("adc", "AdcPeer", "Peripheral", "adc: Scripted.ScriptedPeripheral @ sysbus 0xA0000400\n    size: 0x4"),
                            ("gpio", "GpioPeer", "Slave", "enable: Scripted.ScriptedGpioPeer @ none\n    numberOfGpios: 1\n    0 -> gpio@7")):
        script = gen / f"{name}-{part}.py"
        script.write_text(f'import pp_peers\n\n\nclass {base}(pp_peers.{cls}):\n    NAME = "{name}"\n')
        head, _, rest = decl.partition("\n")
        text += f'{head}\n    file: "{script}"\n' + (rest + "\n" if rest else "")
    if i2c:
        for address, fixture in HAND_I2C.items():
            copy = gen / f"{name}-{fixture}"
            source = (ROOT / "firmware/tests/fixtures" / fixture).read_text()
            copy.write_text((f'HAND = "{hand}"\n' if hand else "") + source)
            text += f'imu_{address:02x}: I2C.ScriptedI2cSlave @ i2c0 0x{address:X}\n    file: "{copy}"\n'
    path = out / f"{name}.board"
    path.write_text(text)
    return path


def run_test(args, sim: str, fixtures: Path) -> int:
    import json
    out = ROOT / "tmp/pyrite/out"
    out.mkdir(parents=True, exist_ok=True)
    esp = [m for m in args.machines.split(",") if m]
    script = (ROOT / args.script).resolve()
    build = ROOT / "tmp/pyrite/build"
    hands = "replay" if args.replay else "hand"          # --replay: apps/replay stand-ins, as palmpilot.py system --replay
    elfs = {"hand": build / "hand/sim.elf", "left": build / f"{hands}-left/sim.elf",
            "right": build / f"{hands}-right/sim.elf", "hub": build / "hub/sim.elf"}
    machines = ""
    for name in esp:
        board_file = esp_board(name, out, name if name in ("left", "right") else None, name != "hub")
        machines += (f"  {name}:\n    mcu: ESP32-S3-WROOM-1-N8R2\n    elf: {elfs[name]}\n    overlay: {board_file}\n")
    media = ""
    if len(esp) > 1:
        media += f"  - type: ble\n    connect: [{', '.join(n + '.radio' for n in esp)}]\n"
    if args.drone:
        machines += (f"  drone:\n    mcu: STM32F405RG\n    elf: {ELF}\n"
                     f"    overlay: {board(fixtures, gcs=DRONE / 'gcs_peer.py', plant=args.plant)}\n")
        media += "  - type: uart\n    connect: [drone.usart1, drone.gcs]\n"
    cfg = out / "pp_config.json"
    cfg.write_text(json.dumps({"machines": esp, "master": esp[0], "script": str(script), "out": str(out / "results")}))
    scenario = ROOT / "tmp/pyrite/test.yaml"
    scenario.write_text(f"machines:\n{machines}{'media:' + chr(10) + media if media else ''}timeout: {args.timeout}\n"
                        "expect:\n  - \"RESULT: PASS\"\nexpect_absent:\n  - \"RESULT: FAIL\"\n")
    env = dict(os.environ, PYTHONUNBUFFERED="1", PP_CONFIG=str(cfg), PALMPILOT_OUT=str(out / "results"), PALMPILOT_DRONE="f405",
               PALMPILOT_DRONE_BOARD=str(fixtures / "tests/stm/matek-f405-wing"),
               PYTHONPATH=os.pathsep.join(filter(None, [str(PEERS), str(DRONE), str(ROOT / "firmware/tests"), str(ROOT / "firmware/tests/fixtures"),
                                                        os.environ.get("PYRITE_PYSITE")])))
    start = time.monotonic()
    code = subprocess.run([sim, "run", "--scenario", str(scenario), "--ascii"], env=env, cwd=ROOT).returncode
    print(f"wall {time.monotonic() - start:.0f} s, exit {code}", file=sys.stderr)
    return code


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["drone", "test"])
    ap.add_argument("script", nargs="?", help="test: a firmware/tests/s*.py script, run unmodified")
    ap.add_argument("--machines", default="", help="test: comma list of ESP32-S3 machines: hand, or left,right,hub")
    ap.add_argument("--drone", action="store_true", help="test: add the F405 ArduCopter machine, the hub bridge to its USART1")
    ap.add_argument("--replay", action="store_true", help="test: scripted stand-in hands (apps/replay)")
    ap.add_argument("--plant", action="store_true", help="test: the drone flies quad_plant")
    ap.add_argument("--timeout", type=float, default=75, help="virtual seconds")
    args = ap.parse_args()
    sim = os.environ.get("PYRITE_SIM") or sys.exit("set PYRITE_SIM to pyrite's target/release/sim")
    fixtures = Path(os.environ.get("PYRITE_FIXTURES") or sys.exit("set PYRITE_FIXTURES to a sim-fixtures checkout"))
    if not ELF.exists():
        sys.exit(f"{ELF} missing: run sh simulation/drone/fetch_arducopter.sh")
    if args.stage == "test":
        return run_test(args, sim, fixtures)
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
    code = subprocess.run([sim, "run", "--scenario", str(scenario), "--ascii", *os.environ.get("PYRITE_SIM_ARGS", "").split()], env=env).returncode
    print(f"wall {time.monotonic() - start:.0f} s, exit {code}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
