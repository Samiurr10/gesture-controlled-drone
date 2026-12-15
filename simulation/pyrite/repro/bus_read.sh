#!/bin/sh
# usage: PYRITE_SIM=.../target/release/sim PYRITE_FIXTURES=<sim-fixtures> sh bus_read.sh
# Today: error: imu.on_timer raised 200x, first: AttributeError: '_Ctx' object has no attribute 'bus_read'
cd "$(dirname "$0")"
sed "s#\$PYRITE_FIXTURES#$PYRITE_FIXTURES#" bus_read.yaml.in > .run.yaml
"$PYRITE_SIM" run --scenario .run.yaml; code=$?
rm -f .run.yaml
exit $code
