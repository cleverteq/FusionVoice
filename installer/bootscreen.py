"""The FusionVoice boot screen: only the product name is shown while the device starts and stops, and on the login screen.

    install.sh boot-screen on | off | status
Meant for FusionVoice devices, not for a server that does other things too. PCs with the GRUB boot loader only for now (not Raspberry Pi).
Every changed file is kept first; `off` puts everything back. Licence notices stay on the device (/usr/share/fusionvoice/NOTICE).
"""
import json
import os
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
THEME = "/usr/share/plymouth/themes/fusionvoice"
THEME_FILES = ("fusionvoice.plymouth", "fusionvoice.script", "logo.png", "dot.png")
GRUB_DROPIN = "/etc/default/grub.d/zz-fusionvoice.cfg"             # "zz": read after the distribution's own drop-ins
GRUB_LINUX = "/etc/grub.d/10_linux"
INITRAMFS = "/etc/initramfs-tools/conf.d/zz-fusionvoice-splash"
NOTICE = "/usr/share/fusionvoice/NOTICE"
SAVE = "/var/backups/fusionvoice/boot-screen"
STATE = SAVE + "/state.json"
CHANGED_FILES = ("/etc/issue", "/etc/issue.net", "/etc/motd", "/etc/hosts", GRUB_LINUX)
MOTD_SCRIPTS = "/etc/update-motd.d"
DEFAULT_NAMES = ("debian", "ubuntu", "localhost", "raspberrypi")

GRUB_TEXT = """# written by FusionVoice (boot screen). Remove with: fusionvoice boot-screen off
GRUB_DISTRIBUTOR="FusionVoice"
GRUB_TIMEOUT=0
GRUB_TIMEOUT_STYLE=hidden
GRUB_RECORDFAIL_TIMEOUT=0
GRUB_CMDLINE_LINUX_DEFAULT="quiet splash loglevel=3 systemd.show_status=false rd.systemd.show_status=false rd.udev.log_level=3 vt.global_cursor_default=0 plymouth.ignore-serial-consoles"
"""

NOTICE_TEXT = """FusionVoice

This device runs FusionVoice on top of free and open source software, which keeps its own licences and names:
the Linux kernel, the Debian or Ubuntu system, Asterisk (GPLv2), Plymouth and others.

Licence texts:   /usr/share/common-licenses  and  /usr/share/doc/<package>/copyright
Asterisk source: /usr/share/fusionvoice/source (when Asterisk was built on this device)
The source of the other packages is available from the distribution they came from.
"""


class Refused(Exception):
    pass


