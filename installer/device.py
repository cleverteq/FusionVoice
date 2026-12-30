"""A FusionVoice DEVICE (an image made by tools/image). What the box does for itself:

  boot    at every start: use the whole disk, make its OWN certificates (unique per device), open the firewall for the network it is on
  screen  on an attached screen: the address and, while nobody has set the box up, a one-time set-up link (being able to see the screen is the proof)
  seal    turn a freshly installed machine into the master copy: no remote login, no accounts, nothing that must be unique is left

Each function takes the installer module (`I`) so that nothing is written twice.
"""
import contextlib
import glob
import json
import os
import re
import pwd
import select
import shutil
import stat
import subprocess
import sys
import time

LINK_SECONDS = 25 * 60          # a set-up link lives 30 minutes; a new one is shown before that
STICK_SECONDS = 5 * 60          # a newly plugged stick is not given an older link than this
USB_MOUNT = "/run/fusionvoice-usb"
# Windows hides file endings, so "name.txt.txt" counts as well
USB_SETUP = re.compile(r"fusionvoice-setup(\.txt){1,2}", re.IGNORECASE)
USB_BACKUPS = re.compile(r"fusionvoice-backups(\.txt){1,2}", re.IGNORECASE)
AUTO_BACKUP = re.compile(r"fusionvoice-auto-[0-9]{8}-[0-9]{4}\.fvbk")
USB_RESET = re.compile(r"fusionvoice-reset(\.txt){1,2}", re.IGNORECASE)
UNITS = ("fusionvoice-boot.service", "fusionvoice-screen.service")


def units(I):
    run_it = f"ExecStart=/usr/bin/python3 -B -I {I.CODE}/installer/installer.py"
    I.write("/etc/systemd/system/" + UNITS[0], f"""[Unit]
Description=FusionVoice device start (disk, certificates, firewall)
After=network-online.target
Wants=network-online.target
Before=fusionvoice-web.service

[Service]
Type=oneshot
RemainAfterExit=yes
{run_it} device-boot

[Install]
WantedBy=multi-user.target
""")
    I.write("/etc/systemd/system/" + UNITS[1], f"""[Unit]
Description=FusionVoice screen
After={UNITS[0]} fusionvoice-web.service plymouth-quit-wait.service
Conflicts=getty@tty1.service

[Service]
{run_it} device-screen
StandardInput=tty
StandardOutput=tty
TTYPath=/dev/tty1
TTYReset=yes
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
""")
    I.run("systemctl", "daemon-reload")
    I.run("systemctl", "mask", "getty@tty1.service")
    I.run("systemctl", "enable", *UNITS)


def grow(I):
    """the image is small; the disk of the device is not"""
    root = I.run("findmnt", "-no", "SOURCE", "/")[1].strip()
    name = os.path.basename(os.path.realpath(root))
    number = I.read(f"/sys/class/block/{name}/partition").strip()
    disk = I.run("lsblk", "-no", "PKNAME", root)[1].strip()
    if number and disk and I.run("growpart", f"/dev/{disk}", number, check=False)[0] == 0:
        I.run("resize2fs", root, check=False)


def refresh(I, wait_seconds=0):
    """certificates and firewall follow the network the device is on now"""
    m = I.manifest()
    end = time.time() + wait_seconds
    while not I.lan_networks() and time.time() < end:
        time.sleep(3)
    changed = I.certificates(m)
    lan = I.lan_networks()                  # private networks only: a box wired straight to the internet opens nothing
    if lan:
        m["lan"] = lan
        I.firewall(m, lan, m.get("providers", []), m["port"])
        I.save_manifest(m)
    I.blocking()
    if changed:
        I.wire_asterisk()                  # encrypted calls use the certificate, which changed
        I.run("systemctl", "try-restart", "asterisk", check=False)
        I.run("systemctl", "try-restart", I.UNITS[1], check=False)


def boot(I):
    grow(I)
    refresh(I, wait_seconds=60)


