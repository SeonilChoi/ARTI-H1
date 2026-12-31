#!/usr/bin/env bash
# Start-up services of the on-board computer (ARTI-H1). Uses sudo: run it yourself.
#
#   requirements/install-services.sh [--workspace DIR] [--bridge FILE] [--remove]
#
# Installs and enables three systemd units (requirements/systemd/):
#   arti-can           CAN interface of the ankle motors, up after boot (no frame is sent)
#   arti-zenoh-bridge  Zenoh-ROS 2 bridge, loopback only     (skipped when zenoh-bridge-ros2dds is not found)
#   arti-speech        speaker program                       (skipped when the workspace has no built behavior)
# The controller is NOT started at boot and no unit for it exists: it homes the legs (moves the motors) when it
# starts, so an operator starts it by hand with the robot on the hanger.
#   --workspace DIR  colcon workspace that built behavior (default: three folders above this one, <ws>/src/<repo>)
#   --bridge FILE    zenoh-bridge-ros2dds executable (default: the one on PATH)
#   --remove         disable and delete the three units
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
WORKSPACE="$(cd "$REPO/../../.." && pwd)"
BRIDGE="$(command -v zenoh-bridge-ros2dds || true)"
REMOVE=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --workspace) WORKSPACE="$(cd "$2" && pwd)"; shift 2 ;;
        --bridge) BRIDGE="$2"; shift 2 ;;
        --remove) REMOVE=1; shift ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 2 ;;
    esac
done

UNITS=(arti-can arti-zenoh-bridge arti-speech)
if [[ "$REMOVE" -eq 1 ]]; then
    for unit in "${UNITS[@]}"; do
        sudo systemctl disable --now "$unit.service" 2>/dev/null || true
        sudo rm -f "/etc/systemd/system/$unit.service"
    done
    sudo systemctl daemon-reload
    echo "removed: ${UNITS[*]}"
    exit 0
fi

CAN_IF="$(awk '/type: *cubemars/ {found=1} found && /device:/ {print $2; exit}' "$REPO/config/arti_h1/motor.yaml")"
CAN_IF="${CAN_IF:-can1}"

install_unit() {   # unit name
    sed -e "s|@USER@|$USER|g" -e "s|@REPO@|$REPO|g" -e "s|@WORKSPACE@|$WORKSPACE|g" -e "s|@BRIDGE@|$BRIDGE|g" \
        -e "s|@CAN_IF@|$CAN_IF|g" "$REPO/requirements/systemd/$1.service" |
        sudo tee "/etc/systemd/system/$1.service" >/dev/null
    INSTALLED+=("$1")
    echo "installed $1"
}

INSTALLED=()
install_unit arti-can
if [[ -n "$BRIDGE" && -x "$BRIDGE" ]]; then
    install_unit arti-zenoh-bridge
else
    echo "skipped arti-zenoh-bridge: zenoh-bridge-ros2dds not found (pass --bridge FILE)"
fi
if [[ -x "$WORKSPACE/install/behavior/lib/behavior/speech" ]]; then
    install_unit arti-speech
else
    echo "skipped arti-speech: behavior is not built in $WORKSPACE (pass --workspace DIR)"
fi

sudo systemctl daemon-reload
for unit in "${INSTALLED[@]}"; do
    sudo systemctl enable "$unit.service"
done
echo "enabled: ${INSTALLED[*]}. Reboot, then check with: systemctl status ${INSTALLED[*]/%/.service}"
