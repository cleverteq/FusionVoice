#!/bin/sh
# FusionVoice installer. Usage: sudo ./install.sh preview|apply|doctor|status|undo|setup-link [options]   (./install.sh --help)
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if ! command -v python3 >/dev/null 2>&1; then
    if [ "${1:-}" = "apply" ] && [ "$(id -u)" = "0" ]; then
        echo "installing python3, which the installer itself needs"
        DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 update -q
        DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y -q --no-install-recommends python3
    else
        echo "python3 is missing. 'sudo ./install.sh apply' installs it, or run:  sudo apt-get install python3" >&2
        exit 1
    fi
fi
exec python3 -B -I "$HERE/installer.py" "$@"
