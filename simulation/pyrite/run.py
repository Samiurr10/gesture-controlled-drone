#!/usr/bin/env python3
"""Runs the drone on pyrite: stock ArduCopter 4.7.1 on a Matek F405-Wing, flown by quad_plant.

    PYRITE_SIM=<pyrite>/target/release/sim PYRITE_FIXTURES=<sim-fixtures checkout> \
    PYRITE_PYSITE=<dir with pymavlink> python3 simulation/pyrite/run.py drone

Stages: `system` is the whole gesture-controlled drone (3 ESP32-S3 + F405 + plant) driven by peers only, so it can be snapshotted
(PYRITE_SIM_ARGS="--save-snapshot X --snapshot-at S" / "--restore X"); `test` runs the thread-driven firmware/tests scripts; `drone` is S3-A/S3-B's flight-controller half with the hub's command records played by
peers/flight_peer.py (the hub's own ESP32-S3 images need ESP-IDF, not installed yet).
The board is the sim-fixtures matek-f405-wing board with its IMU and barometer swapped for the
plant's (simulation/drone/imu_plant.py, baro_plant.py), a motor tap and the ground station.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DRONE = ROOT / "simulation/drone"
ELF = ROOT / "tmp/drone/matekf405-wing-arducopter.elf"      # simulation/drone/fetch_arducopter.sh


def board(fixtures: Path, gcs: Path = None, plant: bool = True, name: str = "f405-drone.board") -> Path:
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
    path = out / name
    put(path, text)
    return path


def h7_board(fixtures: Path, gcs: Path, tag: str = "") -> Path:
    """sim-fixtures' Pixhawk 6X board with its three ICM-45686 and the BMP388 moved by the plant, a motor tap and the ground station."""
    base = fixtures / "tests/stm/pixhawk6x/arducopter-valkyrie"
    out = HERE.parents[1] / "tmp/pyrite"
    out.mkdir(parents=True, exist_ok=True)
    text = (base / "pixhawk6x.board").read_text()
    for slot in (1, 2, 3):
        text = re.sub(rf"(imu{slot}: SPI\.ScriptedSpiSlave @ spi{slot}\n)    [^\n]*\n",
                      rf"""\1    script: "exec(open('{DRONE / 'imu45686_plant.py'}').read()); SLOT = {slot}"\n""", text)
    text = text.replace("{TEST_DIR}/../arducopter-sitl-replay/peers/bmp388.py", str(DRONE / "bmp388_plant.py"))
    card = out / f"h7-card{tag}.img"                      # the card is written to; keep the fixture's image clean
    shutil.copyfile(base / "card.img", card)
    text = text.replace("{TEST_DIR}/card.img", str(card)).replace("{TEST_DIR}", str(base))
    text = re.sub(r'(gcs: UART\.ScriptedUartPeer @ sysbus 0xA0000000\n)    file: "[^"]*"', rf'\1    file: "{gcs}"', text)
    text += f'''
// Reads the motor timers for quad_plant (not bus-addressed; parked on a 4-byte window).
tap: Scripted.ScriptedPeripheral @ sysbus 0xA0000400
    size: 0x4
    file: "{HERE / "peers/motor_tap.py"}"
'''
    path = out / f"h7-system{tag}.board"
    put(path, text)
    return path


def put(path: Path, text: str) -> None:
    """Write only a changed file, so runs started side by side never read a half-rewritten board or script."""
    if not path.exists() or path.read_text() != text:
        path.write_text(text)


PEERS = HERE / "shim"
HAND_I2C = {0x6A: "lsm6ds3trc.py", 0x1C: "lis3mdl.py"}


SAVABLE = """

import pickle


def _snapshot(self):
    return pickle.dumps({k: v for k, v in vars(self).items() if k != "ctx"})


def _restore(self, data):
    vars(self).update(pickle.loads(data))


Slave.snapshot, Slave.restore = _snapshot, _restore
"""


def esp_board(name: str, out: Path, hand: str | None, i2c: bool, module: str = "pp_peers", savable: bool = False) -> Path:
    """Console, ADC-pad and GPIO7 peers (and the hand's IMU and magnetometer) on one ESP32-S3.
    `savable`: the system scenario's peers (gd_peers) and IMU fixtures with snapshot()/restore() appended to the copy."""
    gen = out / "peers"
    gen.mkdir(parents=True, exist_ok=True)
    text = ""
    for part, cls, base, decl in (("console", "ConsolePeer", "Peer", "console: UART.ScriptedUartPeer @ uart0\n    baudRate: 115200"),
                            ("adc", "AdcPeer", "Peripheral", "adc: Scripted.ScriptedPeripheral @ sysbus 0xA0000400\n    size: 0x4"),
                            ("gpio", "GpioPeer", "Slave", "enable: Scripted.ScriptedGpioPeer @ none\n    numberOfGpios: 1\n    0 -> gpio@7")):
        script = gen / f"{name}-{part}.py"
        bridge = '    BRIDGE = True\n' if savable and name == "hub" and part == "console" else ""
        put(script, f'import {module}\n\n\nclass {base}({module}.{cls}):\n    NAME = "{name}"\n{bridge}')
        head, _, rest = decl.partition("\n")
        text += f'{head}\n    file: "{script}"\n' + (rest + "\n" if rest else "")
    if i2c:
        for address, fixture in HAND_I2C.items():
            copy = gen / f"{name}-{fixture}"
            source = (ROOT / "firmware/tests/fixtures" / fixture).read_text()
            put(copy, (f'HAND = "{hand}"\n' if hand else "") + source + (SAVABLE if savable else ""))
            text += f'imu_{address:02x}: I2C.ScriptedI2cSlave @ i2c0 0x{address:X}\n    file: "{copy}"\n'
    path = out / f"{name}.board"
    put(path, text)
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


