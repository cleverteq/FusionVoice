"""FusionVoice installer. Standard library only; run it through install.sh.

  preview     show everything `apply` would do; changes nothing
  apply       install or update; safe to run again (accounts and phone settings are kept)
  doctor      check that everything works
  status      one screen: versions, services, address
  setup-link  a new one-time link to create the first administrator
  user        list | reset-password NAME | reset-2fa NAME
  update      status | check | install | set-url URL | auto on|off   (signed releases only)
  backup      create [--to FOLDER] | restore FILE    (encrypted with a passphrase you type)
  boot-screen on | off | status: only the FusionVoice name while the device starts (for devices; PCs with GRUB so far)
  undo        remove FusionVoice and put Asterisk's own files back (--purge also deletes accounts, settings and certificates)
"""
import argparse
import getpass
import grp
import ipaddress
import json
import os
import pwd
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                     # python -I leaves the script's own folder out
import asterisk_source as AS                 # noqa: E402
import bootscreen                             # noqa: E402
import device                                 # noqa: E402
import updates                                # noqa: E402

SOURCE = next((p for p in (os.path.join(HERE, "..", "engine"), os.path.join(HERE, "..")) if os.path.isdir(os.path.join(p, "fusionvoice"))), None)

SUPPORTED = {"debian": ("13",), "ubuntu": ("24.04", "26.04")}
ARCHES = ("amd64", "arm64")
COMMON_PACKAGES = ["asterisk-core-sounds-en", "asterisk-core-sounds-en-gsm", "asterisk-moh-opsound-gsm", "python3", "openssl", "ca-certificates", "curl",
                   "iproute2", "sudo", "ufw", "fail2ban", "python3-systemd", "nftables", "logrotate", "unattended-upgrades", "tcpdump", "sox"]
DISTRO_ASTERISK = ["asterisk", "asterisk-modules", "asterisk-config"]
ASTERISK_ROTATE = "/etc/logrotate.d/fusionvoice-asterisk"
CODE = "/opt/fusionvoice"
ETC = "/etc/fusionvoice"
TLS = ETC + "/tls"
STATE_DIR = "/var/lib/fusionvoice"
WEB_DIR = "/var/lib/fusionvoice-web"
MANIFEST_DIR = "/var/lib/fusionvoice-installer"
MANIFEST = MANIFEST_DIR + "/manifest.json"
BACKUP_DIR = "/var/backups/fusionvoice"
WEB_USER, GROUP = "fusionvoice-web", "fusionvoice"
UNITS = ("fusionvoice-helper.service", "fusionvoice-web.service")
JAIL = "/etc/fail2ban/jail.d/fusionvoice.conf"
ROTATE = "/etc/logrotate.d/fusionvoice"
UPGRADES = "/etc/apt/apt.conf.d/20auto-upgrades"
WRAPPER = "/usr/local/sbin/fusionvoice"
SOCKET = "/run/fusionvoice/helper.sock"
SPOOL = "/var/spool/asterisk/voicemail"
TRANSFER = "/var/lib/fusionvoice-transfer"        # backup parts pass between the helper and the web service here, for a moment
CDR_DIR = "/var/log/asterisk/cdr-csv"
UPDATE_UNITS = ("fusionvoice-update.service", "fusionvoice-update.path", "fusionvoice-update-auto.service", "fusionvoice-update.timer")

SANDBOX = """NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
LockPersonality=yes
"""


class Stop(Exception):
    pass


def say(text=""):
    print(text, flush=True)


def run(*args, check=True, timeout=900, env=None):
    p = subprocess.run(list(args), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})})
    if check and p.returncode:
        raise Stop(f"command failed: {' '.join(args)}\n{(p.stderr or p.stdout).decode('utf-8', 'replace')[-800:]}")
    return p.returncode, p.stdout.decode("utf-8", "replace")


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def write(path, text, mode=0o644, owner="root", group="root"):
    """only when the content differs; -> True when something changed"""
    changed = read(path) != text or not os.path.exists(path)
    if changed:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    os.chmod(path, mode)
    shutil.chown(path, owner, group)
    return changed


