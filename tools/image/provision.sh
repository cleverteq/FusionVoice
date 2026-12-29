#!/bin/sh
# Runs inside the build machine (started by build-image.sh): install, turn the boot screen on, restart, check, seal, power off.
say() { echo "PROVISION: $*" > /dev/ttyS0; }
fail() {
    say "FAILED: $*"
    tail -n 30 /root/provision.log 2>/dev/null | sed 's/^/PROVISION: log: /' > /dev/ttyS0
    poweroff
    exit 1
}
F=/opt/fvsrc/installer/install.sh
if [ "${1:-}" != "seal" ]; then
    mkdir -p /opt/fvsrc && tar -xzf /mnt/seed/fv.tar.gz -C /opt/fvsrc || fail "unpack"
    # an ordinary PC console (the cloud image talks to a serial port)
    printf 'GRUB_CMDLINE_LINUX=""\nGRUB_TERMINAL=console\n' > /etc/default/grub.d/yy-fusionvoice-device.cfg
    sh $F apply --no-firewall > /root/provision.log 2>&1 || fail "install"
    say "installed"
    sh $F boot-screen on >> /root/provision.log 2>&1 || fail "boot screen"
    URL=$(cat /mnt/seed/update-url)
    if [ -n "$URL" ]; then sh $F update set-url "$URL" >> /root/provision.log 2>&1 || fail "update address"; fi
    cp /mnt/seed/provision.sh /root/provision.sh
    printf '[Unit]\nAfter=multi-user.target fusionvoice-web.service\n[Service]\nType=oneshot\nExecStart=/bin/sh /root/provision.sh seal\n[Install]\nWantedBy=graphical.target\n' \
        > /etc/systemd/system/fv-seal.service
    systemctl enable fv-seal.service > /dev/null 2>&1 || fail "seal service"
    touch /etc/cloud/cloud-init.disabled
    say "restarting"
    reboot
else
    systemctl disable fv-seal.service > /dev/null 2>&1
    rm -f /etc/systemd/system/fv-seal.service
    sleep 15
    fusionvoice doctor > /root/provision.log 2>&1 || fail "doctor"
    say "checks passed: $(tail -n 1 /root/provision.log)"
    fusionvoice seal > /root/provision.log 2>&1 || fail "seal"
    rm -rf /opt/fvsrc /root/provision.sh /root/provision.log
    say "OK"
    poweroff
fi
