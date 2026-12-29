"""Test the installer on a FRESH throwaway machine. It installs FusionVoice (without the firewall, see firewall_test.py), checks it, installs again,
removes it, checks the machine is as before, and leaves it installed at the end.  Usage (as root):  python3 -B install_test.py --yes-this-is-a-fresh-machine
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from sipphone import Phone, talk        # noqa: E402

INSTALL = os.path.join(ROOT, "installer", "install.sh")
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def sh(*args, timeout=2400):
    p = subprocess.run(list(args), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def install(*args):
    return sh("sh", INSTALL, *args)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def since(unit):
    return sh("systemctl", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", unit)[1].strip()


def helper(op, **kw):
    code = ("import sys, json; sys.path.insert(0, '/opt/fusionvoice'); from fusionvoice.web import HelperClient; "
            "print(json.dumps(HelperClient('/run/fusionvoice/helper.sock')(json.loads(sys.argv[1]))))")
    out = sh("runuser", "-u", "fusionvoice-web", "--", "python3", "-B", "-I", "-c", code, json.dumps({"op": op, **kw}))[1]
    return json.loads(out.strip().splitlines()[-1])


def main():
    if "--yes-this-is-a-fresh-machine" not in sys.argv or os.geteuid() != 0:
        sys.exit(__doc__)
    ip = sh("hostname", "-I")[1].split()[0]
    check("the machine is fresh (no Asterisk, no FusionVoice)", not os.path.exists("/usr/sbin/asterisk") and not os.path.exists("/opt/fusionvoice"))

    code, out = install("preview", "--no-firewall")
    check("preview runs and finds no problem", code == 0 and "No problem found" in out, out[-600:])
    check("preview changed nothing", not os.path.exists("/usr/sbin/asterisk") and not os.path.exists("/var/lib/fusionvoice-installer"))
    code, out = install("apply", "--with-jio", "--no-firewall")
    check("an option that is not available is refused before any change", code != 0 and "Jio" in out and not os.path.exists("/usr/sbin/asterisk"), out[-300:])

    started = time.time()
    code, out = install("apply", "--no-firewall")
    print(out if code else "\n".join(x for x in out.splitlines() if x.startswith(("[", "  ", "note"))))
    check("apply installs from nothing", code == 0, out[-1500:])
    print(f"     took {int(time.time() - started)} s")
    check("apply ends with a one-time set-up link", "/#setup=" in out)
    link = next((x for x in out.splitlines() if "/#setup=" in x), "")
    check("doctor passes", install("doctor")[0] == 0)
    ports = [x.split() for x in sh("ss", "-lntupH")[1].splitlines() if '"asterisk"' in x]
    open_ports = sorted({(f[0], int(f[4].rsplit(":", 1)[1])) for f in ports if not f[4].startswith("127.")})
    check("the engine listens on the phone port only (besides outgoing connections)", ("udp", 5060) in open_ports and all(p == ("udp", 5060) or (p[0] == "udp" and p[1] >= 30000) for p in open_ports), open_ports)
    check("status shows the address", "https://" in install("status")[1])

    before = {u: since(u) for u in ("asterisk", "fusionvoice-helper", "fusionvoice-web")}
    r = helper("ext.create", name="Kept")
    check("an extension can be created", r.get("ok"), r)
    password = r.get("password", "")
    phone = Phone(ip, (ip, 5060), r.get("ext", "1001"), password)
    check("a phone registers", phone.register() == 200)
    call = phone.call("600")
    got = talk([call], 3.0)[0] if call.code == 200 else 0
    check("echo call 600 has audio", got > 30, f"{call.code} {got}")
    if call.code == 200:
        call.hangup()
    wrong = Phone(ip, (ip, 5060), "1001", password + "x")
    wrong.register()
    time.sleep(2)
    out = sh("fail2ban-regex", "/var/log/asterisk/messages.log", "/etc/fail2ban/filter.d/asterisk.conf")[1]
    check("the blocking rule recognises a wrong password in the log", "Failregex: 0 total" not in out and "Failregex:" in out, out[-400:])
    wrong.close()
    phone.close()

    state = read("/var/lib/fusionvoice/state.json")
    code, out = install("apply", "--no-firewall")
    check("apply a second time succeeds", code == 0, out[-600:])
    check("second apply restarts nothing", {u: since(u) for u in before} == before)
    check("second apply keeps the settings", read("/var/lib/fusionvoice/state.json") == state and "Kept" in state)
    check("second apply offers a new link while there is no account", "/#setup=" in out)

    check("removing works", install("undo")[0] == 0)
    conf = "".join(read(f"/etc/asterisk/{n}") for n in ("pjsip.conf", "extensions.conf", "modules.conf", "rtp.conf"))
    check("Asterisk's own files are back", "fusionvoice" not in conf)
    check("services and program files are gone", not os.path.exists("/opt/fusionvoice") and not os.path.exists("/etc/systemd/system/fusionvoice-web.service"))
    check("accounts and settings are kept", os.path.exists("/var/lib/fusionvoice/state.json"))
    code, out = install("apply", "--no-firewall", "--existing-asterisk")
    check("installing again brings the kept settings back", code == 0 and "Kept" in read("/etc/asterisk/fusionvoice/pjsip.conf"), out[-600:])

    check("removing with --purge", install("undo", "--purge")[0] == 0)
    check("purge leaves no data, user or group", not any(os.path.exists(p) for p in ("/var/lib/fusionvoice", "/var/lib/fusionvoice-web", "/etc/fusionvoice", "/var/lib/fusionvoice-installer"))
          and sh("id", "fusionvoice-web")[0] != 0 and sh("getent", "group", "fusionvoice")[0] != 0)

    code, out = install("apply", "--no-firewall", "--existing-asterisk")
    check("installs again after a purge", code == 0, out[-600:])
    link = next((x for x in out.splitlines() if "/#setup=" in x), "")
    print(f"== {sum(results)}/{len(results)} passed")
    print("LINK " + link)
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
