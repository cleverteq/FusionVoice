"""Encrypted calls for real, on a machine with FusionVoice installed. A second Asterisk on the same machine plays an encrypted phone app and an
encrypted phone company (TLS + SRTP); ordinary test phones listen for the sound at the other end.
It changes the box's phones and lines and, for the run, the system's trusted certificates.  Usage (as root):  python3 -B tls_test.py --yes-this-is-a-test-machine
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from sipphone import Phone      # noqa: E402

DIR = "/var/tmp/fv-tlsclient"
CONF = DIR + "/etc/asterisk.conf"
TRUSTED = "/usr/local/share/ca-certificates/fusionvoice-tls-test.crt"
SECRET = "Test.trunk-secret1"
# The box knows an outside company by its address, so the pretend company needs one that no test phone uses.
COMPANY_IP, COMPANY_PORT = "127.0.0.2", 6062
WRONG_IP = "127.0.0.3"      # the same server under an address its certificate does not name (its own: one connection per address)
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def sh(*args, timeout=120):
    p = subprocess.run(list(args), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def helper(op, **kw):
    code = ("import sys, json; sys.path.insert(0, '/opt/fusionvoice'); from fusionvoice.web import HelperClient; "
            "print(json.dumps(HelperClient('/run/fusionvoice/helper.sock')(json.loads(sys.argv[1]))))")
    out = sh("runuser", "-u", "fusionvoice-web", "--", "python3", "-B", "-I", "-c", code, json.dumps({"op": op, **kw}))[1]
    return json.loads(out.strip().splitlines()[-1])


def client(command):
    return sh("asterisk", "-C", CONF, "-rx", command)[1]


def box(command):
    return sh("asterisk", "-rx", command)[1]


def certificate_authority():
    """a test authority and a server certificate that names the company's address and no other"""
    run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True, cwd=DIR)
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=FusionVoice TLS test CA",
        "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", "ca.key", "-out", "ca.crt")
    with open(DIR + "/server.ext", "w") as f:
        f.write("basicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:" + COMPANY_IP + "\n")
    run("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=FusionVoice test company", "-keyout", "server.key", "-out", "server.csr")
    run("x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-days", "2", "-extfile", "server.ext", "-out", "server.crt")


def client_config(password):
    modules = "/usr/lib/asterisk/modules"
    for d, _, files in os.walk("/usr/lib"):
        if "res_pjsip.so" in files:
            modules = d
            break
    for name in ("etc", "db", "spool", "run", "log"):
        os.makedirs(f"{DIR}/{name}", exist_ok=True)
    shutil.copy("/etc/fusionvoice/tls/ca.crt", DIR + "/box-ca.crt")
    files = {
        "asterisk.conf": f"[directories]\nastetcdir => {DIR}/etc\nastmoddir => {modules}\nastvarlibdir => /var/lib/asterisk\nastdatadir => /var/lib/asterisk\n"
                         f"astkeydir => /var/lib/asterisk\nastdbdir => {DIR}/db\nastspooldir => {DIR}/spool\nastrundir => {DIR}/run\nastlogdir => {DIR}/log\n",
        "modules.conf": "[modules]\nautoload=yes\nnoload => chan_iax2.so\nnoload => chan_sip.so\nnoload => app_voicemail_odbc.so\nnoload => app_voicemail_imap.so\n",
        "logger.conf": "[general]\n[logfiles]\nmessages => notice,warning,error\n",
        "rtp.conf": "[general]\nrtpstart=30000\nrtpend=30200\n",
        "extensions.conf": "[from-box]\nexten => s,1,Answer()\n same => n,Milliwatt()\nexten => _X.,1,Answer()\n same => n,Milliwatt()\n",
        "pjsip.conf": f"""
[t-tls]
type=transport
protocol=tls
bind=127.0.0.1:6061
cert_file={DIR}/server.crt
priv_key_file={DIR}/server.key
ca_list_file={DIR}/box-ca.crt
verify_server=yes
method=tlsv1_2

[t-company]
type=transport
protocol=tls
bind={COMPANY_IP}:{COMPANY_PORT}
cert_file={DIR}/server.crt
priv_key_file={DIR}/server.key
method=tlsv1_2

[t-wrong]
type=transport
protocol=tls
bind={WRONG_IP}:{COMPANY_PORT}
cert_file={DIR}/server.crt
priv_key_file={DIR}/server.key
method=tlsv1_2

[t-udp]
type=transport
protocol=udp
bind=127.0.0.1:6060

; ---- the phone app, encrypted: extension 1001 of the box
[box]
type=endpoint
transport=t-tls
context=from-box
disallow=all
allow=ulaw
media_encryption=sdes
outbound_auth=box-auth
aors=box
from_user=1001

[box-auth]
type=auth
auth_type=userpass
username=1001
password={password}

[box]
type=aor
contact=sip:127.0.0.1:5061\\;transport=tls

[box-reg]
type=registration
transport=t-tls
outbound_auth=box-auth
server_uri=sip:127.0.0.1:5061\\;transport=tls
client_uri=sip:1001@127.0.0.1\\;transport=tls
line=yes
endpoint=box

; ---- the same phone asking for too little: sound not encrypted
[nosrtp]
type=endpoint
transport=t-tls
context=from-box
disallow=all
allow=ulaw
outbound_auth=box-auth
aors=box
from_user=1001

; ---- or the connection not encrypted (encrypted sound, keys sent in the clear)
[noTLS]
type=endpoint
transport=t-udp
context=from-box
disallow=all
allow=ulaw
media_encryption=sdes
outbound_auth=box-auth
aors=plainbox
from_user=1001

[plainbox]
type=aor
contact=sip:127.0.0.1:5060

; ---- the phone company
[acct1]
type=endpoint
transport=t-company
context=from-box
disallow=all
allow=ulaw
media_encryption=sdes
auth=acct1-auth
aors=acct1

[acct1-auth]
type=auth
auth_type=userpass
username=acct1
password={SECRET}

[acct1]
type=aor
max_contacts=2
""",
    }
    for name, text in files.items():
        with open(f"{DIR}/etc/{name}", "w") as f:
            f.write(text)


