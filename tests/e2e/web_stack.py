"""Bring up the whole stack on THIS throwaway test machine: Asterisk + helper (user asterisk) + web page (user fusionvoice-web) over HTTPS on
127.0.0.1:8443, then print a one-time set-up link. It REPLACES the Asterisk configuration and deletes earlier test data.
Usage (as root):  python3 -B tests/e2e/web_stack.py up|update|down --yes-this-is-a-test-machine   (update = new code, data kept)
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, "..", "..", "engine")
sys.path.insert(0, ENGINE)
from fusionvoice import wiring       # noqa: E402

UNITS = ("fusionvoice-helper-test", "fusionvoice-web-test")
RUN = "import sys; sys.path.insert(0, '/opt/fusionvoice'); from fusionvoice.{} import main; main()"
SANDBOX = ["NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes"]


def run(*args, check=True, **kw):
    return subprocess.run(list(args), check=check, capture_output=True, timeout=kw.get("timeout", 120)).stdout.decode("utf-8", "replace")


def unit(name, user, group, props, module, *args):
    cmd = ["systemd-run", "--quiet", "--unit", name, "--uid", user, "--gid", group]
    for p in SANDBOX + props:
        cmd += ["-p", p]
    run(*cmd, "/usr/bin/python3", "-B", "-I", "-c", RUN.format(module), *args)


def down():
    for u in UNITS:
        run("systemctl", "stop", u, check=False)
        run("systemctl", "reset-failed", u, check=False)


def copy_code():
    shutil.rmtree("/opt/fusionvoice", ignore_errors=True)
    shutil.copytree(os.path.join(ENGINE, "fusionvoice"), "/opt/fusionvoice/fusionvoice", ignore=shutil.ignore_patterns("__pycache__"))
    run("chmod", "-R", "u=rwX,go=rX", "/opt/fusionvoice")


def start(port=8443):
    os.makedirs("/var/spool/asterisk/voicemail", exist_ok=True)
    shutil.chown("/var/spool/asterisk/voicemail", "asterisk", "asterisk")
    os.makedirs("/var/lib/fusionvoice-transfer", exist_ok=True)
    shutil.chown("/var/lib/fusionvoice-transfer", "asterisk", "fusionvoice")
    os.chmod("/var/lib/fusionvoice-transfer", 0o2770)
    unit(UNITS[0], "asterisk", "asterisk", ["SupplementaryGroups=fusionvoice", "RuntimeDirectory=fusionvoice", "RestrictAddressFamilies=AF_UNIX",
         "ReadWritePaths=/etc/asterisk/fusionvoice /var/lib/fusionvoice /var/spool/asterisk/voicemail /var/lib/fusionvoice-transfer /var/log/asterisk/cdr-csv /run/asterisk"], "server", "--group", "fusionvoice")
    for _ in range(30):
        time.sleep(1)
        if os.path.exists("/run/fusionvoice/helper.sock"):
            break
    unit(UNITS[1], "fusionvoice-web", "fusionvoice", ["ReadWritePaths=/var/lib/fusionvoice-web /var/lib/fusionvoice-transfer", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6"], "web",
         "--cert", "/etc/fusionvoice-web/cert.pem", "--key", "/etc/fusionvoice-web/key.pem", "--listen", f"127.0.0.1:{port}")
    time.sleep(3)
    for u in UNITS:
        print(u, run("systemctl", "is-active", u, check=False).strip())


def update(port=8443):
    """new code, same data: accounts, extensions and rules stay"""
    down()
    copy_code()
    wiring.apply(json.load(open("/var/lib/fusionvoice/state.json")) if os.path.exists("/var/lib/fusionvoice/state.json") else {}, owner="asterisk")
    run("systemctl", "restart", "asterisk")
    start(port)


def up(port=8443):
    down()
    run("groupadd", "-f", "--system", "fusionvoice")
    if subprocess.run(["id", "fusionvoice-web"], capture_output=True).returncode:
        run("useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", "-g", "fusionvoice", "fusionvoice-web")
    run("usermod", "-aG", "fusionvoice", "asterisk")
    copy_code()
    for path, owner in (("/var/lib/fusionvoice", "asterisk"), ("/var/lib/fusionvoice-web", "fusionvoice-web"), ("/etc/fusionvoice-web", "fusionvoice-web")):
        shutil.rmtree(path, ignore_errors=True)
        os.makedirs(path, mode=0o700)
        shutil.chown(path, owner)
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=localhost",
        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-keyout", "/etc/fusionvoice-web/key.pem", "-out", "/etc/fusionvoice-web/cert.pem")
    for n in ("key.pem", "cert.pem"):
        shutil.chown(f"/etc/fusionvoice-web/{n}", "fusionvoice-web")
    wiring.apply({}, owner="asterisk")
    run("systemctl", "restart", "asterisk")
    start(port)
    print("web user can reach the state file:", subprocess.run(["runuser", "-u", "fusionvoice-web", "--", "test", "-r", "/var/lib/fusionvoice/state.json"]).returncode == 0
          or subprocess.run(["runuser", "-u", "fusionvoice-web", "--", "ls", "/var/lib/fusionvoice"], capture_output=True).returncode == 0)
    print("web user can write the Asterisk files:", subprocess.run(["runuser", "-u", "fusionvoice-web", "--", "test", "-w", "/etc/asterisk/fusionvoice"]).returncode == 0)
    out = run("runuser", "-u", "fusionvoice-web", "--", "/usr/bin/python3", "-B", "-I", "-c", RUN.format("admin"), "--data", "/var/lib/fusionvoice-web",
              "setup-link", "--url", f"https://127.0.0.1:{port}")
    print(out.strip().splitlines()[-1], flush=True)


if __name__ == "__main__":
    if "--yes-this-is-a-test-machine" not in sys.argv or os.geteuid() != 0 or sys.argv[1] not in ("up", "down", "update"):
        sys.exit(__doc__)
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8443
    if sys.argv[1] == "down":
        down()
    else:
        {"up": up, "update": update}[sys.argv[1]](port)
