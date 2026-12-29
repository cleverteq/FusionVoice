"""Signed updates on a real installed machine (FusionVoice must be installed): install a newer release, refuse bad ones, survive a broken one.
A test key is made for the run and removed afterwards.  Usage (as root):  python3 -B update_test.py --yes-this-is-a-test-machine
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "installer"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import release     # noqa: E402
import updates     # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def sh(*args, timeout=3000):
    p = subprocess.run(list(args), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def status():
    return updates.read_json(os.path.join(updates.WORK, "status.json"), {})


def helper(op, **kw):
    code = ("import sys, json; sys.path.insert(0, '/opt/fusionvoice'); from fusionvoice.web import HelperClient; "
            "print(json.dumps(HelperClient('/run/fusionvoice/helper.sock')(json.loads(sys.argv[1]))))")
    out = sh("runuser", "-u", "fusionvoice-web", "--", "python3", "-B", "-I", "-c", code, json.dumps({"op": op, **kw}))[1]
    return json.loads(out.strip().splitlines()[-1])


def wait_state(*states, seconds=900):
    end = time.time() + seconds
    while time.time() < end:
        if status().get("state") in states and not os.path.exists(updates.REQUEST) and sh("systemctl", "is-active", "fusionvoice-update.service")[1].strip() != "activating":
            return status()
        time.sleep(3)
    return status()


def main():
    if "--yes-this-is-a-test-machine" not in sys.argv or os.geteuid() != 0:
        sys.exit(__doc__)
    work = tempfile.mkdtemp(prefix="fv-update-test-")
    public = os.path.join(work, "trust")
    key, _ = release.keygen(os.path.join(work, "private"), name="test-only", passphrase=False, public_dir=public)
    stranger, _ = release.keygen(os.path.join(work, "private2"), name="stranger", passphrase=False, public_dir=os.path.join(work, "trust2"))
    pem = open(os.path.join(public, "test-only.pub.pem"), "rb").read()
    base = updates.installed_version()
    major, minor, patch = updates.version_tuple(base)
    os.makedirs(updates.KEYS, exist_ok=True)
    with open(os.path.join(updates.KEYS, "test-only.pub.pem"), "wb") as f:
        f.write(pem)

    def make(version, signer=key, trusted=public, extra=None):
        out = os.path.join(work, "rel-" + version)
        files = {"engine/fusionvoice/__init__.py": f'__version__ = "{version}"\n'.encode(), "installer/update-keys/test-only.pub.pem": pem}
        release.build(signer, out, notes=f"test {version}", trusted=trusted, replace={**files, **(extra or {})})
        return out

    server = None
    try:
        r = helper("ext.create", name="Survivor", voicemail=True)
        check("an extension to survive the update", r.get("ok"), r)
        r = helper("settings.save", settings={"sip_port": 5080})                # an update must work on a changed port too
        check("the SIP port is changed to 5080", r.get("ok") and helper("restart").get("ok"), r)
        time.sleep(8)
        check("the blocking follows the new port", "port = 5080" in open("/etc/fail2ban/jail.d/fusionvoice.conf").read())
        check("doctor passes on the new port", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
        kept = open("/var/lib/fusionvoice/state.json").read()

        v2 = f"{major}.{minor}.{patch + 1}"
        source = make(v2)
        server = subprocess.Popen([sys.executable, "-m", "http.server", "18099", "--bind", "127.0.0.1", "--directory", source],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        check("set the update address", sh("fusionvoice", "update", "set-url", "http://127.0.0.1:18099/")[0] == 0)
        check("an ordinary http address is refused", sh("fusionvoice", "update", "set-url", "http://example.com/x")[0] != 0)

        check("the web page may ask for a check", helper("update.check").get("ok"))
        s = wait_state("available", "failed", "uptodate")
        check("the new release is found", s.get("state") == "available" and s.get("available") == v2, s)
        check("checking installs nothing", updates.installed_version() == base)

        check("the web page may ask to install", helper("update.install").get("ok"))
        time.sleep(3)
        s = wait_state("done", "failed", "available")
        check("the update installs", s.get("state") == "done", s)
        check("the new version is running", updates.installed_version() == v2 and s.get("current") == v2, updates.installed_version())
        check("phone settings and accounts are kept", open("/var/lib/fusionvoice/state.json").read() == kept)
        check("everything still works", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
        check("no set-up link lands in the update log", "#setup=" not in open(os.path.join(updates.WORK, "private", "last-apply.log")).read())
        server.terminate()

        sh("fusionvoice", "update", "install", "--from", make(f"{major}.{minor}.{patch + 5}", signer=stranger, trusted=os.path.join(work, "trust2")))
        check("a release signed with another key is refused", status().get("state") == "failed" and "NOT signed" in status().get("message", "") and updates.installed_version() == v2, status())
        sh("fusionvoice", "update", "install", "--from", source)
        check("the same version is not installed again", status().get("state") == "uptodate", status())

        broken = f"{major}.{minor}.{patch + 2}"
        code = open(os.path.join(ROOT, "installer", "installer.py"), "rb").read().replace(b"\r\n", b"\n")
        marker = b"    code_changed = install_code()\n"
        check("(test) the broken release can be made", marker in code)
        sh("fusionvoice", "update", "install", "--from",
           make(broken, extra={"installer/installer.py": code.replace(marker, marker + b"    raise Stop('broken on purpose')\n")}))
        s = status()
        log = os.path.join(updates.WORK, "private", "last-restore.log")
        check("a broken release is reported", s.get("state") == "failed" and "previous version is running again" in s.get("message", ""),
              [s.get("message"), open(log).read()[-1500:] if os.path.exists(log) else "no restore log"])
        check("the previous version is back", updates.installed_version() == v2, updates.installed_version())
        check("settings are still there", open("/var/lib/fusionvoice/state.json").read() == kept)
        check("everything works after going back", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
        r = helper("ext.create", name="After")
        check("and a change still works", r.get("ok"), r)

        # as if the power had gone during an install: the checked package is unpacked and the marker is there
        later = f"{major}.{minor}.{patch + 3}"
        pending = os.path.join(updates.WORK, "private", "new")
        shutil.rmtree(pending, ignore_errors=True)
        os.makedirs(pending)
        updates.unpack(os.path.join(make(later), f"fusionvoice-{later}.tar.gz"), pending)
        with open(os.path.join(updates.WORK, "private", "in-progress"), "w") as f:
            json.dump({"version": later, "failing_before": []}, f)
        sh("systemctl", "start", "fusionvoice-update-auto.service")
        check("an interrupted update is finished at the next start", updates.installed_version() == later and status().get("state") == "done"
              and not os.path.exists(os.path.join(updates.WORK, "private", "in-progress")), [updates.installed_version(), status()])

        fw = f"{major}.{minor}.{patch + 4}"
        fw_dir = make(fw)
        sh("fusionvoice", "update", "install", "--file", os.path.join(fw_dir, f"fusionvoice-{fw}.fvfw"))
        check("a signed single-file firmware bundle (.fvfw) installs", updates.installed_version() == fw and status().get("state") == "done", status())

        # ---- going back, asked from the web page, with the real installer of the older version
        kept = open("/var/lib/fusionvoice/state.json").read()
        check("the page is told which version can be gone back to", status().get("previous") == later, status())
        check("the web page may ask to go back", helper("update.previous").get("ok"))
        time.sleep(3)
        s = wait_state("done", "failed")
        check("the previous version is installed again", updates.installed_version() == later and s.get("state") == "done", [updates.installed_version(), s])
        check("settings are still there after going back", open("/var/lib/fusionvoice/state.json").read() == kept)
        check("everything works on the older version", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
        old_file = os.path.join(make(v2), f"fusionvoice-{v2}.fvfw")
        sh("fusionvoice", "update", "install", "--file", old_file)
        check("an older file is refused when not asked for", updates.installed_version() == later and status().get("state") == "uptodate", status())
        name = "c" * 32
        shutil.copy(old_file, os.path.join("/var/lib/fusionvoice-transfer", name + ".fvfw"))
        os.chmod(os.path.join("/var/lib/fusionvoice-transfer", name + ".fvfw"), 0o644)
        check("the web page may upload an older file and ask to go back", helper("update.upload", name=name, older=True).get("ok"))
        time.sleep(3)
        s = wait_state("done", "failed")
        check("the older version from the file is installed", updates.installed_version() == v2 and s.get("state") == "done", [updates.installed_version(), s])
        check("and it works", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
    finally:
        if server:
            server.terminate()
        for n in ("test-only.pub.pem",):
            if os.path.exists(os.path.join(updates.KEYS, n)):
                os.remove(os.path.join(updates.KEYS, n))
        sh("fusionvoice", "update", "set-url", "")
        shutil.rmtree(work, ignore_errors=True)
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