def run(*args, check=True):
    p = subprocess.run(list(args), capture_output=True, timeout=1800, stdin=subprocess.DEVNULL, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    if check and p.returncode:
        raise Refused(f"command failed: {' '.join(args)}\n{(p.stderr or p.stdout).decode('utf-8', 'replace')[-600:]}")
    return p.stdout.decode("utf-8", "replace").strip()


def read(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
        f.write(text)
    os.chmod(path, mode)


def saved():
    text = read(STATE)
    return json.loads(text) if text else {}


def check_machine():
    if os.geteuid() != 0:
        raise Refused("Run it as root.")
    if os.path.exists("/boot/firmware/config.txt") or not (os.path.exists("/etc/default/grub") and shutil.which("update-grub")):
        raise Refused("The boot screen is only made for PCs with the GRUB boot loader so far (not Raspberry Pi). Nothing was changed.")


def keep(state):
    """copy every file that will be changed, once"""
    os.makedirs(SAVE, mode=0o700, exist_ok=True)
    for path in CHANGED_FILES:
        name = path.strip("/").replace("/", "_")
        if name not in state.setdefault("kept", {}):
            state["kept"][name] = os.path.lexists(path)
            if os.path.lexists(path):
                shutil.copy2(path, os.path.join(SAVE, name), follow_symlinks=False)


def put_back(state):
    for path in CHANGED_FILES:
        name = path.strip("/").replace("/", "_")
        existed = state.get("kept", {}).get(name)
        if existed is None:
            continue
        if os.path.lexists(path):
            os.remove(path)
        if existed:
            shutil.copy2(os.path.join(SAVE, name), path, follow_symlinks=False)


def set_hostname(state):
    """a device still carrying the distribution's name is called fusionvoice; a name somebody chose is kept"""
    now = run("hostnamectl", "hostname", check=False) or read("/etc/hostname").strip()
    if now.split(".")[0] in DEFAULT_NAMES:
        state.setdefault("hostname", now)
        hosts = read("/etc/hosts")
        hosts = "".join(line.replace(now, "fusionvoice") if line.startswith("127.0.1.1") else line for line in hosts.splitlines(True))
        if "127.0.1.1" not in hosts:
            hosts += "127.0.1.1\tfusionvoice\n"
        write("/etc/hosts", hosts)
        run("hostnamectl", "set-hostname", "fusionvoice")


def rebuild():
    run("update-initramfs", "-u", "-k", "all")
    run("update-grub")


def on(port=8443, say=print):
    check_machine()
    state = saved()
    say("      installing the splash screen program")
    # fontconfig and a font: the splash's start-up hook copies them and fails without them (they are only optional packages to apt)
    run("apt-get", "-o", "DPkg::Lock::Timeout=600", "install", "-y", "-q", "--no-install-recommends", "plymouth", "fontconfig", "fonts-dejavu-core")
    keep(state)
    state.setdefault("theme", run("plymouth-set-default-theme", check=False))
    write(STATE, json.dumps(state, indent=1), 0o600)
    try:
        change(state, port, say)
    except Exception as e:
        say("      that did not work: putting everything back")
        off(say=lambda text: None)
        raise Refused(f"The boot screen was not switched on; the previous start-up screens are back.\n{e}")
    say("Boot screen is on. It shows from the next restart. Undo with: fusionvoice boot-screen off")


def change(state, port, say):
    """everything that alters the machine; `on` puts it all back if any step fails"""
    for name in THEME_FILES:
        os.makedirs(THEME, exist_ok=True)
        shutil.copyfile(os.path.join(HERE, "bootscreen", name), os.path.join(THEME, name))
        os.chmod(os.path.join(THEME, name), 0o644)
    write(GRUB_DROPIN, GRUB_TEXT)
    write(INITRAMFS, "# written by FusionVoice: the splash needs the screen early\nFRAMEBUFFER=y\n")
    text = read(GRUB_LINUX)
    if '\nquiet_boot="0"\n' in text:                  # Debian prints "Loading Linux ..." unless this is set
        write(GRUB_LINUX, text.replace('\nquiet_boot="0"\n', '\nquiet_boot="1"\n', 1), 0o755)

    set_hostname(state)
    write("/etc/issue", f"\nFusionVoice\nTo set it up, open  https://\\4:{port}  in a web browser on the same network.\n\n")
    write("/etc/issue.net", "FusionVoice\n")
    write("/etc/motd", f"FusionVoice phone system. Licences and source code: {NOTICE}\n")
    hidden = state.setdefault("motd_scripts", [])
    if os.path.isdir(MOTD_SCRIPTS):
        for name in os.listdir(MOTD_SCRIPTS):             # these print the distribution's name and news at login
            path = os.path.join(MOTD_SCRIPTS, name)
            if os.access(path, os.X_OK):
                os.chmod(path, os.stat(path).st_mode & ~0o111)
                hidden.append(name)
    write(NOTICE, NOTICE_TEXT)
    write(STATE, json.dumps(state, indent=1), 0o600)
    say("      building the start-up files")
    run("plymouth-set-default-theme", "fusionvoice")
    rebuild()


def off(say=print):
    check_machine()
    state = saved()
    if not state:
        say("The boot screen is not on.")
        return
    for path in (GRUB_DROPIN, INITRAMFS):
        if os.path.exists(path):
            os.remove(path)
    put_back(state)
    if state.get("hostname"):
        run("hostnamectl", "set-hostname", state["hostname"])
    for name in state.get("motd_scripts", []):
        path = os.path.join(MOTD_SCRIPTS, name)
        if os.path.exists(path):
            os.chmod(path, os.stat(path).st_mode | 0o111)
    if state.get("theme"):
        run("plymouth-set-default-theme", state["theme"], check=False)
    shutil.rmtree(THEME, ignore_errors=True)
    rebuild()
    shutil.rmtree(SAVE, ignore_errors=True)
    say("Boot screen is off; the previous start-up screens are back.")


def status(say=print):
    say("boot screen: " + ("on" if os.path.exists(GRUB_DROPIN) else "off"))
