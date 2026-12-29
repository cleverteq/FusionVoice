#!/bin/bash
# Build a ready-made FusionVoice disk image (amd64 PCs and mini PCs) from Debian's official cloud image.
# Needs a Linux machine with /dev/kvm, internet, and: qemu-system-x86 qemu-utils genisoimage xz-utils
# Usage (as root):  build-image.sh debian-13-generic-amd64.qcow2 OUTPUT-FOLDER [https://your-update-address/]
# CHECK the downloaded Debian image against Debian's SHA512SUMS before you use it.
set -euo pipefail
BASE=$(realpath "$1"); OUT=$(realpath "$2"); URL=${3:-}
HERE=$(dirname "$(realpath "$0")"); ROOT=$(realpath "$HERE/../..")
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/engine/fusionvoice/__init__.py" | tr -d '\r')
NAME="fusionvoice-$VERSION-debian13-amd64"
W=$(mktemp -d /var/tmp/fv-image.XXXXXX)
trap 'rm -rf "$W"' EXIT

if ! ls "$ROOT"/installer/update-keys/*.pub.pem >/dev/null 2>&1; then
    echo "WARNING: no release key in installer/update-keys. Devices made from this image can NEVER be updated (docs/UPDATES.md)."
fi
[ -n "$URL" ] || echo "WARNING: no update address given: sealed devices cannot set one later; they are updated by uploading a .fvfw file."

mkdir -p "$W/pack/engine" "$W/seed"
cp -r "$ROOT/engine/fusionvoice" "$W/pack/engine/"
cp -r "$ROOT/installer" "$ROOT/NOTICE" "$ROOT/LICENSE" "$W/pack/"
find "$W/pack" -name __pycache__ -type d -prune -exec rm -rf {} +
tar -czf "$W/seed/fv.tar.gz" -C "$W/pack" .
tr -d '\r' < "$HERE/provision.sh" > "$W/seed/provision.sh"
printf '%s' "$URL" > "$W/seed/update-url"
printf 'instance-id: fusionvoice-image\nlocal-hostname: debian\n' > "$W/seed/meta-data"
printf '%s\n' '#cloud-config' 'users: []' 'runcmd:' '  - mkdir -p /mnt/seed && mount -L cidata /mnt/seed && sh /mnt/seed/provision.sh' > "$W/seed/user-data"
genisoimage -quiet -output "$W/seed.iso" -volid cidata -joliet -rock "$W/seed"
qemu-img convert -O qcow2 "$BASE" "$W/disk.qcow2"
qemu-img resize -q "$W/disk.qcow2" 8G

echo "installing inside a virtual machine (a few minutes)..."
timeout 3600 qemu-system-x86_64 -enable-kvm -m 3072 -smp "$(nproc)" -drive file="$W/disk.qcow2",if=virtio,discard=unmap \
    -drive file="$W/seed.iso",media=cdrom -nic user,model=virtio-net-pci -display none -serial file:"$W/serial.log"
grep -a "PROVISION:" "$W/serial.log" | tr -d '\r' | sed 's/.*PROVISION:/  /' | cut -c1-200
grep -aq "PROVISION: OK" "$W/serial.log" || { echo "BUILD FAILED"; exit 1; }

echo "packing..."
mkdir -p "$OUT"
qemu-img convert -O raw "$W/disk.qcow2" "$W/$NAME.img"
xz -T0 -9 -c "$W/$NAME.img" > "$OUT/$NAME.img.xz"
(cd "$OUT" && sha256sum "$NAME.img.xz" > "$NAME.img.xz.sha256")
ls -l "$OUT/$NAME.img.xz"
echo "image ready: $OUT/$NAME.img.xz"
