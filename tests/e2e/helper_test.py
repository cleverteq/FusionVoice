"""End-to-end test of the control helper with a REAL Asterisk on THIS machine. It REPLACES the Asterisk configuration: throwaway test machines only.
The helper is installed to /opt/fusionvoice and runs as user `asterisk` in a tight systemd sandbox; this test talks to it over its Unix socket only.
Usage (as root):  python3 -B tests/e2e/helper_test.py --yes-this-is-a-test-machine
"""
import base64
import datetime
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, "..", "..", "engine")
sys.path.insert(0, HERE)
sys.path.insert(0, ENGINE)
from sipphone import Phone, talk            # noqa: E402
from fusionvoice import wiring                # noqa: E402
from fusionvoice.helper import Helper         # noqa: E402

SOCK = "/run/fusionvoice/helper.sock"
STATE = "/var/lib/fusionvoice/state.json"
UNIT = "fusionvoice-helper-test"
LISTED = "+910000012345"       # made-up test number
SECRET = "Test.trunk-secret1"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" and not ok else ""), flush=True)


def sh(*args, **kw):
    return subprocess.run(list(args), capture_output=True, timeout=kw.get("timeout", 90)).stdout.decode("utf-8", "replace")


class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(90)
        self.sock.connect(SOCK)


def api(op, **kw):
    c = Unix("local")
    c.request("POST", "/api", json.dumps({"op": op, **kw}), {"Content-Type": "application/json"})
    out = json.loads(c.getresponse().read())
    c.close()
    return out


def ok_op(label, op, **kw):
    r = api(op, **kw)
    check(label, r.get("ok"), r.get("error"))
    return r