def folder(path, mode, owner="root", group="root"):
    """some of these folders sit inside folders of the phone engine: the owner and mode are never set through a link"""
    os.makedirs(path, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Stop(f"{path} is a link or not a folder. Remove it and run this again.")
    try:
        os.fchmod(fd, mode)
        os.fchown(fd, pwd.getpwnam(owner).pw_uid, grp.getgrnam(group).gr_gid)
    finally:
        os.close(fd)


def manifest():
    try:
        return json.loads(read(MANIFEST) or "{}")
    except ValueError:
        raise Stop(f"{MANIFEST} is damaged. Restore it or remove it by hand.")


def save_manifest(m):
    folder(MANIFEST_DIR, 0o700)
    write(MANIFEST, json.dumps(m, indent=1) + "\n", 0o600)


# ---------------------------------------------------------------- what is this machine
def os_release():
    d = dict(x.split("=", 1) for x in read("/etc/os-release").splitlines() if "=" in x)
    return d.get("ID", "?").strip('"'), d.get("VERSION_ID", "?").strip('"')


def installed(package):
    code, out = run("dpkg-query", "-W", "-f=${Status}", package, check=False)
    return code == 0 and "install ok installed" in out


def from_source():
    """Debian ships no Asterisk package: it is built from the official source there"""
    return os_release()[0] == "debian"


def packages():
    if not from_source():
        return DISTRO_ASTERISK + COMMON_PACKAGES
    want = list(COMMON_PACKAGES)
    if AS.needed():
        want += AS.BUILD_PACKAGES
    if not (installed("chrony") or installed("ntpsec")):
        want.append("systemd-timesyncd")              # two-factor codes need the right time
    return want


def phone_ports():
    """(SIP port, first audio port, last audio port) as set on the web page; the defaults before anything is set"""
    try:
        s = json.loads(read(STATE_DIR + "/state.json") or "{}").get("settings", {})
    except (ValueError, AttributeError):
        s = {}

    def number(key, default):
        v = s.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and 1024 <= v <= 65535 else default

    return number("sip_port", 5060), number("rtp_start", 10000), number("rtp_end", 20000)


def lan_networks():
    """the private networks this machine is directly on (through the interface of the default route)"""
    _, out = run("ip", "-j", "route", "show", "default", check=False)
    dev = (json.loads(out or "[]") or [{}])[0].get("dev")
    if not dev:
        return []
    _, out = run("ip", "-j", "-4", "addr", "show", "dev", dev)
    nets = []
    for a in json.loads(out)[0].get("addr_info", []):
        net = ipaddress.ip_network(f"{a['local']}/{a['prefixlen']}", strict=False)
        if net.is_private:
            nets.append(str(net))
    return nets


def addresses():
    _, out = run("hostname", "-I", check=False)
    return [x for x in out.split() if ":" not in x]


def listeners():
    """[(protocol, address, port, process)] of everything that listens on the network (not loopback)"""
    _, out = run("ss", "-lntupH", check=False)
    rows = []
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        address, _, port = f[4].rpartition(":")
        if address.startswith("127.") or address == "[::1]" or not port.isdigit():
            continue
        m = re.search(r'users:\(\("([^"]+)"', line)
        rows.append((f[0], address, int(port), m.group(1) if m else "?"))
    return rows


def ssh_ports():
    """the ports to keep open for remote login; none when no SSH server is installed (it stays closed)"""
    if not installed("openssh-server"):
        return []
    ports = {p for _, _, p, proc in listeners() if proc in ("sshd", "systemd") and p in (22, 2222)}
    for m in re.finditer(r"(?mi)^\s*Port\s+(\d+)", read("/etc/ssh/sshd_config")):
        ports.add(int(m.group(1)))
    return sorted(ports or {22})


# ---------------------------------------------------------------- checks before anything changes
def preflight(a, m):
    problems, notes = [], []
    if os.geteuid() != 0:
        problems.append("Run it as root:  sudo ./install.sh ...")
    if SOURCE is None:
        problems.append("The FusionVoice code folder was not found next to the installer.")
    ident, version = os_release()
    if version not in SUPPORTED.get(ident, ()):
        (notes if a.unsupported else problems).append(f"{ident} {version} is not a tested system (tested: Debian 13, Ubuntu 24.04 and 26.04).")
    _, arch = run("dpkg", "--print-architecture")
    if arch.strip() not in ARCHES:
        problems.append(f"Processor type {arch.strip()} is not supported (amd64 or arm64).")
    if not os.path.isdir("/run/systemd/system"):
        problems.append("systemd is not running on this machine.")
    need = 4 if from_source() and AS.needed() else 2
    if shutil.disk_usage("/").free < need * 1024 ** 3:
        problems.append(f"Less than {need} GB of free disk space.")
    if not m and os.path.exists(AS.BINARY) and not AS.marker() and not a.existing_asterisk:
        problems.append("Asterisk is already installed here. FusionVoice takes over its configuration (the original files are kept).\n"
                        "    If that is what you want, add  --existing-asterisk")
    ours = {"asterisk"} if os.path.exists(AS.BINARY) else set()
    for proto, address, port, proc in listeners():
        if port == 5060 and proto == "udp" and proc not in ours:
            problems.append("UDP port 5060 is already used by another program.")
            break
    if not m and any(p == a.port and proto == "tcp" for proto, _, p, _ in listeners()):
        problems.append(f"TCP port {a.port} is already used. Choose another with --port.")
    for value in a.lan + a.provider:
        try:
            ipaddress.ip_network(value, strict=False)
        except ValueError:
            problems.append(f"'{value}' is not a network (example: 192.168.1.0/24).")
    if not a.no_firewall and not (a.lan or m.get("lan") or lan_networks()):
        problems.append("Your local network could not be found. Give it with  --lan 192.168.1.0/24")
    if a.with_jio:
        problems.append("The Jio bridge is not part of this installer yet. Run it without --with-jio.")
    return problems, notes


def plan(a, m):
    missing = [p for p in packages() if not installed(p)]
    lan = a.lan or m.get("lan") or lan_networks()
    say("FusionVoice installer: what `apply` would do\n")
    say(f"  system          {' '.join(os_release())}, {run('dpkg', '--print-architecture')[1].strip()}")
    say(f"  packages        {'install ' + str(len(missing)) + ': ' + ' '.join(missing) if missing else 'all present'}")
    if from_source():
        say(f"  phone engine    {'build Asterisk ' + AS.VERSION + ' from its official source (checksum pinned); no automatic updates for it' if AS.needed() else 'Asterisk is already here'}")
    say(f"  users           {WEB_USER} (no login), group {GROUP}; 'asterisk' joins the group")
    say(f"  folders         {CODE}, {ETC}, {STATE_DIR}, {WEB_DIR}")
    say("  Asterisk        one include line in pjsip.conf and extensions.conf, unused modules off, audio port range; originals kept")
    say(f"  certificates    a local certificate authority and the web page's certificate in {TLS}")
    say(f"  services        {', '.join(UNITS)} (start at boot)")
    say(f"  web page        https://{(addresses() or ['<address>'])[0]}:{a.port}")
    if a.no_firewall:
        say("  firewall        NOT touched (--no-firewall): make sure this machine is not reachable from the internet")
    else:
        say(f"  firewall        allow from {', '.join(lan)}: web {a.port}/tcp, SIP 5060/udp, audio 10000-20000/udp; keep SSH ({', '.join(map(str, ssh_ports())) or 'no SSH server here'})")
        if a.provider:
            say(f"                  allow SIP and audio from your providers: {', '.join(a.provider)}")
        if "Status: active" not in run("ufw", "status", check=False)[1] if shutil.which("ufw") else True:
            blocked = sorted({f"{port}/{proto} ({proc})" for proto, _, port, proc in listeners() if proc != "asterisk" and port not in ssh_ports() and port != a.port})
            say("                  the firewall will be switched ON; other programs listening now would no longer be reachable from the network:")
            say("                  " + (", ".join(blocked) if blocked else "none"))
    say("  blocking        fail2ban blocks an address after repeated wrong SIP passwords")
    say("  updates         automatic security updates switched on")


# ---------------------------------------------------------------- apply
def step(n, text):
    say(f"[{n:>2}] {text}")


def apt_install(m):
    missing = [p for p in packages() if not installed(p)]
    if not missing:
        return
    env = {"DEBIAN_FRONTEND": "noninteractive"}
    wait_lock = ["-o", "DPkg::Lock::Timeout=600"]          # a new machine is often busy with its own updates
    run("apt-get", *wait_lock, "update", "-q", env=env)
    run("apt-get", *wait_lock, "install", "-y", "-q", "--no-install-recommends", *missing, env=env, timeout=1800)
    m["packages_added"] = sorted(set(m.get("packages_added", []) + missing))


def accounts(m):
    try:
        pwd.getpwnam("asterisk")          # a distribution package makes this account itself
    except KeyError:
        run("useradd", "--system", "--user-group", "--home-dir", "/var/lib/asterisk", "--no-create-home", "--shell", "/usr/sbin/nologin", "asterisk")
    if run("getent", "group", GROUP, check=False)[0]:
        run("groupadd", "--system", GROUP)
        m["group_added"] = True
    try:
        pwd.getpwnam(WEB_USER)
    except KeyError:
        run("useradd", "--system", "--no-create-home", "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin", "-g", GROUP, WEB_USER)
        m["user_added"] = True
    run("usermod", "-aG", GROUP, "asterisk")


def tree(path):
    out = {}
    for d, dirs, files in os.walk(path):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for name in files:
            if not name.endswith(".pyc"):
                full = os.path.join(d, name)
                with open(full, "rb") as f:
                    out[os.path.relpath(full, path)] = f.read()
    return out


def install_code():
    """-> True when the installed code changed"""
    folder(CODE, 0o755)
    changed = False
    for source, target in ((os.path.join(SOURCE, "fusionvoice"), CODE + "/fusionvoice"), (HERE, CODE + "/installer")):
        if os.path.abspath(source) == os.path.abspath(target):
            continue                                     # running from the installed copy
        if tree(source) != tree(target):
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            changed = True
    for d, dirs, files in os.walk(CODE):
        os.chmod(d, 0o755)
        for name in files:
            os.chmod(os.path.join(d, name), 0o755 if name.endswith(".sh") else 0o644)
    changed |= write(CODE + "/fv.py", "import os\nimport runpy\nimport sys\n\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                     "module = sys.argv.pop(1)\nrunpy.run_module('fusionvoice.' + module, run_name='__main__')\n")
    write(WRAPPER, f"#!/bin/sh\nexec python3 -B -I {CODE}/installer/installer.py \"$@\"\n", 0o755)
    return changed


def backup_asterisk(m):
    if not m.get("asterisk_backup"):
        target = os.path.join(BACKUP_DIR, "asterisk-before-" + time.strftime("%Y%m%d-%H%M%S"))
        folder(BACKUP_DIR, 0o700)
        shutil.copytree("/etc/asterisk", target, symlinks=True)
        m["asterisk_backup"] = target


def asterisk_from_source(a):
    """build when needed, then configuration, sound links, service and log rotation"""
    if AS.needed():
        try:
            AS.build(a.asterisk_tarball, say)
        except AS.BuildError as e:
            raise Stop(str(e))
    if not AS.marker():
        return False                       # somebody else's Asterisk: leave it as it is
    AS.settle()
    write(ASTERISK_ROTATE, """# written by the FusionVoice installer
/var/log/asterisk/messages.log /var/log/asterisk/queue_log /var/log/asterisk/cdr-csv/Master.csv {
    su asterisk asterisk
    weekly
    maxsize 20M
    rotate 8
    compress
    missingok
    notifempty
    create 0640 asterisk asterisk
    sharedscripts
    postrotate
        /usr/sbin/asterisk -rx 'logger reload' >/dev/null 2>&1 || true
    endscript
}
""")
    changed = write(AS.UNIT_PATH, AS.UNIT)
    run("systemctl", "daemon-reload")
    return changed


def wire_asterisk():
    """put the settings into Asterisk's folder AS the phone engine's account: that account owns the folder, so as root a link
    placed there could reach any file; as itself it reaches nothing new. -> the files that changed"""
    uid, gid = pwd.getpwnam("asterisk").pw_uid, grp.getgrnam("asterisk").gr_gid
    os.makedirs("/etc/asterisk", exist_ok=True)
    for name in ("", "pjsip.conf", "extensions.conf", "modules.conf", "rtp.conf", "voicemail.conf", "queues.conf", "confbridge.conf"):
        path = os.path.join("/etc/asterisk", name).rstrip("/")
        if os.path.lexists(path):
            os.chown(path, uid, gid, follow_symlinks=False)      # the engine's account has to be able to read and replace them
    _, out = run("runuser", "-u", "asterisk", "--", "/usr/bin/python3", "-B", "-I", f"{CODE}/fv.py", "wiring",
                 STATE_DIR + "/state.json", "--owner", "asterisk")           # the saved settings are kept
    done = out.strip().rsplit("changed:", 1)[-1].strip()
    return [] if done in ("", "nothing") else done.split(", ")


def engine_key():
    """the phone engine's own copy of the certificate key, for encrypted calls; -> True when it changed"""
    key = read(TLS + "/server.key")
    return bool(key) and write(TLS + "/asterisk.key", key, 0o400, "asterisk", "asterisk")


def certificates(m):
    folder(ETC, 0o755)
    folder(TLS, 0o755)
    ca_key, ca, key, crt = (f"{TLS}/{n}" for n in ("ca.key", "ca.crt", "server.key", "server.crt"))
    host = socket.gethostname().split(".")[0]
    names = [f"DNS:{host}", f"DNS:{host}.local", "DNS:localhost", "IP:127.0.0.1"] + [f"IP:{a}" for a in addresses()]
    if not (os.path.exists(ca) and os.path.exists(ca_key)):
        run("openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650", "-subj", f"/CN=FusionVoice CA {host}",
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0", "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", ca_key, "-out", ca)
        os.chmod(ca_key, 0o600)
    have = run("openssl", "x509", "-in", crt, "-noout", "-ext", "subjectAltName", check=False)[1] if os.path.exists(crt) else ""
    wanted = [n.replace("IP:", "IP Address:") for n in names]
    expiring = os.path.exists(crt) and run("openssl", "x509", "-in", crt, "-noout", "-checkend", str(30 * 86400), check=False)[0] != 0
    if all(w in have for w in wanted) and not expiring:
        return engine_key()
    ext = TLS + "/server.ext"
    write(ext, "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
               "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\nsubjectAltName=" + ",".join(names) + "\n")
    run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={host}", "-keyout", key, "-out", TLS + "/server.csr")
    run("openssl", "x509", "-req", "-in", TLS + "/server.csr", "-CA", ca, "-CAkey", ca_key, "-CAcreateserial", "-days", "825", "-extfile", ext, "-out", crt)
    os.remove(TLS + "/server.csr")
    os.chmod(key, 0o400)
    shutil.chown(key, WEB_USER)
    os.chmod(crt, 0o644)
    os.chmod(ca, 0o644)
    engine_key()
    return True


def units(port):
    helper = f"""[Unit]
Description=FusionVoice control helper
After=asterisk.service
Wants=asterisk.service

[Service]
User=asterisk
Group=asterisk
SupplementaryGroups={GROUP}
ExecStart=/usr/bin/python3 -B -I {CODE}/fv.py server --group {GROUP}
RuntimeDirectory=fusionvoice
Restart=on-failure
RestartSec=3
{SANDBOX}RestrictAddressFamilies=AF_UNIX
ReadWritePaths=/etc/asterisk/fusionvoice {STATE_DIR} {SPOOL} {TRANSFER} {CDR_DIR} -/run/asterisk

[Install]
WantedBy=multi-user.target
"""
    web = f"""[Unit]
Description=FusionVoice web page
After=network-online.target fusionvoice-helper.service
Wants=network-online.target fusionvoice-helper.service

[Service]
User={WEB_USER}
Group={GROUP}
ExecStart=/usr/bin/python3 -B -I {CODE}/fv.py web --data {WEB_DIR} --socket {SOCKET} --cert {TLS}/server.crt --key {TLS}/server.key --listen 0.0.0.0:{port}
Restart=on-failure
RestartSec=3
{SANDBOX}RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
ReadWritePaths={WEB_DIR} {TRANSFER}

[Install]
WantedBy=multi-user.target
"""
    a = write("/etc/systemd/system/" + UNITS[0], helper)
    b = write("/etc/systemd/system/" + UNITS[1], web)
    return a or b


def update_units():
    """the keys this device trusts, and the root service that installs signed updates (asked by the web page or by the nightly timer)"""
    shipped = os.path.join(HERE, "update-keys")
    names = [n for n in (os.listdir(shipped) if os.path.isdir(shipped) else []) if n.endswith(".pub.pem")]
    if names:                                     # a release may bring a new key and retire an old one; a release without keys changes nothing
        folder(updates.KEYS, 0o755)
        for old in set(os.listdir(updates.KEYS)) - set(names):
            os.remove(os.path.join(updates.KEYS, old))
        for n in names:
            write(os.path.join(updates.KEYS, n), read(os.path.join(shipped, n)))
    folder(updates.WORK, 0o755)
    run_it = f"ExecStart=/usr/bin/python3 -B -I {CODE}/installer/updates.py"
    texts = (
        f"[Unit]\nDescription=FusionVoice update (asked from the web page)\n\n[Service]\nType=oneshot\n{run_it} service\n",
        f"[Unit]\nDescription=FusionVoice update request\n\n[Path]\nPathExists={updates.REQUEST}\nUnit={UPDATE_UNITS[0]}\n\n[Install]\nWantedBy=multi-user.target\n",
        f"[Unit]\nDescription=FusionVoice automatic update\nAfter=network-online.target\nWants=network-online.target\n\n[Service]\nType=oneshot\n{run_it} auto\n",
        f"[Unit]\nDescription=FusionVoice update timer\n\n[Timer]\nOnBootSec=3min\nOnCalendar=*-*-* 03:30\nRandomizedDelaySec=45min\nUnit={UPDATE_UNITS[2]}\n\n[Install]\nWantedBy=timers.target\n",
    )
    for name, text in zip(UPDATE_UNITS, texts):
        write("/etc/systemd/system/" + name, text)
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", UPDATE_UNITS[1], UPDATE_UNITS[3])
    now = updates.read_json(updates.WORK + "/status.json", {})
    updates.set_status(now.get("state", "idle"), now.get("message", ""))


def encrypted_only():
    try:
        return json.loads(read(STATE_DIR + "/state.json") or "{}")["settings"]["encrypt_all"] is True
    except (ValueError, KeyError, TypeError):
        return False


def web_providers():
    """provider addresses set on the web page; checked again here, because this runs as root"""
    try:
        nets = json.loads(read(STATE_DIR + "/state.json") or "{}")["settings"]["provider_nets"]
    except (ValueError, KeyError, TypeError):
        return []
    sys.path.insert(0, CODE)
    from fusionvoice.rules import provider_net
    return [n for n in nets if provider_net(n)][:20] if isinstance(nets, list) else []


def firewall(m, lan, providers, port, phones=None):
    """allow only what is needed, from the local networks; never close SSH; remember what was added"""
    if "Status: active" not in run("ufw", "status")[1]:
        for p in ssh_ports():
            run("ufw", "allow", f"{p}/tcp", "comment", "fusionvoice-ssh")
        m["ufw_enabled_by_us"] = True
    sip, first, last = phones or phone_ports()
    rules = []
    only_tls = encrypted_only()                 # then the unencrypted port stays closed to the local network
    for net in lan:
        rules += [[net, str(port), "tcp"], [net, "5061", "tcp"], [net, f"{first}:{last}", "udp"]] + ([] if only_tls else [[net, str(sip), "udp"]])
    for net in dict.fromkeys([*providers, *web_providers()]):
        rules += [[net, str(sip), "udp"], [net, "5061", "tcp"], [net, f"{first}:{last}", "udp"]]
    for old in [r for r in m.get("ufw_rules", []) if r not in rules]:
        run("ufw", "delete", "allow", "from", old[0], "to", "any", "port", old[1], "proto", old[2], check=False)
    for net, p, proto in rules:
        run("ufw", "allow", "from", net, "to", "any", "port", p, "proto", proto, "comment", "fusionvoice")
    m["ufw_rules"] = rules
    run("ufw", "--force", "enable")


def blocking():
    jail = """# written by the FusionVoice installer: block an address after repeated wrong SIP passwords
[asterisk]
enabled = true
backend = auto
logpath = /var/log/asterisk/messages.log
port = @SIP@
protocol = udp
maxretry = 10
findtime = 600
bantime = 3600
"""
    jail = jail.replace("@SIP@", str(phone_ports()[0]))
    rotate = f"""# written by the FusionVoice installer
{WEB_DIR}/audit.jsonl {{
    su {WEB_USER} {GROUP}
    size 5M
    rotate 8
    compress
    missingok
    notifempty
    copytruncate
}}
"""
    changed = write(JAIL, jail)
    write(ROTATE, rotate)
    if not read(UPGRADES):
        write(UPGRADES, 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n')
    run("systemctl", "enable", "--now", "unattended-upgrades", check=False)
    run("systemctl", "enable", "fail2ban")
    for _ in range(20):                                        # the jail needs the log file to exist
        if os.path.exists("/var/log/asterisk/messages.log"):
            break
        time.sleep(1)
    run("systemctl", "restart" if changed else "start", "fail2ban")


def passphrase_for(a, again):
    if a.passphrase_file:
        return read(a.passphrase_file).rstrip("\n")
    first = getpass.getpass("Backup passphrase (at least 10 characters): ")
    if again and getpass.getpass("The same passphrase again: ") != first:
        raise Stop("The two passphrases are not the same.")
    return first


def backup_command(a):
    action = (a.rest or [""])[0]
    admin = ["runuser", "-u", WEB_USER, "--", "/usr/bin/python3", "-B", "-I", f"{CODE}/fv.py", "admin", "--data", WEB_DIR]
    if action == "create":
        secret = passphrase_for(a, again=True)
        folder_ = a.to or BACKUP_DIR
        os.makedirs(folder_, exist_ok=True)
        path = os.path.join(folder_, "fusionvoice-backup-" + time.strftime("%Y%m%d-%H%M%S") + ".fvbk")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            p = subprocess.run(admin + ["backup"], stdout=out, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=3600,
                               env={**os.environ, "FV_PASSPHRASE": secret})
        if p.returncode:
            os.remove(path)
            raise Stop(p.stderr.decode("utf-8", "replace").strip() or "The backup failed.")
        say(f"Backup written: {path}\nKeep the passphrase: without it the backup cannot be restored.")
    elif action == "restore" and len(a.rest) == 2:
        secret = passphrase_for(a, again=False)
        with open(a.rest[1], "rb") as source:
            p = subprocess.run(admin + ["restore"], stdin=source, capture_output=True, timeout=3600, env={**os.environ, "FV_PASSPHRASE": secret})
        if p.returncode:
            raise Stop(p.stderr.decode("utf-8", "replace").strip() or "The restore failed.")
        run("systemctl", "restart", UNITS[1])                 # ends every web session: the accounts have changed
        say(p.stdout.decode("utf-8", "replace").strip() + "\nRestored. Log in with the accounts from the backup.")
    else:
        raise Stop("Use:  backup create [--to FOLDER]   or   backup restore FILE")


def sync_network():
    """the firewall and the wrong-password blocking follow the ports set on the web page"""
    m = manifest()
    if not m or m.get("removed"):
        return
    if m.get("firewall"):
        firewall(m, m.get("lan", []), m.get("providers", []), m["port"])
        save_manifest(m)
    blocking()


def wait(check, seconds=40):
    for _ in range(seconds):
        if check():
            return True
        time.sleep(1)
    return False


def as_web_user(*args):
    return run("runuser", "-u", WEB_USER, "--", "/usr/bin/python3", "-B", "-I", f"{CODE}/fv.py", "admin", "--data", WEB_DIR, *args, check=False)


def setup_link(port):
    address = (addresses() or ["127.0.0.1"])[0]
    code, out = as_web_user("setup-link", "--url", f"https://{address}:{port}")
    return out.strip() if code == 0 else ""


def apply(a):
    m = manifest()
    problems, notes = preflight(a, m)
    for n in notes:
        say("note: " + n)
    if problems:
        raise Stop("Nothing was changed. Please fix:\n  - " + "\n  - ".join(problems))
    port = a.port
    lan = a.lan or m.get("lan") or lan_networks()
    providers = a.provider or m.get("providers", [])
    m.setdefault("asterisk_was_installed", os.path.exists(AS.BINARY) and not AS.marker())
    m.pop("removed", None)
    m.update(port=port, lan=lan, providers=providers, firewall=not a.no_firewall)
    save_manifest(m)
    step(1, "packages")
    apt_install(m)
    save_manifest(m)
    step(2, "users and folders")
    accounts(m)
    folder(STATE_DIR, 0o700, "asterisk", "asterisk")
    folder(WEB_DIR, 0o700, WEB_USER, GROUP)
    folder(SPOOL, 0o750, "asterisk", "asterisk")
    folder(TRANSFER, 0o2770, "asterisk", GROUP)
    folder(CDR_DIR, 0o755, "asterisk", "asterisk")
    step(3, "program files")
    code_changed = install_code()
    step(4, "Asterisk")
    engine_changed = asterisk_from_source(a) if from_source() else False
    backup_asterisk(m)
    save_manifest(m)
    run("systemctl", "enable", "asterisk")
    asterisk_changed = wire_asterisk()
    step(5, "certificates")
    cert_changed = certificates(m)
    if cert_changed:
        asterisk_changed = wire_asterisk() or asterisk_changed     # the settings for encrypted calls need the certificate
        engine_changed = True
    step(6, "services")
    units_changed = units(port)
    run("systemctl", "daemon-reload")
    groups_new = m.pop("group_added", False) or not m.get("asterisk_restarted")
    if asterisk_changed or groups_new or engine_changed:
        run("systemctl", "restart", "asterisk")
        m["asterisk_restarted"] = True
    else:
        run("systemctl", "start", "asterisk")
    run("systemctl", "enable", *UNITS)
    for unit in UNITS:
        run("systemctl", "restart" if (code_changed or units_changed or cert_changed or asterisk_changed or groups_new) else "start", unit)
    update_units()
    if m.get("device"):
        device.units(sys.modules[__name__])
    save_manifest(m)
    step(7, "firewall" if not a.no_firewall else "firewall: skipped (--no-firewall)")
    if not a.no_firewall:
        firewall(m, lan, providers, port)
        save_manifest(m)
    step(8, "blocking of wrong passwords and automatic updates")
    blocking()
    step(9, "waiting for the services")
    sip = phone_ports()[0]
    if not wait(lambda: os.path.exists(SOCKET) and web_answers(port) and sip_answers(sip)):
        raise Stop("The phone engine or web page did not come up. Look at:  journalctl -u asterisk -u fusionvoice-web -u fusionvoice-helper -n 40")
    step(10, "checks")
    ok = doctor(port)
    say()
    if not ok and not os.environ.get("FUSIONVOICE_UPDATE"):        # an update judges the checks itself: only newly failing ones count
        raise Stop("Installed, but a check failed (see above).")
    link = "" if os.environ.get("FUSIONVOICE_UPDATE") else setup_link(port)     # a link is a secret: never into an update's log
    if link:
        say(link)
        say(f"\nTo avoid the browser warning, add this certificate authority to your devices: {TLS}/ca.crt")
    else:
        say(f"Updated. The web page is at https://{(addresses() or ['127.0.0.1'])[0]}:{port}")


# ---------------------------------------------------------------- checks
def web_get(port):
    context = ssl.create_default_context(cafile=TLS + "/ca.crt")
    with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/me", context=context, timeout=10) as r:
        return json.loads(r.read())


def web_answers(port):
    try:
        return bool(web_get(port).get("ok"))
    except (OSError, ValueError):
        return False


def tls_answers(port=5061):
    try:
        context = ssl.create_default_context(cafile=TLS + "/ca.crt")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, context.wrap_socket(raw, server_hostname="127.0.0.1"):
            return True
    except (OSError, ssl.SSLError, ValueError):
        return False


def sip_answers(port=5060):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    try:
        s.connect(("127.0.0.1", port))
        me = f"127.0.0.1:{s.getsockname()[1]}"
        nonce = time.time_ns()
        s.send((f"OPTIONS sip:127.0.0.1 SIP/2.0\r\nVia: SIP/2.0/UDP {me};branch=z9hG4bKdoc{nonce};rport\r\nMax-Forwards: 70\r\nFrom: <sip:doctor@{me}>;tag={nonce}\r\n"
                f"To: <sip:127.0.0.1>\r\nCall-ID: doctor-{nonce}\r\nCSeq: 1 OPTIONS\r\nContent-Length: 0\r\n\r\n").encode())
        return s.recv(4096).startswith(b"SIP/2.0 ")
    except OSError:
        return False
    finally:
        s.close()


def helper_status():
    code, out = run("runuser", "-u", WEB_USER, "--", "/usr/bin/python3", "-B", "-I", "-c",
                    f"import sys, json; sys.path.insert(0, '{CODE}'); from fusionvoice.web import HelperClient; print(json.dumps(HelperClient('{SOCKET}')({{'op': 'status'}})))",
                    check=False)
    try:
        return json.loads(out)
    except ValueError:
        return {"ok": False}


def doctor(port=None):
    m = manifest()
    if not m:
        raise Stop("FusionVoice is not installed here.")
    if m.get("removed"):
        raise Stop("FusionVoice was removed from this machine (accounts and settings are kept). Run apply to bring it back.")
    port = port or m["port"]
    results = []

    def check(name, ok, fix="", warning=False):
        results.append(ok or warning)
        say(f"  {'ok  ' if ok else ('warn' if warning else 'FAIL')}  {name}" + ("" if ok else f"  -> {fix}"))

    missing = [p for p in packages() if not installed(p)]
    check("all packages installed", not missing, "run apply again; missing: " + " ".join(missing))
    for unit in ("asterisk.service", *UNITS, "fail2ban.service"):
        active = run("systemctl", "is-active", unit, check=False)[1].strip() == "active"
        enabled = run("systemctl", "is-enabled", unit, check=False)[1].strip() in ("enabled", "alias", "generated")
        check(f"{unit} runs and starts at boot", active and enabled, f"journalctl -u {unit} -n 40")
    version = run("asterisk", "-rx", "core show version", check=False)[1]
    check("Asterisk answers", version.startswith("Asterisk "), "journalctl -u asterisk -n 40")
    if from_source() and AS.marker():
        check(f"Asterisk is version {AS.VERSION}", version.startswith(f"Asterisk {AS.VERSION} "), "run apply again")
    check("the spoken prompts are there", any(os.path.exists(f"{p}/sounds/en/vm-intro.gsm") for p in ("/var/lib/asterisk", "/usr/share/asterisk")), "run apply again")
    sip = phone_ports()[0]
    check("encrypted phones can connect (TLS)", tls_answers(), "is the certificate there? Restart the phone engine under Settings", warning=True)
    check("the SIP port answers", sip_answers(sip), f"is another program on UDP {sip}? After changing the port, restart the phone engine under Settings")
    status = helper_status()
    check("the web page's account can reach the helper", bool(status.get("ok")), "journalctl -u fusionvoice-helper -n 40")
    check("Asterisk has loaded the settings", status.get("problems") == [], "open the web page, Settings, Reload: " + str(status.get("problems"))[:200])
    check("the web page answers with a valid certificate", web_answers(port), "journalctl -u fusionvoice-web -n 40")
    for path, user in ((STATE_DIR, WEB_USER), ("/etc/asterisk/fusionvoice/pjsip.conf", WEB_USER), (TLS + "/ca.key", WEB_USER), (TLS + "/server.key", "asterisk")):
        check(f"'{user}' cannot read {path}", run("runuser", "-u", user, "--", "test", "-r", path, check=False)[0] != 0, "run apply again")
    if m.get("firewall"):
        rules = run("ufw", "status", check=False)[1]
        check("the firewall is on and allows the web page from your network", "Status: active" in rules and all(r[0] in rules for r in m.get("ufw_rules", [])), "run apply again")
    else:
        check("the firewall is managed by FusionVoice", False, "installed with --no-firewall", warning=True)
    watching = run("systemctl", "is-active", UPDATE_UNITS[1], check=False)[1].strip() == "active"
    check("the update service is waiting for requests", watching, "run apply again")
    check("updates have a key and an address", bool(updates.keys() and updates.config()["url"]), "fusionvoice update set-url https://...", warning=True)
    if m.get("device"):
        for unit in device.UNITS:
            check(f"{unit} is running", run("systemctl", "is-active", unit, check=False)[1].strip() == "active", f"journalctl -u {unit} -n 40")
        check("no remote login is installed", not installed("openssh-server"), "apt-get purge openssh-server", warning=True)
    check("wrong-password blocking is active", "asterisk" in run("fail2ban-client", "status", check=False)[1], "systemctl restart fail2ban")
    synced = run("timedatectl", "show", "-p", "NTPSynchronized", "--value", check=False)[1].strip() == "yes"
    check("the clock is synchronised (two-factor codes need it)", synced, "timedatectl status", warning=True)
    say(f"  {sum(results)}/{len(results)} checks passed or are only warnings")
    return all(results)


def status(a):
    m = manifest()
    if not m or m.get("removed"):
        say("FusionVoice is not installed here." + (" Accounts and settings are kept." if m else ""))
        return
    say(f"address   https://{(addresses() or ['?'])[0]}:{m['port']}")
    say("engine    " + run("asterisk", "-V", check=False)[1].strip())
    for unit in ("asterisk.service", *UNITS, "fail2ban.service"):
        say(f"{unit:28} {run('systemctl', 'is-active', unit, check=False)[1].strip()}")
    say("accounts  " + (as_web_user("list")[1].strip().replace("\n", "\n          ") or "none yet (install.sh setup-link)"))


# ---------------------------------------------------------------- undo
def undo(a):
    m = manifest()
    if not m:
        raise Stop("FusionVoice is not installed here.")
    say("stopping the services")
    run("systemctl", "disable", "--now", *UNITS, UPDATE_UNITS[1], UPDATE_UNITS[3], check=False)
    for unit in UNITS + UPDATE_UNITS:
        if os.path.exists("/etc/systemd/system/" + unit):
            os.remove("/etc/systemd/system/" + unit)
    run("systemctl", "daemon-reload")
    if m.get("ufw_rules") or m.get("ufw_enabled_by_us"):
        say("removing the firewall rules")
        for r in m.get("ufw_rules", []):
            run("ufw", "delete", "allow", "from", r[0], "to", "any", "port", r[1], "proto", r[2], check=False)
        if m.get("ufw_enabled_by_us"):
            run("ufw", "--force", "disable", check=False)
            for p in ssh_ports():
                run("ufw", "delete", "allow", f"{p}/tcp", check=False)
    say("putting Asterisk's own files back")
    for name in ("pjsip.conf", "extensions.conf", "modules.conf", "rtp.conf", "voicemail.conf", "queues.conf", "confbridge.conf"):
        original = f"/etc/asterisk/{name}.fusionvoice-orig"
        if os.path.exists(original):
            os.replace(original, f"/etc/asterisk/{name}")
    shutil.rmtree("/etc/asterisk/fusionvoice", ignore_errors=True)
    for path in (JAIL, ROTATE, ASTERISK_ROTATE, WRAPPER):
        if os.path.exists(path):
            os.remove(path)
    run("systemctl", "restart", "fail2ban", check=False)
    if m.get("asterisk_was_installed"):
        run("systemctl", "restart", "asterisk", check=False)
    else:
        run("systemctl", "disable", "--now", "asterisk", check=False)
    shutil.rmtree(CODE, ignore_errors=True)
    if a.purge:
        say("deleting accounts, phone settings, voicemail messages and certificates")
        for path in (STATE_DIR, WEB_DIR, ETC, SPOOL + "/fusionvoice", updates.WORK, TRANSFER):
            shutil.rmtree(path, ignore_errors=True)
        if m.get("user_added"):
            run("userdel", WEB_USER, check=False)
        run("gpasswd", "-d", "asterisk", GROUP, check=False)
        run("groupdel", GROUP, check=False)
        shutil.rmtree(MANIFEST_DIR, ignore_errors=True)
    if not a.purge:
        m.update(removed=True, ufw_rules=[], ufw_enabled_by_us=False)
        save_manifest(m)
    if AS.marker():
        say(f"Asterisk {AS.marker()} built from source stays installed; its source is in {AS.SOURCE_DIR}.")
    say("done. The programs installed with apt were left in place" + (": " + " ".join(m["packages_added"]) if m.get("packages_added") else "."))
    if not a.purge:
        say(f"Accounts and settings are kept in {STATE_DIR}, {WEB_DIR} and {ETC}; apply again to bring them back.")


def main():
    ap = argparse.ArgumentParser(prog="install.sh", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["preview", "apply", "doctor", "status", "setup-link", "user", "update", "boot-screen", "sync-network", "factory-reset", "backup", "seal", "device-boot", "device-screen", "undo"])
    ap.add_argument("rest", nargs="*", help="for `user`: list | reset-password NAME | reset-2fa NAME; for `boot-screen`: on | off | status")
    ap.add_argument("--to", metavar="FOLDER", help="with backup create: where to put the file (default /var/backups/fusionvoice)")
    ap.add_argument("--passphrase-file", metavar="FILE", help="with backup: read the passphrase from a file instead of asking")
    ap.add_argument("--from", dest="source", metavar="FOLDER", help="with update: take the release from a folder (a stick) instead of the address")
    ap.add_argument("--file", dest="bundle", metavar="BUNDLE", help="with update: install from a single signed firmware file (.fvfw)")
    ap.add_argument("--force", action="store_true", help="with update install: also while a call is in progress")
    ap.add_argument("--port", type=int, help="port of the web page (default 8443)")
    ap.add_argument("--lan", action="append", default=[], metavar="NETWORK", help="a network allowed to reach the system (repeatable)")
    ap.add_argument("--provider", action="append", default=[], metavar="NETWORK", help="addresses of a SIP provider that calls in (repeatable)")
    ap.add_argument("--no-firewall", action="store_true", help="do not touch the firewall")
    ap.add_argument("--existing-asterisk", action="store_true", help="take over an Asterisk that is already installed")
    ap.add_argument("--unsupported", action="store_true", help="try on a system that was not tested")
    ap.add_argument("--with-jio", action="store_true", help="(not available yet)")
    ap.add_argument("--asterisk-tarball", metavar="FILE", help="Debian: the Asterisk source archive brought along (no download); its checksum is checked")
    ap.add_argument("--purge", action="store_true", help="with undo: also delete accounts, settings and certificates")
    a = ap.parse_args()
    if os.geteuid() != 0:
        raise Stop("Run it as root:  sudo ./install.sh " + a.command)
    saved = manifest()
    if a.port is None:
        a.port = saved.get("port", 8443)
    if not 1024 <= a.port <= 65535:
        raise Stop("--port must be between 1024 and 65535.")
    if a.command == "preview":
        problems, notes = preflight(a, saved)
        plan(a, saved)
        for n in notes:
            say("\nnote: " + n)
        say("\nProblems that would stop `apply`:\n  - " + "\n  - ".join(problems) if problems else "\nNo problem found. Nothing was changed.")
        sys.exit(1 if problems else 0)
    elif a.command == "apply":
        apply(a)
    elif a.command == "doctor":
        sys.exit(0 if doctor() else 1)
    elif a.command == "status":
        status(a)
    elif a.command == "setup-link":
        say(setup_link(a.port) or "An account already exists. Use:  fusionvoice user reset-password NAME")
    elif a.command == "user":
        code, out = as_web_user(*(a.rest or ["list"]))
        say(out.strip() or "no result (usage: user list | reset-password NAME | reset-2fa NAME)")
        sys.exit(code)
    elif a.command == "update":
        extra = (["--from", a.source] if a.source else []) + (["--file", a.bundle] if a.bundle else []) + (["--force"] if a.force else [])
        try:
            sys.exit(updates.main((a.rest or ["status"]) + extra))
        except updates.UpdateError as e:
            raise Stop(str(e))
    elif a.command in ("seal", "device-boot", "device-screen"):          # used by tools/image and by the device's own services
        act = {"seal": lambda i: device.seal(i, say), "device-boot": device.boot, "device-screen": device.screen}[a.command]
        act(sys.modules[__name__])
    elif a.command == "backup":
        backup_command(a)
    elif a.command == "sync-network":
        sync_network()
    elif a.command == "factory-reset":
        time.sleep(4)                   # asked from the web page: its answer has to leave first
        device.factory_reset(sys.modules[__name__])
    elif a.command == "boot-screen":
        action = (a.rest or ["status"])[0]
        if action not in ("on", "off", "status"):
            raise Stop("Use:  boot-screen on | off | status")
        try:
            {"on": lambda: bootscreen.on(a.port, say), "off": lambda: bootscreen.off(say), "status": lambda: bootscreen.status(say)}[action]()
        except bootscreen.Refused as e:
            raise Stop(str(e))
    elif a.command == "undo":
        undo(a)


if __name__ == "__main__":
    try:
        main()
    except Stop as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