def fingerprint(I):
    out = I.run("openssl", "x509", "-in", I.TLS + "/ca.crt", "-noout", "-fingerprint", "-sha256", check=False)[1]
    return out.split("=", 1)[-1].strip()


def typed(seconds):
    """a line typed on the box's own keyboard, or None when nothing was typed"""
    try:
        if not select.select([sys.stdin], [], [], seconds)[0]:
            return None
        line = sys.stdin.readline()
    except (OSError, ValueError):
        line = ""
    if not line:                     # no keyboard to read from
        time.sleep(seconds)
        return None
    return line.strip()


def factory_reset(I):
    """a ready-made box goes back to how it came and restarts; on a machine that was installed by hand only FusionVoice's own data goes"""
    box = bool(I.manifest().get("device"))
    """back to how the box came: accounts, two-factor, phones, lines, rules, recordings, messages, history, logs and certificates are
    erased; the software stays. Only the box's own screen and keyboard reach this: whoever can do that already holds the box."""
    print("\n  Erasing. " + ("The box restarts by itself; this takes a minute or two." if box else "FusionVoice data only."), flush=True)
    I.run("systemctl", "stop", *I.UPDATE_UNITS, *I.UNITS, "asterisk", "fail2ban", check=False)
    for folder in (I.STATE_DIR, I.WEB_DIR, I.BACKUP_DIR, I.TRANSFER, I.SPOOL + "/fusionvoice", I.CDR_DIR, *((I.TLS, "/var/log/journal") if box else ())):
        if os.path.isdir(folder) and os.path.realpath(folder) == folder:       # never empty whatever a link points to
            empty(folder)
    for path in ("/var/lib/asterisk/astdb.sqlite3", *(("/var/lib/fail2ban/fail2ban.sqlite3",) if box else ())):
        if os.path.exists(path):
            os.remove(path)
    if box:                          # the logs of a machine somebody installed by hand are not ours to erase
        for d, _, files in os.walk("/var/log"):
            for name in files:
                path = os.path.join(d, name)
                if not os.path.islink(path):
                    os.close(os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK))
    m = I.manifest()
    m["providers"] = []
    I.save_manifest(m)
    I.wire_asterisk()                # fresh settings files, without the old lines and their passwords
    os.sync()
    if box:
        I.run("systemctl", "reboot", check=False)
        time.sleep(300)
        return
    I.run("systemctl", "restart", "asterisk", check=False)
    I.run("systemctl", "start", "fail2ban", *I.UNITS, *I.UPDATE_UNITS[1::2], check=False)
    print("  Done. Run  sudo fusionvoice setup-link  to create the administrator again.", flush=True)