def tone_heard(phone, seconds=4.0):
    """packets with sound (not silence) that arrive at an ordinary test phone"""
    end, count = time.time() + seconds, 0
    while time.time() < end:
        try:
            data = phone.rtp.recv(2048)
        except OSError:
            continue
        if len(data) > 100 and len(set(data[12:])) > 4:
            count += 1
    return count


def answered_call(phone, start):
    """`start` makes the box call this phone; -> packets with sound heard"""
    start()
    incoming = phone.incoming(20)
    if not incoming:
        return -1
    incoming.ring()
    incoming.answer()
    heard = tone_heard(phone)
    incoming.hangup()
    return heard


def no_channels():
    end = time.time() + 30
    while time.time() < end and "0 active channels" not in box("core show channels"):
        time.sleep(1)


def main():
    if sys.argv[1:] != ["--yes-this-is-a-test-machine"] or os.geteuid() != 0:
        sys.exit(__doc__)
    phones = []
    shutil.rmtree(DIR, ignore_errors=True)
    os.makedirs(DIR)
    try:
        certificate_authority()
        shutil.copy(DIR + "/ca.crt", TRUSTED)
        sh("update-ca-certificates")
        sh("systemctl", "restart", "asterisk")
        time.sleep(5)
        check("the box offers TLS on 5061", "tls" in box("pjsip show transports").lower() and ":5061" in box("pjsip show transports"), box("pjsip show transports")[-600:])
        for ext in ("1001", "1002"):
            helper("ext.delete", ext=ext)
        a = helper("ext.create", ext="1001", name="Secure desk", encrypted=True)
        b = helper("ext.create", ext="1002", name="Plain desk")
        check("an encrypted and an ordinary phone are made", a.get("ok") and b.get("ok"), [a, b])
        client_config(a.get("password", ""))
        sh("asterisk", "-C", CONF)
        for _ in range(30):
            if "Registered" in client("pjsip show registrations"):
                break
            time.sleep(2)
        check("the encrypted phone signs in over TLS", "Registered" in client("pjsip show registrations"), client("pjsip show registrations"))

        plain = Phone("127.0.0.1", ("127.0.0.1", 5060), "1002", b.get("password", ""))
        phones.append(plain)
        check("the ordinary phone signs in", plain.register() == 200)

        heard = answered_call(plain, lambda: client("channel originate PJSIP/1002@box application Milliwatt"))
        check("encrypted phone calls ordinary phone: the sound arrives", heard > 50, heard)
        client("channel request hangup all")
        no_channels()

        box_to_secure = plain.call("1001", timeout=25)
        check("ordinary phone calls encrypted phone: it answers", getattr(box_to_secure, "code", 0) == 200, getattr(box_to_secure, "code", ""))
        if getattr(box_to_secure, "code", 0) == 200:
            heard = tone_heard(plain)
            check("and its sound arrives", heard > 50, heard)
            box_to_secure.hangup()
        client("channel request hangup all")
        no_channels()

        for endpoint, what in (("nosrtp", "sound not encrypted"), ("noTLS", "connection not encrypted")):
            client(f"channel originate PJSIP/1002@{endpoint} application Milliwatt")
            check(f"the encrypted phone with {what} cannot call", plain.incoming(8) is None)
            client("channel request hangup all")
            no_channels()

        # ---- the phone company, encrypted
        r = helper("trunk.save", trunk={"id": "company", "name": "Company", "host": COMPANY_IP, "port": COMPANY_PORT, "username": "acct1", "secret": SECRET, "tls": True})
        check("an encrypted outside line is saved", r.get("ok"), r)
        helper("trunk.save", trunk={"id": "wrong", "name": "Wrong name", "host": WRONG_IP, "port": COMPANY_PORT, "username": "acct1", "secret": SECRET, "tls": True})
        helper("outbound.save", rule={"id": "world", "pattern": "_9X.", "strip": 1, "trunk": "company"})
        state = {}
        for _ in range(45):
            state = {t["id"]: t.get("registration") for t in helper("status").get("trunks", [])}
            if state.get("company") == "Registered":
                break
            time.sleep(2)
        check("the line signs in to the company over TLS", state.get("company") == "Registered", state)
        check("a company whose certificate does not fit its name gets nothing", state.get("wrong") != "Registered", state)
        call = plain.call("9123456", timeout=25)
        check("a call goes out over the encrypted line", getattr(call, "code", 0) == 200, getattr(call, "code", ""))
        if getattr(call, "code", 0) == 200:
            heard = tone_heard(plain)
            check("and the far end is heard", heard > 50, heard)
            call.hangup()
    finally:
        for p in phones:
            p.close()
        sh("asterisk", "-C", CONF, "-rx", "core stop now")
        if os.path.exists(TRUSTED):
            os.remove(TRUSTED)
            sh("update-ca-certificates", "--fresh")
        shutil.rmtree(DIR, ignore_errors=True)
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
