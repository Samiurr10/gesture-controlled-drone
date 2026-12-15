#!/usr/bin/env python3
"""Builds a PalmPilot ESP32-S3 app and wraps it for pyrite: build.py hand:left hub ...

Needs ESP-IDF v5.5.2 on PATH (`. $IDF_PATH/export.sh`) and PYRITE_FIXTURES (a sim-fixtures checkout,
for the ROM wrapper and the S3 mask ROM). Output: tmp/pyrite/build/<app>[-<variant>]/sim.elf.
Same bootloader/partition/app binaries as the board and the Simantic path; only the ROM wrapper differs.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPS = ROOT / "firmware/apps"
OUT = ROOT / "tmp/pyrite/build"


def run(cmd):
    print("+", " ".join(map(str, cmd)), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def build(spec, fixtures):
    name, _, variant = spec.partition(":")
    app = APPS / name
    out = OUT / (f"{name}-{variant}" if variant else name)
    out.mkdir(parents=True, exist_ok=True)
    defaults = [app / "sdkconfig.defaults"] + ([app / f"sdkconfig.{variant}"] if variant else [])
    run(["idf.py", "-C", app, "-B", out, "-D", f"SDKCONFIG={out}/sdkconfig",
         "-D", "SDKCONFIG_DEFAULTS=" + ";".join(map(str, defaults)), "-D", "IDF_TARGET=esp32s3", "build"])
    project = next(l.strip()[8:].rstrip(")").strip().strip('"') for l in (app / "CMakeLists.txt").read_text().splitlines()
                   if l.strip().startswith("project("))
    flash = out / "flash.bin"
    run([sys.executable, "-m", "esptool", "--chip", "esp32s3", "merge_bin", "-o", flash, "--flash_mode", "dio",
         "--flash_size", "4MB", "--flash_freq", "40m", "0x0", out / "bootloader/bootloader.bin",
         "0x8000", out / "partition_table/partition-table.bin", "0x10000", out / f"{project}.bin"])
    rom = OUT / "esp32s3_rom.bin"
    if not rom.exists():
        run([sys.executable, fixtures / "scripts/esp_rom_bin.py", fixtures / "third-party/esp-rom/esp32s3_rom.elf", rom])
    run([sys.executable, fixtures / "scripts/esp32s3_build_image.py", "--rom", rom, "--flash", flash, "-o", out / "sim.elf"])
    print(f"{out / 'sim.elf'}")


if __name__ == "__main__":
    fixtures = Path(os.environ["PYRITE_FIXTURES"])
    for spec in sys.argv[1:]:
        build(spec, fixtures)