def run_system(args, sim: str, fixtures: Path) -> int:
    """Left + right + hub + F405 + plant with no script thread: peers/system_peer.py conducts the whole gesture flight as a
    state machine and the hub's console peer is the host bridge, so every piece of state can be saved (--save-snapshot)."""
    tag = os.environ.get("PYRITE_TAG", "")             # runs side by side (the card image is written to) take a tag each
    out = ROOT / f"tmp/pyrite/system{tag}"
    out.mkdir(parents=True, exist_ok=True)
    build = ROOT / "tmp/pyrite/build"
    machines = ""
    for name in ("left", "right", "hub"):
        board_file = esp_board(name, out, name if name != "hub" else None, name != "hub", module="gd_peers", savable=True)
        machines += (f"  {name}:\n    mcu: ESP32-S3-WROOM-1-N8R2\n    elf: {build / f'hand-{name}' / 'sim.elf' if name != 'hub' else build / 'hub/sim.elf'}\n"
                     f"    overlay: {board_file}\n")
    h7 = args.fc == "h7"
    h7_elf = ROOT / f"tmp/drone/pixhawk6x-{os.environ.get('PYRITE_H7_ELF', 'gesture')}.elf"                # simulation/drone/pixhawk6x/build.sh
    if h7 and not h7_elf.exists():
        sys.exit(f"{h7_elf} missing: run sh simulation/drone/pixhawk6x/build.sh")
    gcs = HERE / "peers/system_peer.py"
    machines += (f"  drone:\n    mcu: {'Pixhawk6X' if h7 else 'STM32F405RG'}\n    elf: {h7_elf if h7 else ELF}\n"
                 f"    overlay: {h7_board(fixtures, gcs, tag) if h7 else board(fixtures, gcs=gcs, plant=True, name='f405-system.board')}\n")
    scenario = out / ("system-h7.yaml" if h7 else "system.yaml")
    put(scenario, f"machines:\n{machines}media:\n  - type: ble\n    connect: [left.radio, right.radio, hub.radio]\n"
                        f"  - type: uart\n    connect: [drone.{'uart7' if h7 else 'usart1'}, drone.gcs]\n"
                        f"timeout: {args.timeout}\nexpect:\n  - \"RESULT: PASS\"\nexpect_absent:\n  - \"RESULT: FAIL\"\n  - \"HardFault\"\n")
    board_dir = fixtures / "tests/stm" / ("pixhawk6x/arducopter-valkyrie" if h7 else "matek-f405-wing")
    env = dict(os.environ, PYTHONUNBUFFERED="1", PALMPILOT_DRONE=args.fc, PALMPILOT_DRONE_BOARD=str(board_dir),
               PYTHONPATH=os.pathsep.join(filter(None, [str(HERE / "peers"), str(DRONE), str(ROOT / "firmware/tests/fixtures"),
                                                        os.environ.get("PYRITE_PYSITE")])))
    sa = os.environ.get("PYRITE_SIM_ARGS", "").split()
    if "--save-snapshot" in sa:
        Path(sa[sa.index("--save-snapshot") + 1]).unlink(missing_ok=True)       # a stale file must not pass for this save
    start = time.monotonic()
    code = subprocess.run([sim, "run", "--scenario", str(scenario), "--ascii", *sa], env=env, cwd=ROOT).returncode
    print(f"wall {time.monotonic() - start:.0f} s, exit {code}", file=sys.stderr)
    return saved_ok(code)


def saved_ok(code: int) -> int:
    """A save run stops before the verdict (exit 1); it succeeded if the snapshot file was written."""
    sa = os.environ.get("PYRITE_SIM_ARGS", "").split()
    if "--save-snapshot" not in sa or "--snapshot-at" not in sa:
        return code
    path = Path(sa[sa.index("--save-snapshot") + 1])
    if path.is_file() and path.stat().st_size > 0 and "--restore" not in sa:
        print(f"SNAPSHOT SAVED at {sa[sa.index('--snapshot-at') + 1]} s: {path}")
        return 0
    return code or 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["drone", "test", "system"])
    ap.add_argument("script", nargs="?", help="test: a firmware/tests/s*.py script, run unmodified")
    ap.add_argument("--machines", default="", help="test: comma list of ESP32-S3 machines: hand, or left,right,hub")
    ap.add_argument("--drone", action="store_true", help="test: add the F405 ArduCopter machine, the hub bridge to its USART1")
    ap.add_argument("--replay", action="store_true", help="test: scripted stand-in hands (apps/replay)")
    ap.add_argument("--plant", action="store_true", help="test: the drone flies quad_plant")
    ap.add_argument("--fc", choices=["f405", "h7"], default="f405", help="system: the flight controller, Matek F405-Wing or Pixhawk 6X (STM32H753)")
    ap.add_argument("--timeout", type=float, help="virtual seconds (default 75; 120 for system --fc h7, whose firmware boots twice at 18 s)")
    args = ap.parse_args()
    args.timeout = args.timeout or (120 if args.stage == "system" and args.fc == "h7" else 75)
    sim = os.environ.get("PYRITE_SIM") or sys.exit("set PYRITE_SIM to pyrite's target/release/sim")
    fixtures = Path(os.environ.get("PYRITE_FIXTURES") or sys.exit("set PYRITE_FIXTURES to a sim-fixtures checkout"))
    if not ELF.exists() and not (args.stage == "system" and args.fc == "h7"):
        sys.exit(f"{ELF} missing: run sh simulation/drone/fetch_arducopter.sh")
    if args.stage == "system":
        return run_system(args, sim, fixtures)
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