def install():
    sh("systemctl", "stop", UNIT)
    sh("systemctl", "reset-failed", UNIT)
    shutil.rmtree("/opt/fusionvoice", ignore_errors=True)
    shutil.copytree(os.path.join(ENGINE, "fusionvoice"), "/opt/fusionvoice/fusionvoice", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.rmtree("/var/lib/fusionvoice", ignore_errors=True)
    os.makedirs("/var/lib/fusionvoice", mode=0o700)
    shutil.rmtree("/var/spool/asterisk/voicemail/fusionvoice", ignore_errors=True)
    os.makedirs("/var/spool/asterisk/voicemail", exist_ok=True)
    shutil.chown("/var/spool/asterisk/voicemail", "asterisk", "asterisk")
    shutil.chown("/var/lib/fusionvoice", "asterisk", "asterisk")
    os.makedirs("/var/lib/fusionvoice-transfer", exist_ok=True)
    shutil.chown("/var/lib/fusionvoice-transfer", "asterisk", "asterisk")
    wiring.apply({}, owner="asterisk")
    subprocess.run(["systemctl", "restart", "asterisk"], check=True, timeout=90)
    code = "import sys; sys.path.insert(0, '/opt/fusionvoice'); from fusionvoice.server import main; main()"
    subprocess.run(["systemd-run", "--quiet", "--unit", UNIT, "--uid", "asterisk", "--gid", "asterisk",
                    "-p", "RuntimeDirectory=fusionvoice", "-p", "NoNewPrivileges=yes", "-p", "CapabilityBoundingSet=",
                    "-p", "ProtectSystem=strict", "-p", "ProtectHome=yes", "-p", "PrivateTmp=yes", "-p", "PrivateDevices=yes",
                    "-p", "RestrictAddressFamilies=AF_UNIX", "-p", "ReadWritePaths=/etc/asterisk/fusionvoice /var/lib/fusionvoice /var/spool/asterisk/voicemail /var/lib/fusionvoice-transfer /var/log/asterisk/cdr-csv /run/asterisk",
                    "/usr/bin/python3", "-B", "-I", "-c", code], check=True, timeout=60)
    for _ in range(30):
        time.sleep(1)
        if os.path.exists(SOCK) and api("status").get("asterisk", {}).get("up"):
            return True
    return False


def two_party(label, dialer, number, callee, headers=(), silent=()):
    box = {}
    t = threading.Thread(target=lambda: box.update(c=dialer.call(number, headers=headers)))
    t.start()
    inc = callee.incoming(10)
    check(f"{label}: the right phone rings", inc is not None, getattr(box.get("c"), "code", ""))
    for p in silent:
        check(f"{label}: {p.user} does not ring", p.incoming(1) is None)
    answered = bool(inc and (inc.ring() or True) and inc.answer())
    t.join(30)
    out = box.get("c")
    check(f"{label}: answered", answered and getattr(out, "code", None) == 200, getattr(out, "code", None))
    if answered and out.code == 200:
        a, b = talk([out, inc], 2.0)
        check(f"{label}: audio in both directions", a > 25 and b > 25, f"{a}/{b}")
        out.hangup()


def rollback_with_real_asterisk():
    """the helper's own code, run here with an Asterisk answer that hides one endpoint: the real files must come back and be reloaded"""
    real = Helper(STATE, "/etc/asterisk/fusionvoice", owner="asterisk")
    ask = real.ast
    real.ast = lambda cmd, timeout=30: "\n".join(x for x in ask(cmd, timeout).splitlines() if "Endpoint:  1003" not in x)
    before = {n: wiring.read(f"/etc/asterisk/fusionvoice/{n}") for n in ("pjsip.conf", "extensions.conf")}
    state_before = wiring.read(STATE)
    r = real.handle({"op": "ext.create", "name": "Refused"})
    check("a change Asterisk does not load is refused", r.get("ok") is False and "previous settings are back" in r.get("error", ""), r)
    check("rollback: files and state are as before", {n: wiring.read(f"/etc/asterisk/fusionvoice/{n}") for n in before} == before and wiring.read(STATE) == state_before)
    eps = sh("asterisk", "-rx", "pjsip show endpoints")
    check("rollback: Asterisk has the old extensions only", "Endpoint:  1001" in eps and "Endpoint:  1003" not in eps)


def groups_and_hours(one, two, bridge):
    """ring groups and office hours with real calls"""
    ok_op("add ring group 2001 (one after another)", "group.save", group={"number": "2001", "name": "Sales", "members": ["1001", "1002"], "strategy": "inorder", "seconds": 10})
    always = [{"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "00:00", "end": "23:59"}]
    hours = {"id": "office", "name": "Office", "periods": always, "open": "group:2001", "closed": "ext:1002"}
    ok_op("add office hours that are open now", "schedule.save", schedule=hours)
    ok_op("send other callers to the office hours", "inbound.save", rule={"id": "rest", "ring": [], "to": "time:office"})
    check("Asterisk loaded groups and hours", api("status").get("problems") == [])
    one.register()
    two.register()

    box = {}
    t = threading.Thread(target=lambda: box.update(c=bridge.call("s", timeout=40, headers=["X-Caller: +910000099999"])))
    t.start()
    first = one.incoming(10)
    check("open: the first member rings", first is not None)
    if first:
        first.ring()
    check("one after another: the second does not ring yet", two.incoming(3) is None)
    second = two.incoming(15)
    check("after the ring time the second member rings", second is not None and first is not None and first.cancelled.wait(5))
    if second:
        second.ring()
        second.answer()
    t.join(30)
    check("and can answer", getattr(box.get("c"), "code", None) == 200, getattr(box.get("c"), "code", None))
    if getattr(box.get("c"), "code", None) == 200:
        box["c"].hangup()

    ok_op("ring the group all together", "group.save", group={"number": "2001", "name": "Sales", "members": ["1001", "1002"], "seconds": 10, "no_answer": "busy"})
    box.clear()
    t = threading.Thread(target=lambda: box.update(c=bridge.call("s", timeout=40, headers=["X-Caller: +910000099999"])))
    t.start()
    a, b = one.incoming(10), two.incoming(5)
    check("all together: both members ring", a is not None and b is not None)
    for x in (a, b):
        if x:
            x.ring()
    t.join(30)
    check("nobody answers: the group's own choice (busy) is used", getattr(box.get("c"), "code", None) == 486, getattr(box.get("c"), "code", None))

    ok_op("make today a holiday", "schedule.save", schedule={**hours, "holidays": datetime.date.today().isoformat()})
    two_party("closed: goes to the closed destination", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    two_party("a phone can dial the group number", two, "2001", one)


def messages():
    return api("voicemail.list").get("messages", [])


def leave_message(call, label):
    check(f"{label}: voicemail answers", call.code == 200, call.code)
    if call.code != 200:
        return
    call.play(1.0)
    call.dtmf("#")               # skip the greeting
    call.play(2.5)
    call.play(6.0, 0x20)         # the message itself
    call.hangup()
    time.sleep(3)


def open_mailbox(phone, pin):
    """dial *97, type the PIN, choose "new messages", listen, hang up"""
    call = phone.call("*97")
    check("*97 answers", call.code == 200, call.code)
    if call.code != 200:
        return
    call.play(1.5)
    call.dtmf(pin + "#")
    call.play(7.0)
    call.dtmf("1")
    call.play(14.0)
    call.hangup()
    time.sleep(3)


class MailWatch:
    """the web service's watcher against the real helper; the mail itself is caught here (sending is tested in tests/test_watch.py)"""

    def __init__(self):
        sys.path.insert(0, "/opt/fusionvoice")
        from fusionvoice import watch
        self.got, folder = [], tempfile.mkdtemp()
        app = type("App", (), {"data_dir": folder, "helper": staticmethod(lambda req: api(**req))})()
        self.watch = watch.Watch(app, senders={"voicemail": lambda cfg, to, subject, body, audio: self.got.append((to, subject, audio))})
        self.watch.set("alerts", {"email": {"host": "smtp.example.com", "sender": "box@example.com"}})


def voicemail(one, two, bridge):
    """real messages: left by a phone and by an outside caller, played over the phone and over the helper, deleted"""
    pin = ok_op("switch voicemail on for 1001", "ext.update", ext="1001", voicemail=True).get("pin", "")
    check("a PIN is made and shown once", len(pin) == 6 and pin.isdigit() and pin not in json.dumps(api("get")), pin)
    ok_op("shorter ring time", "settings.save", settings={"ring_seconds": 10})
    one.register()
    two.register()
    check("Asterisk loaded the mailbox", api("status").get("problems") == [], api("status").get("problems"))
    one.notes.clear()
    while one.incoming(0.1):
        pass

    mail = MailWatch()
    ok_op("an e-mail address for 1001", "ext.update", ext="1001", email="owner@example.com")
    check("nothing to e-mail yet", mail.watch.forward_voicemail() == 0)

    leave_message(two.call("1001", timeout=45), "nobody answers 1001")
    got = messages()
    check("one new message from 1002", len(got) == 1 and got[0]["box"] == "1001" and got[0]["new"] and got[0]["from"] == "1002" and got[0]["seconds"] >= 4, got)
    for _ in range(40):
        if any("Messages-Waiting: yes" in n for n in one.notes):
            break
        time.sleep(1)
    check("the phone is told that a message is waiting", any("Messages-Waiting: yes" in n for n in one.notes), one.notes[-1:] if one.notes else "no notice")
    if got:
        m = got[0]
        audio = base64.b64decode(api("voicemail.audio", box=m["box"], folder=m["folder"], msg=m["msg"], time=m["time"]).get("data", ""))
        check("the web page can get the recording (WAV with sound)", audio[:4] == b"RIFF" and len(audio) > 40_000 and len(set(audio[44:4000])) >= 1, len(audio))
    sent = mail.watch.forward_voicemail()
    check("the new message is e-mailed once, with its recording",
          sent == 1 and mail.watch.forward_voicemail() == 0 and mail.got and mail.got[0][0] == "owner@example.com" and "from 1002" in mail.got[0][1]
          and mail.got[0][2][:4] == b"RIFF" and len(mail.got[0][2]) > 40_000, [sent, [(a, b, len(c)) for a, b, c in mail.got]])
    ok_op("no address any more", "ext.update", ext="1001", email="")
    check("call history says a message was left", any(c["result"] == "VOICEMAIL" for c in api("calls").get("calls", [])))

    open_mailbox(one, "000000" if pin != "000000" else "111111")
    check("a wrong PIN opens nothing", [x["new"] for x in messages()] == [True], messages())
    open_mailbox(one, pin)
    check("with the right PIN the message is heard", [x["new"] for x in messages()] == [False], messages())

    ok_op("incoming rule: ring 1002, then 1001's voicemail", "inbound.save", rule={"id": "rest", "ring": ["1002"], "seconds": 10, "no_answer": "vm:1001"})
    two.register()
    leave_message(bridge.call("s", timeout=45, headers=["X-Caller: +910000099999"]), "outside caller, nobody answers")
    got = messages()
    check("the outside caller's message is there with the number", len(got) == 2 and got[0]["from"] == "+910000099999" and got[0]["new"], got)

    old = got[-1]
    ok_op("delete the older message", "voicemail.delete", box=old["box"], folder=old["folder"], msg=old["msg"], time=old["time"])
    check("one message is left", [x["from"] for x in messages()] == ["+910000099999"], messages())
    new_pin = ok_op("new PIN", "ext.pin", ext="1001").get("pin", "")
    check("the new PIN differs and Asterisk accepts the file", new_pin != pin and api("status").get("problems") == [])


def ivr_menus(one, two, bridge):
    """IVR menu: custom greeting, DTMF choice reaches the right phone with two-way audio, wrong key falls back"""
    import io as _io, uuid as _uuid, wave as _wave
    ok_op("add an IVR menu", "ivr.save", ivr={"id": "main", "name": "Main menu", "timeout": 3, "retries": 0,
                                            "choices": [{"key": "1", "label": "Support", "to": "ext:1002"},
                                                        {"key": "2", "label": "Sales", "to": "ext:1001"}],
                                            "invalid": "ext:1001", "timeout_to": "ext:1001"})
    buf = _io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"\x10\x20" * 4000)                 # 0.5 s greeting tone
    tok = _uuid.uuid4().hex
    tpath = os.path.join("/var/lib/fusionvoice-transfer", tok + ".wav")
    with open(tpath, "wb") as f:
        f.write(buf.getvalue())
    sh("chown", "asterisk:fusionvoice", tpath)
    ok_op("upload a custom IVR greeting", "ivr.sound", id="main", name=tok)
    check("Asterisk loaded the IVR menu", api("status").get("problems") == [], api("status").get("problems"))
    ok_op("send incoming calls to the IVR menu", "inbound.save", rule={"id": "rest", "ring": [], "to": "ivr:main"})
    one.register(); two.register()
    while one.incoming(0.05) or two.incoming(0.05):
        pass

    # 1. press 1 -> rings 1002 (not 1001), answers, two-way audio
    call = bridge.call("s", timeout=30, headers=["X-Caller: +910000099999"])
    check("IVR answers the incoming call", call.code == 200, call.code)
    if call.code == 200:
        call.play(0.8)
        call.dtmf("1")
        inc = two.incoming(10)
        check("IVR choice 1 rings 1002", inc is not None)
        check("IVR choice 1 does not ring 1001", one.incoming(0.3) is None)
        if inc:
            inc.answer()
            a, b = talk([call, inc], 1.5)
            check("IVR routed call has audio both ways", a > 30 and b > 30, f"{a} {b}")
            inc.hangup()
        call.hangup()
        time.sleep(0.5)

    # 2. press 9 (invalid, retries=0) -> falls back to invalid destination (1001)
    while one.incoming(0.05) or two.incoming(0.05):
        pass
    call2 = bridge.call("s", timeout=30, headers=["X-Caller: +910000099999"])
    if call2.code == 200:
        call2.play(0.8)
        call2.dtmf("9")
        inc2 = one.incoming(10)
        check("IVR invalid key goes to fallback phone 1001", inc2 is not None)
        if inc2:
            inc2.hangup()
        call2.hangup()
        time.sleep(0.5)

    ok_op("restore incoming rule to ring 1001", "inbound.save", rule={"id": "rest", "ring": ["1001"], "seconds": 10})
    ok_op("delete the IVR menu", "ivr.delete", id="main")


def forwarding_and_recording(one, two, bridge):
    """DND + call forwarding (always, busy) + real MixMonitor call recording"""
    # 1. Forward always: inbound -> ext:1001 -> fwd_always ext:1002, with recording on 1002
    ok_op("send inbound to ext:1001", "inbound.save", rule={"id": "rest", "ring": [], "to": "ext:1001"})
    ok_op("forward 1001 always to 1002 and record 1002", "ext.update", ext="1001", fwd_always="ext:1002")
    ok_op("switch recording on for 1002", "ext.update", ext="1002", record=True)
    one.register(); two.register()
    two_party("forward always sends 1001 calls to 1002", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    time.sleep(1.0)
    recs = api("recordings.list").get("recordings", [])
    check("call recording saved as a non-empty WAV", len(recs) >= 1 and recs[0]["bytes"] > 1000 and recs[0]["seconds"] >= 1, recs[:2])
    if recs:
        wav = base64.b64decode(api("recordings.audio", file=recs[0]["file"]).get("data", ""))
        check("recording audio is readable WAV", wav[:4] == b"RIFF" and len(wav) > 1000, len(wav))
        ok_op("delete the recording", "recordings.delete", file=recs[0]["file"])

    ok_op("an incoming rule ticks 1001", "inbound.save", rule={"id": "rest", "ring": ["1001"], "seconds": 10})
    two_party("forward always also applies to a ticked rule", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    ok_op("stop forwarding and let the rule tick 1002", "ext.update", ext="1001", fwd_always="")
    ok_op("an incoming rule ticks the recorded phone", "inbound.save", rule={"id": "rest", "ring": ["1002"], "seconds": 10})
    before = len(api("recordings.list").get("recordings", []))
    two_party("a recorded phone rung by a rule", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    time.sleep(1.0)
    recs = api("recordings.list").get("recordings", [])
    check("that call is recorded too", len(recs) == before + 1 and recs[0]["kind"] == "in" and recs[0]["to"] == "1002", recs[:2])
    ok_op("send inbound to ext:1001 again", "inbound.save", rule={"id": "rest", "ring": [], "to": "ext:1001"})

    # 2. Do Not Disturb on 1001 with busy forward -> 1002
    ok_op("enable DND on 1001 with busy forward to 1002", "ext.update", ext="1001", fwd_always="", dnd=True, fwd_busy="ext:1002")
    two_party("DND forwards 1001 calls to busy target 1002", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    ok_op("restore incoming rule and clear 1001/1002 forwarding/recording", "inbound.save", rule={"id": "rest", "ring": ["1001"], "seconds": 10})
    ok_op("reset 1001/1002 forwarding and recording", "ext.update", ext="1001", dnd=False, fwd_busy="")
    ok_op("switch recording off on 1002", "ext.update", ext="1002", record=False)


def queues_and_conferences(one, two, bridge):
    """real app_queue call + real app_confbridge room (PIN + two-way audio + recording)"""
    # 1. Queue 3001 with agent 1002 -> inbound -> 1002 answers with two-way audio
    ok_op("add call queue 3001", "queue.save", queue={"number": "3001", "name": "Support", "members": ["1002"], "strategy": "ringall",
                                                      "timeout": 10, "max_wait": 30, "announce_pos": False, "no_answer": "busy"})
    ok_op("send inbound calls to queue 3001", "inbound.save", rule={"id": "rest", "ring": [], "to": "queue:3001"})
    one.register(); two.register()
    two_party("queue 3001 connects caller to agent 1002", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])

    ok_op("record the agent's phone", "ext.update", ext="1002", record=True)
    before = len(api("recordings.list").get("recordings", []))
    two_party("queue call to a recorded agent", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    time.sleep(1.0)
    recs = api("recordings.list").get("recordings", [])
    check("the agent's queue call is recorded", len(recs) == before + 1 and recs[0]["kind"] == "in" and recs[0]["to"] == "1002", recs[:2])
    ok_op("record the calling phone instead", "ext.update", ext="1002", record=False)
    ok_op("record 1001", "ext.update", ext="1001", record=True)
    before = len(recs)
    two_party("a recorded phone calls the queue", one, "3001", two)
    time.sleep(1.0)
    recs = api("recordings.list").get("recordings", [])
    check("the call it made is recorded once", len(recs) == before + 1 and recs[0]["to"] == "3001", recs[:2])
    ok_op("recording off again", "ext.update", ext="1001", record=False)
    ok_op("do not disturb on the agent", "ext.update", ext="1002", dnd=True)
    check("a do-not-disturb phone is no queue agent", "PJSIP/1002" not in sh("asterisk", "-rx", "queue show q-3001"))
    ok_op("do not disturb off", "ext.update", ext="1002", dnd=False)
    check("and is an agent again", "PJSIP/1002" in sh("asterisk", "-rx", "queue show q-3001"))

    ok_op("record the whole queue", "queue.save", queue={"number": "3001", "name": "Support", "members": ["1002"], "strategy": "ringall",
                                                         "timeout": 10, "max_wait": 30, "announce_pos": False, "record": True, "no_answer": "busy"})
    before = len(api("recordings.list").get("recordings", []))
    two_party("call into a recorded queue", bridge, "s", two, headers=["X-Caller: +910000099999"], silent=[one])
    time.sleep(1.0)
    recs = api("recordings.list").get("recordings", [])
    check("the recorded queue's call is recorded once", len(recs) == before + 1 and recs[0]["to"] == "q-3001" and recs[0]["seconds"] >= 1, recs[:2])

    # 2. Recorded conference room 4001 (open): two phones join and exchange audio, creates conf_4001-*.wav
    ok_op("add recorded conference room 4001", "conf.save", conf={"number": "4001", "name": "Team", "pin": "", "wait_music": False, "announce": False, "record": True})
    before = len(api("recordings.list").get("recordings", []))
    c1, c2 = one.call("4001"), two.call("4001")
    check("both phones join conference 4001", c1.code == 200 and c2.code == 200, (c1.code, c2.code))
    if c1.code == 200 and c2.code == 200:
        a, b = talk([c1, c2], 2.0)
        check("conference 4001 passes audio both ways", a > 30 and b > 30, f"{a} {b}")
    c1.hangup(); c2.hangup()
    time.sleep(1.5)
    recs = api("recordings.list").get("recordings", [])
    check("conference recording saved and listed", len(recs) == before + 1 and recs[0]["kind"] == "conf" and recs[0]["to"] == "4001", recs[:2])
    if recs and recs[0]["kind"] == "conf":
        ok_op("delete conference recording", "recordings.delete", file=recs[0]["file"])

    # 3. PIN-protected conference room 4002
    ok_op("add PIN conference room 4002", "conf.save", conf={"number": "4002", "name": "Private", "pin": "2468", "wait_music": False, "announce": False, "record": False})
    cp = one.call("4002")
    check("PIN conference answers", cp.code == 200, cp.code)
    if cp.code == 200:
        cp.play(1.0)
        cp.dtmf("2468#")
        time.sleep(1.5)
        check("caller entered PIN conference 4002", "4002" in sh("asterisk", "-rx", "confbridge list"))
        cp.hangup()
        time.sleep(0.5)

    ok_op("restore inbound rule to ring 1001", "inbound.save", rule={"id": "rest", "ring": ["1001"], "seconds": 10})
    ok_op("delete queue 3001 and conferences", "queue.delete", number="3001")
    ok_op("delete conference 4001", "conf.delete", number="4001")
    ok_op("delete conference 4002", "conf.delete", number="4002")


def main():
    if "--yes-this-is-a-test-machine" not in sys.argv or os.geteuid() != 0:
        sys.exit(__doc__)
    ip = sh("hostname", "-I").split()[0]
    check("helper service starts in its sandbox and answers", install(), sh("journalctl", "-u", UNIT, "-n", "8", "--no-pager")[-600:])
    st = os.stat(SOCK)
    check("socket is closed to other users (mode 0660)", st.st_mode & 0o007 == 0, oct(st.st_mode))
    check("the helper has no network port", UNIT not in sh("ss", "-lntupH"))

    a = ok_op("create extension 1001", "ext.create", name="Desk", who="test")
    b = ok_op("create extension 1002", "ext.create", name="Guest", outbound=False, who="test")
    server = (ip, 5060)
    one, two = Phone(ip, server, "1001", a.get("password", "")), Phone(ip, server, "1002", b.get("password", ""))
    bridge = Phone("127.0.0.1", ("127.0.0.1", 5060), port=5099)
    provider = Phone("127.0.0.2", ("127.0.0.1", 5060), port=5098)
    provider.accounts = {"acct1": SECRET}
    phones = [one, two, bridge, provider]
    try:
        check("both phones register with the new passwords", one.register() == 200 and two.register() == 200)
        r = ok_op("status", "status")
        check("status: 2 of 2 phones registered, no problems", r.get("phones") == {"total": 2, "registered": 2} and r.get("problems") == [], r)

        ok_op("add a provider trunk (registers with a password)", "trunk.save",
              trunk={"id": "provider", "host": "127.0.0.2", "port": 5098, "username": "acct1", "secret": SECRET})
        ok_op("add a local bridge trunk", "trunk.save", trunk={"id": "line", "kind": "bridge", "port": 5099, "caller_header": "X-Caller"})
        for _ in range(20):
            r = api("status")
            reg = {t["id"]: t["registration"] for t in r.get("trunks", [])}.get("provider")
            if reg == "Registered":
                break
            time.sleep(1)
        check("the trunk registered at the provider with its password", reg == "Registered" and "acct1" in provider.registered, reg)
        check("the configuration never returns the trunk secret or digests", SECRET not in json.dumps(api("get")) and "md5" not in json.dumps(api("get")))

        ok_op("inbound rule: listed caller rings 1002", "inbound.save", rule={"id": "vip", "callers": [LISTED], "ring": ["1002"], "seconds": 10})
        ok_op("inbound rule: everyone else rings 1001", "inbound.save", rule={"id": "rest", "ring": ["1001"], "seconds": 10})
        ok_op("outbound rule: 0... over the bridge", "outbound.save", rule={"id": "local", "pattern": "_0X.", "trunk": "line"})
        ok_op("outbound rule: 9... over the provider", "outbound.save", rule={"id": "world", "pattern": "_9X.", "strip": 1, "trunk": "provider"})
        check("a rule change does not drop registrations", api("status").get("phones", {}).get("registered") == 2)
        one.register()
        two.register()
        two_party("call between extensions (broad patterns present)", one, "1002", two)
        two_party("outgoing over the bridge", one, "0123456789", bridge)
        two_party("outgoing over the provider", one, "95551234567", provider)
        two_party("incoming, listed caller", bridge, "s", two, headers=[f"X-Caller: {LISTED}"], silent=[one])
        two_party("incoming, other caller", bridge, "s", one, headers=["X-Caller: +910000099999"], silent=[two])
        two_party("incoming, a caller number with stray quotes is not taken for a listed one", bridge, "s", one,
                  headers=['X-Caller: +910000099999" | "1" = "1'], silent=[two])
        two_party("incoming from the provider", provider, "s", one, silent=[two])

        groups_and_hours(one, two, bridge)

        voicemail(one, two, bridge)

        ivr_menus(one, two, bridge)

        forwarding_and_recording(one, two, bridge)

        queues_and_conferences(one, two, bridge)

        rollback_with_real_asterisk()

        r = api("outbound.save", rule={"id": "dup", "pattern": "_0X.", "trunk": "line"})
        check("a second rule with the same pattern is refused", r.get("ok") is False, r)
        r = api("outbound.save", rule={"id": "brk", "pattern": "_[12X", "trunk": "line"})
        check("a broken pattern is refused", r.get("ok") is False, r)
        check("a trunk in use cannot be deleted", "used by" in api("trunk.delete", id="line").get("error", ""))

        calls = api("calls").get("calls", [])
        kinds = {c["kind"] for c in calls}
        check("call history shows incoming, outgoing and internal", {"incoming", "outgoing", "internal"} <= kinds, sorted(kinds))
        log = api("log", lines=200).get("lines")
        check("log is readable and holds no secrets", isinstance(log, list) and not any(SECRET in x for x in log))

        r = ok_op("a bridge that uses its own port, as the Jio preset does", "trunk.save",
                  trunk={"id": "line", "kind": "bridge", "port": 5099, "caller_header": "X-Caller", "listen_port": 5560})
        check("the extra port asks for a restart", r.get("restart_needed") is True, r)
        ok_op("restart for the extra port", "restart")
        time.sleep(3)
        listening = sh("ss", "-lun")
        check("the box listens on 5560 for itself only", "127.0.0.1:5560" in listening and "0.0.0.0:5560" not in listening)
        one.register(); two.register()
        usual, bridge.server = bridge.server, ("127.0.0.1", 5560)
        two_party("incoming through the extra port", bridge, "s", one, headers=["X-Caller: +910000099999"], silent=[two])
        bridge.server = usual
        r = ok_op("change the SIP port", "settings.save", settings={"sip_port": 5080})
        check("a port change asks for a restart", r.get("restart_needed") is True, r)
        ok_op("restart Asterisk through the helper", "restart")
        time.sleep(2)
        moved = Phone(ip, (ip, 5080), "1001", a.get("password", ""))
        phones.append(moved)
        check("phones register on the new port", moved.register() == 200)
        check("state file is private", os.stat(STATE).st_mode & 0o077 == 0)
    finally:
        for p in phones:
            p.close()
        sh("systemctl", "stop", UNIT)
    print(f"== {sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