def insertion(disk):
    """the kernel's running number of this plug-in: a stick pulled out and put back gets a new one, even under the same device name"""
    try:
        with open(f"/sys/block/{os.path.basename(disk)}/diskseq", encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return ""


def usb_sticks(I):
    """FAT file systems on USB drives the box is not running from: {one key per insertion: device}"""
    try:
        disks = json.loads(I.run("lsblk", "-J", "-p", "-o", "NAME,FSTYPE,TRAN,MOUNTPOINT", check=False)[1])["blockdevices"]
    except (ValueError, KeyError):
        return {}
    found = {}
    for disk in disks:
        parts = disk.get("children") or [disk]
        if disk.get("tran") != "usb" or any(p.get("mountpoint") for p in parts):
            continue
        for p in parts:
            if p.get("fstype") == "vfat":
                found[p["name"] + "#" + insertion(disk["name"])] = p["name"]
    return found


@contextlib.contextmanager
def mounted(I, part):
    os.makedirs(USB_MOUNT, mode=0o700, exist_ok=True)
    if I.run("mount", "-t", "vfat", "-o", "nosuid,nodev,noexec,sync", part, USB_MOUNT, check=False)[0] != 0:
        yield None
        return
    try:
        yield USB_MOUNT
    finally:
        os.sync()
        I.run("umount", USB_MOUNT, check=False)


def usb_note(I, link, claimed, addresses, port):
    """what a stick is told; the set-up link is the same one the screen shows (a box has one valid link at a time)"""
    if not addresses or not I.lan_networks():
        return "FusionVoice has no private network yet. Connect a network cable and leave the stick in.\n"
    where = f"FusionVoice\n\nAddress:  https://{addresses[0]}:{port}\n\n"
    if claimed:
        return where + "This box is set up. Open the address in a browser and log in.\n"
    if not link:
        return where + "The box is still starting. Leave the stick in.\n"
    return (where + "To set it up, open this link in a browser on the same network. It works once, for 30 minutes\n"
            "from when this file was written (the box writes a new one while the stick stays in):\n\n" + link + "\n\n"
            "The browser warns about the certificate the first time. Check that its authority has this SHA-256 fingerprint:\n"
            + fingerprint(I) + "\n")


def stored_backups(I):
    """the automatic backups on the box, newest first"""
    try:
        return sorted((n for n in os.listdir(I.WEB_DIR + "/backups") if AUTO_BACKUP.fullmatch(n)), reverse=True)
    except OSError:
        return []


def copy_backups(I, folder, marker):
    """the automatic backups onto a stick that asks for them (they are encrypted)"""
    dest = os.path.join(folder, "fusionvoice-backups-files")
    os.makedirs(dest, exist_ok=True)
    source = I.WEB_DIR + "/backups"
    names = stored_backups(I) if os.path.realpath(source) == source else []
    for name in names:
        target = os.path.join(dest, name)
        if os.path.exists(target) or any(n > name and n.split("-")[2] == name.split("-")[2] for n in names):
            continue
        # the web service owns that folder: never follow a link as root
        fd = os.open(I.WEB_DIR + "/backups/" + name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                continue
            with open(target + ".part", "wb") as out:
                shutil.copyfileobj(f, out)
        os.replace(target + ".part", target)
    days = []                                  # one file per day is kept, 30 days: many backups on one day push out nothing older
    for old in sorted((n for n in os.listdir(dest) if AUTO_BACKUP.fullmatch(n)), reverse=True):
        day = old.split("-")[2]
        if day in days or len(days) >= 30:
            os.remove(os.path.join(dest, old))
        else:
            days.append(day)
    with open(marker, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(f"{len(names)} backup file(s) of the box are in the folder fusionvoice-backups-files. Keep the backup password: without it they cannot be opened.\n")


def serve_usb(I, part, text):
    """one stick: -> True when it asked for a factory reset (and the request has been used up).
    Having the box in your hands is the proof, as with its screen."""
    try:
        with mounted(I, part) as folder:
            if not folder:
                return False
            names = os.listdir(folder)
            for name in names:
                if USB_RESET.fullmatch(name):
                    path = os.path.join(folder, name)
                    with open(path, "rb") as f:
                        word = f.read(64).decode("utf-8-sig", "replace").strip()
                    if word.upper().startswith("ERASE"):
                        # renamed BEFORE erasing, so a stick left in the box cannot erase it again; if that fails, nothing is erased
                        os.replace(path, os.path.join(folder, "fusionvoice-reset.done.txt"))
                        return True
            for name in names:
                if USB_BACKUPS.fullmatch(name):
                    copy_backups(I, folder, os.path.join(folder, name))
            for name in names:
                if USB_SETUP.fullmatch(name):
                    with open(os.path.join(folder, name), "w", encoding="utf-8", newline="\r\n") as f:
                        f.write(text)
    except OSError as e:
        print(f"  USB stick: {e}")
    return False


def screen(I):
    link, made, seen, shown, told = "", 0.0, None, None, {}
    while True:
        addresses = I.addresses()
        if seen is not None and addresses != seen:
            try:
                refresh(I)
            except I.Stop as e:
                print(e)
            link = ""
        seen = addresses
        port = I.manifest().get("port", 8443)
        claimed = os.path.exists(I.WEB_DIR + "/users.json")
        sticks = usb_sticks(I)
        told = {k: v for k, v in told.items() if k in sticks}  # a stick that was pulled out is new when it comes back
        fresh_stick = any(k not in told for k in sticks)       # it gets a link with most of its time left
        if claimed or not addresses:
            link = ""
        elif not link or time.time() - made > (STICK_SECONDS if fresh_stick else LINK_SECONDS):
            out = I.setup_link(port)
            link = out.split()[-1] if "#setup=" in out else ""
            made = time.time()
        for key, part in sticks.items():
            news = (claimed, tuple(addresses), link, tuple(stored_backups(I)[:1]))
            if told.get(key) == news:
                continue
            if serve_usb(I, part, usb_note(I, link, claimed, addresses, port)):
                factory_reset(I)
            told[key] = news
        lines = ["", "  FusionVoice", ""]
        if not addresses:
            lines += ["  No network yet. Connect a network cable; this screen updates by itself."]
        elif not I.lan_networks():
            lines += [f"  This box has the address {addresses[0]}, which is not a private network.", "  Connect it behind a router: nothing is opened on a public address."]
        else:
            lines += [f"  Address:  https://{addresses[0]}:{port}", ""]
            if claimed:
                lines += ["  This box is set up. Open the address in a browser and log in.", "",
                          "  Forgot the password and nobody else can reset it? Type RESET here and press Enter."]
            elif link:
                lines += ["  To set it up, open this link in a browser on the same network (it works once):", "", f"  {link}", "",
                          "  The browser warns about the certificate the first time. Check that its authority has this SHA-256 fingerprint:", f"  {fingerprint(I)}"]
        text = "\n".join(lines)
        if text != shown:                # redrawn only when something changed, so typing is not wiped away
            print("\033[2J\033[H" + text, flush=True)
            shown = text
        word = typed(10)
        if word is None:
            continue
        if word.upper() == "RESET":
            print("\n  FACTORY RESET erases every user, phone, line, rule, recording and message on this box. It cannot be undone."
                  "\n  Type ERASE and press Enter to go ahead, or just press Enter to cancel.", flush=True)
            if (typed(60) or "").upper() == "ERASE":
                factory_reset(I)
        shown = None


def write_network(I):
    """every wired interface asks for an address; nothing is tied to the hardware of the machine that built the image"""
    for path in glob.glob("/etc/netplan/*"):
        os.remove(path)
    if shutil.which("netplan"):
        I.write("/etc/netplan/10-fusionvoice.yaml", 'network:\n  version: 2\n  ethernets:\n    wired:\n      match:\n        name: "e*"\n      dhcp4: true\n      dhcp6: true\n', 0o600)
    else:
        I.write("/etc/systemd/network/10-fusionvoice.network", "[Match]\nName=e*\n\n[Network]\nDHCP=yes\n")
        I.run("systemctl", "enable", "systemd-networkd")


def empty(folder):
    for path in glob.glob(os.path.join(folder, "*")) + glob.glob(os.path.join(folder, ".[!.]*")):
        shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)


def _asterisk_ldd(I):
    bins = [I.AS.BINARY] + glob.glob("/usr/lib/asterisk/modules/*.so")
    return subprocess.run(["ldd", *bins], capture_output=True, text=True, check=False).stdout.splitlines()


def _missing_libs(lines):
    return sorted({line.split("=>", 1)[0].strip() for line in lines if "=> not found" in line})


def _keep_asterisk_runtime_libs(I):
    """mark shared libraries used by Asterisk as manual so purging build headers never removes a runtime library"""
    # ldd says /lib/..., Debian's package list says /usr/lib/...: ask about the real file, or nothing matches
    libs = sorted({os.path.realpath(line.split("=>", 1)[1].strip().split()[0]) for line in _asterisk_ldd(I) if "=> /" in line})
    if not libs:
        return
    q = subprocess.run(["dpkg", "-S", *libs], capture_output=True, text=True, check=False)
    pkgs = sorted({line.split(":", 1)[0] for line in q.stdout.splitlines() if ":" in line and not line.split(":", 1)[0].endswith(("-dev", "-dbg"))})
    if pkgs:
        I.run("apt-mark", "manual", *pkgs, check=False)


def seal(I, say=print):
    m = I.manifest()
    if not m or m.get("removed"):
        raise I.Stop("Install FusionVoice first.")
    env = {"DEBIAN_FRONTEND": "noninteractive"}
    apt = ["apt-get", "-o", "DPkg::Lock::Timeout=600"]
    say("      device packages")
    I.run(*apt, "install", "-y", "-q", "--no-install-recommends", "cloud-guest-utils", env=env)
    I.run("apt-mark", "manual", "cloud-guest-utils", "netplan.io", *I.COMMON_PACKAGES, check=False)
    if I.AS.marker():
        _keep_asterisk_runtime_libs(I)
        drop = [p for p in I.AS.BUILD_PACKAGES if I.installed(p)]
        if drop:
            say("      removing build tools to shrink the image")
            I.run(*apt, "purge", "-y", "-q", "--auto-remove", *drop, env=env)
    say("      switching off local name lookups (LLMNR port 5355, mDNS)")
    os.makedirs("/etc/systemd/resolved.conf.d", exist_ok=True)
    I.write("/etc/systemd/resolved.conf.d/10-fusionvoice.conf", "[Resolve]\nLLMNR=no\nMulticastDNS=no\n")
    say("      removing remote login and cloud set-up")
    gone = [p for p in ("cloud-init", "openssh-server", "openssh-sftp-server", "qemu-guest-agent") if I.installed(p)]
    if gone:
        I.run(*apt, "purge", "-y", "-q", *gone, env=env)
    for folder in ("/var/lib/cloud", "/etc/cloud", "/root/.ssh"):
        shutil.rmtree(folder, ignore_errors=True)
    write_network(I)
    for user in pwd.getpwall():
        if 1000 <= user.pw_uid < 60000:
            I.run("userdel", "-r", user.pw_name, check=False)
    I.run("passwd", "-l", "root")
    say("      removing everything that must be unique per device")
    I.run("systemctl", "stop", *I.UNITS, "asterisk", "fail2ban", check=False)
    I.run("ufw", "--force", "reset", check=False)
    for path in glob.glob("/etc/ufw/*.rules.2*"):
        os.remove(path)
    m.update(device=True, firewall=True, lan=[], ufw_rules=[], ufw_enabled_by_us=False)
    I.save_manifest(m)
    units(I)
    for folder in (I.TLS, I.WEB_DIR, I.STATE_DIR, I.BACKUP_DIR, "/var/cache/fusionvoice", "/var/log/journal", "/var/lib/apt/lists", "/tmp", "/var/tmp"):
        if os.path.isdir(folder):
            empty(folder)
    for path in ("/var/lib/asterisk/astdb.sqlite3", "/var/lib/fail2ban/fail2ban.sqlite3", "/var/lib/systemd/random-seed", "/var/lib/dbus/machine-id",
                 "/root/.bash_history", "/var/log/fusionvoice-build.log", "/var/log/fusionvoice-build.log.previous"):
        if os.path.exists(path) and not os.path.islink(path):
            os.remove(path)
    for d, _, files in os.walk("/var/log"):
        for name in files:
            path = os.path.join(d, name)
            if not os.path.islink(path):
                open(path, "w").close()
    with open("/etc/machine-id", "w"):
        pass                                     # an empty file: every device makes its own at first start
    for docdir in ("/usr/share/man", "/usr/share/info"):
        if os.path.isdir(docdir):
            empty(docdir)
    I.run(*apt, "autoremove", "--purge", "-y", "-q", env=env, check=False)
    I.run(*apt, "clean", env=env)
    missing = _missing_libs(_asterisk_ldd(I)) if I.AS.marker() else []
    if missing:
        raise I.Stop("The phone engine lost libraries while sealing: " + ", ".join(missing))
    subprocess.run(["fstrim", "/"], check=False, capture_output=True)
    say("sealed")
