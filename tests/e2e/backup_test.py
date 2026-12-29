"""Backup and restore on a real installed machine: back up, wipe the box completely, install again, restore, and check that phones reconnect with their
old passwords and the messages and accounts are back.  Usage (as root, FusionVoice installed, no accounts yet):
    python3 -B backup_test.py --yes-this-is-a-test-machine
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import ssl
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from sipphone import Phone      # noqa: E402

PASSWORD, PHRASE = "backup-test-password", "a test passphrase 42"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def sh(*args, timeout=3000):
    p = subprocess.run(list(args), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def totp(secret):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    step = int(time.time() // 30)
    while step <= totp.last:                  # every code works once
        time.sleep(1)
        step = int(time.time() // 30) + (1 if int(time.time() // 30) + 1 > totp.last else 0)
    totp.last = step
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


totp.last = 0


class Web:
    def __init__(self):
        self.cookie, self.csrf = "", ""

    def call(self, path, body=None, raw=False, headers=None):
        c = http.client.HTTPSConnection("127.0.0.1", 8443, timeout=600, context=ssl.create_default_context(cafile="/etc/fusionvoice/tls/ca.crt"))
        h = {"Cookie": self.cookie, "X-FV-CSRF": self.csrf}
        data = body
        if body is not None and not isinstance(body, bytes):
            data, h["Content-Type"] = json.dumps(body), "application/json"
        elif isinstance(body, bytes):
            h["Content-Type"] = "application/octet-stream"
        h.update(headers or {})
        c.request("POST" if body is not None else "GET", path, data, h)
        r = c.getresponse()
        payload = r.read()
        if r.getheader("Set-Cookie"):
            self.cookie = r.getheader("Set-Cookie").split(";")[0]
        c.close()
        return r.status, (payload if raw and r.status == 200 else json.loads(payload))


def main():
    if "--yes-this-is-a-test-machine" not in sys.argv or os.geteuid() != 0:
        sys.exit(__doc__)
    ip = sh("hostname", "-I")[1].split()[0]
    work = tempfile.mkdtemp(prefix="fv-backup-test-")
    phrase_file = os.path.join(work, "phrase")
    with open(phrase_file, "w") as f:
        f.write(PHRASE + "\n")
    web = Web()

    out = sh("fusionvoice", "setup-link")[1]
    token = out.split("#setup=")[1].split()[0]
    web.call("/api/setup", {"token": token, "user": "boss", "password": PASSWORD})
    web.csrf = web.call("/api/me")[1]["csrf"]
    secret = web.call("/api/account/totp-begin", {})[1]["secret"]
    check("administrator with two-factor", web.call("/api/account/totp-confirm", {"code": totp(secret)})[0] == 200)

    ext = web.call("/api/op", {"op": "ext.create", "name": "Desk", "voicemail": True, "code": totp(secret)})[1]
    check("a phone with voicemail", ext.get("ok"), ext)
    password, pin = ext.get("password", ""), ext.get("pin", "")
    check("a ring group and a rule", web.call("/api/op", {"op": "group.save", "group": {"number": "2001", "name": "Sales", "members": ["1001"]}})[1].get("ok")
          and web.call("/api/op", {"op": "inbound.save", "rule": {"id": "all", "ring": [], "to": "group:2001"}})[1].get("ok"))
    sh("runuser", "-u", "asterisk", "--", "python3", "-B", os.path.join(HERE, "put_message.py"), "1001")
    state = json.load(open("/var/lib/fusionvoice/state.json"))

    status, blob = web.call("/api/backup", {"passphrase": PHRASE, "code": totp(secret)}, raw=True)
    check("download over the web page (HTTPS, sandboxed services)", status == 200 and blob[:9] == b"FVBACKUP1", blob if status != 200 else len(blob))
    code, out = sh("fusionvoice", "backup", "create", "--to", work, "--passphrase-file", phrase_file)
    files = [x for x in os.listdir(work) if x.endswith(".fvbk")]
    check("backup from the command line", code == 0 and len(files) == 1, out)
    path = os.path.join(work, files[0]) if files else ""
    check("the backup file is private", path and os.stat(path).st_mode & 0o077 == 0)
    check("nothing is left in the transfer folder", os.listdir("/var/lib/fusionvoice-transfer") == [], os.listdir("/var/lib/fusionvoice-transfer"))

    check("wipe the box completely", sh("fusionvoice", "undo", "--purge")[0] == 0 and not os.path.exists("/var/lib/fusionvoice"))
    code, out = sh("sh", os.path.join(ROOT, "installer", "install.sh"), "apply", "--no-firewall", "--existing-asterisk")
    check("install again on the empty box", code == 0, out[-600:])

    code, out = sh("fusionvoice", "backup", "restore", path, "--passphrase-file", os.devnull)
    check("restore without the passphrase is refused", code != 0, out)
    code, out = sh("fusionvoice", "backup", "restore", path, "--passphrase-file", phrase_file)
    check("restore from the command line", code == 0 and "1 extensions" in out, out)
    check("all settings are back, identical", json.load(open("/var/lib/fusionvoice/state.json")) == state)
    check("doctor passes", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
    phone = Phone(ip, (ip, 5060), "1001", password)
    check("the phone reconnects with its OLD password", phone.register() == 200)
    phone.close()
    box = "/var/spool/asterisk/voicemail/fusionvoice/1001/INBOX"
    check("the voicemail message is back", os.path.exists(box + "/msg0000.wav") and os.path.getsize(box + "/msg0000.wav") > 1000)
    check("and Asterisk counts it", "1" in sh("asterisk", "-rx", "voicemail show users for fusionvoice")[1].split("1001")[-1])
    check("the PIN is the old one", f"1001 => {pin}," in open("/etc/asterisk/fusionvoice/voicemail.conf").read())

    web = Web()
    time.sleep(2)
    status, r = web.call("/api/login", {"user": "boss", "password": PASSWORD, "code": totp(secret)})
    check("the old account and two-factor work again", status == 200 and r.get("ok"), r)
    web.csrf = web.call("/api/me")[1]["csrf"]
    web.call("/api/op", {"op": "ext.create", "name": "Later", "code": totp(secret)})
    status, r = web.call("/api/restore", blob, headers={"X-FV-Code": totp(secret), "X-FV-Passphrase": base64.b64encode(PHRASE.encode()).decode()})
    check("restore over the web page (upload, sandboxed services)", status == 200 and r.get("ok"), r)
    check("what came after the backup is gone", json.load(open("/var/lib/fusionvoice/state.json")) == state)
    check("the web session ended", web.call("/api/config")[0] == 401)
    check("still healthy", sh("fusionvoice", "doctor")[0] == 0, sh("fusionvoice", "doctor")[1][-800:])
    sh("rm", "-rf", work)
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
