#!/bin/sh
# Builds tmp/drone/pixhawk6x-<name>.elf: ArduCopter for the Pixhawk 6X from any ArduPilot checkout (Copter-4.7.1, or master 9dd2e0f3 =
# the fixture's 4.8.0-dev) with the fixture's Valkyrie defaults minus FORMAT_VERSION, plus gesture.parm. The fixture ELF
# itself loses every parameter at reboot (FORMAT_VERSION default = firmware's, so it is never stored), and ArduCopter 4.7.1's
# Pixhawk6X image does not get past IMU detection on pyrite's board.
# Toolchain: Arm GNU 11.3.rel1; waf needs empy==3.3.4, pexpect, future. Paths without spaces.
#   sh simulation/drone/pixhawk6x/build.sh <ardupilot checkout> <arm-none-eabi bin dir> <sim-fixtures checkout> <name>
set -eu
AP=${1:?ardupilot checkout}; GCC=${2:?arm-none-eabi bin dir}; SF=${3:?sim-fixtures checkout}; NAME=${4:?name, e.g. 471}
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$HERE/../../.." && pwd)
export PATH="$GCC:$PATH"
PARM="$AP/gesture-defaults.parm"
{ grep -v -E '^(FORMAT_VERSION|BRD_IO_ENABLE) ' "$SF/tests/stm/pixhawk6x/arducopter-valkyrie/defaults.parm"; echo "BRD_IO_ENABLE 0"
  grep -v '^#' "$HERE/gesture.parm"; } > "$PARM"
cd "$AP"
./waf configure --board Pixhawk6X --default-parameters="$PARM"
./waf copter
mkdir -p "$ROOT/tmp/drone"
cp build/Pixhawk6X/bin/arducopter "$ROOT/tmp/drone/pixhawk6x-$NAME.elf"
