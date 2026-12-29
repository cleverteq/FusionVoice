import base64
import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "engine"))
from fusionvoice import astinfo as A      # noqa: E402
from fusionvoice import rules as R        # noqa: E402
from fusionvoice import wiring            # noqa: E402
from fusionvoice.helper import Helper, PJSIP_RELOAD     # noqa: E402


class FakeAsterisk:
    """answers like Asterisk would after loading the files that are on disk; `refuse` makes it drop an endpoint"""

    def __init__(self, gen_dir):
        self.gen_dir, self.cmds, self.up, self.refuse = gen_dir, [], True, None

    def read(self, name):
        try:
            with open(os.path.join(self.gen_dir, name), encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def __call__(self, cmd, timeout=30):
        self.cmds.append(cmd)
        if not self.up:
            return "Unable to connect to remote asterisk"
        if cmd == "core show uptime seconds":
            return "System uptime: 42\n"
        if cmd == "pjsip show endpoints":
            names = re.findall(r"\[([a-z0-9-]+)\]\ntype=endpoint", self.read("pjsip.conf"))
            return "".join(f" Endpoint:  {n}   Unavailable   0 of inf\n" for n in names if n != self.refuse)
        if cmd == "voicemail show users for fusionvoice":
            return "".join(f"fusionvoice {n}  Name  0\n" for n in re.findall(r"(?m)^([0-9]{4}) =>", self.read("voicemail.conf")) if n != self.refuse)
        if cmd.startswith("dialplan show "):
            want, inside, n = cmd.split()[-1], False, 0
            for line in self.read("extensions.conf").splitlines():
                m = re.match(r"^\[([^\]]+)\]", line)
                if m:
                    inside = m.group(1) == want
                elif inside and (line.startswith("exten =>") or line.startswith(" same =>")):
                    n += 1
            return f"-= 1 extension ({n} priorities) in 1 context. =-\n"
        return ""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gen = os.path.join(self.tmp.name, "gen")
        os.mkdir(self.gen)
        for name, text in wiring.generated(R.clean_state({})).items():      # the installer writes these first
            wiring.write(os.path.join(self.gen, name), text)
        self.fake = FakeAsterisk(self.gen)
        self.h = Helper(os.path.join(self.tmp.name, "state.json"), self.gen, ast=self.fake, settle=0,
                        cdr_path=os.path.join(self.tmp.name, "Master.csv"), log_path=os.path.join(self.tmp.name, "messages.log"),
                        vm_dir=os.path.join(self.tmp.name, "voicemail"), update_status=os.path.join(self.tmp.name, "status.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def ok(self, op, **kw):
        r = self.h.handle({"op": op, **kw})
        self.assertTrue(r["ok"], r)
        return r

    def no(self, op, **kw):
        r = self.h.handle({"op": op, **kw})
        self.assertFalse(r["ok"], r)
        return r["error"]

    def state_text(self):
        with open(self.h.state_path, encoding="utf-8") as f:
            return f.read()

    def setup_system(self):
        self.ok("ext.create", name="Desk")
        self.ok("ext.create", name="Guest", outbound=False)
        self.ok("trunk.save", trunk={"id": "provider", "host": "sip.example.com", "username": "u1", "secret": "Trunk.secret1"})
        self.ok("inbound.save", rule={"id": "everyone", "ring": ["1001", "1002"]})
        self.ok("outbound.save", rule={"id": "all", "pattern": "_X.", "trunk": "provider"})


class Changes(Base):
    def test_password_once_never_stored_never_listed(self):
        r = self.ok("ext.create", name="Desk")
        self.assertEqual(r["ext"], "1001")
        self.assertNotIn(r["password"], self.state_text())
        self.assertIn(R.md5_cred("1001", r["password"]), self.fake.read("pjsip.conf"))
        got = self.ok("get")
        self.assertNotIn("md5", json.dumps(got))
        r2 = self.ok("ext.password", ext="1001")
        self.assertNotEqual(r2["password"], r["password"])

    def test_trunk_secret_is_hidden_and_not_sent_elsewhere(self):
        self.setup_system()
        got = self.ok("get")
        self.assertNotIn("Trunk.secret1", json.dumps(got))
        self.assertTrue(got["trunks"][0]["has_secret"])
        self.ok("trunk.save", trunk={"id": "provider", "host": "sip.example.com", "username": "u2"})       # same server: secret kept
        self.assertIn("password=Trunk.secret1", self.fake.read("pjsip.conf"))
        self.no("trunk.save", trunk={"id": "provider", "host": "evil.example.net", "username": "u2"})       # other server: must be typed again
        self.assertIn("sip.example.com", self.fake.read("pjsip.conf"))

    def test_only_what_changed_is_reloaded(self):
        self.setup_system()
        self.fake.cmds.clear()
        self.ok("inbound.save", rule={"id": "everyone", "ring": ["1001"]})
        self.assertIn("dialplan reload", self.fake.cmds)
        self.assertNotIn(PJSIP_RELOAD, self.fake.cmds)                      # phones keep their registration
        self.fake.cmds.clear()
        r = self.ok("settings.save", settings={"rtp_start": 10000, "rtp_end": 10400})
        self.assertEqual(r["changed"], ["rtp.conf"])
        self.assertFalse(r["restart_needed"])
        self.assertTrue(self.ok("settings.save", settings={"sip_port": 5080})["restart_needed"])

    def test_refused_change_rolls_back(self):
        self.setup_system()
        before_state, before_pjsip, before_plan = self.state_text(), self.fake.read("pjsip.conf"), self.fake.read("extensions.conf")
        self.fake.refuse = "1003"
        err = self.no("ext.create", name="Broken")
        self.assertIn("previous settings are back", err)
        self.assertEqual((self.state_text(), self.fake.read("pjsip.conf"), self.fake.read("extensions.conf")), (before_state, before_pjsip, before_plan))

    def test_an_unknown_reload_command_is_not_silently_ignored(self):
        self.setup_system()
        before = self.state_text()
        real = self.h.ast
        self.h.ast = lambda cmd, timeout=30: "No such command 'x'" if cmd == PJSIP_RELOAD else real(cmd, timeout)
        self.assertIn("does not know", self.no("trunk.save", trunk={"id": "provider", "host": "sip.example.com", "username": "u9"}))
        self.assertEqual(self.state_text(), before)

    def test_nothing_changes_when_asterisk_is_down(self):
        self.setup_system()
        before = self.state_text()
        self.fake.up = False
        self.assertIn("not running", self.no("ext.create", name="X"))
        self.assertEqual(self.state_text(), before)
        self.assertFalse(self.ok("status")["asterisk"]["up"])

    def test_refusals(self):
        self.setup_system()
        self.assertIn("used by the rules", self.no("trunk.delete", id="provider"))
        self.no("inbound.save", rule={"id": "bad", "ring": ["1099"]})
        self.no("outbound.save", rule={"id": "bad", "pattern": "_.", "trunk": "provider"})
        self.no("outbound.save", rule={"id": "bad", "pattern": "_X.", "trunk": "nope"})
        self.assertIn("already uses", self.no("outbound.save", rule={"id": "twice", "pattern": "_X.", "trunk": "provider"}))
        self.no("ext.create", name='a"\n[x]')
        self.no("ext.create", name="ok", outbound="yes")
        self.no("ext.create", ext="1001", name="dup")
        self.no("settings.save", settings={"ring_seconds": 7})
        self.no("settings.save", settings={"nonsense": 1})
        self.no("inbound.order", ids=["everyone", "everyone"])
        self.assertEqual(self.no("shell", cmd="id"), "unknown operation")
        self.assertEqual(self.h.handle("junk")["ok"], False)

    def test_delete_and_order(self):
        self.setup_system()
        self.ok("ext.delete", ext="1002")
        self.assertEqual(self.ok("get")["inbound"][0]["ring"], ["1001"])
        self.ok("inbound.save", rule={"id": "vip", "callers": "+910000012345", "ring": ["1001"]})
        self.ok("inbound.order", ids=["vip", "everyone"])
        self.assertEqual([r["id"] for r in self.ok("get")["inbound"]], ["vip", "everyone"])
        self.ok("inbound.delete", id="vip")
        self.ok("outbound.delete", id="all")
        self.ok("trunk.delete", id="provider")

    def test_logs_and_calls(self):
        with open(self.h.log_path, "w", encoding="utf-8") as f:
            f.write("x\n[t] NOTICE Authorization: Digest username=1001, response=abcdef\npassword=hunter22 ok\n")
        lines = self.ok("log", lines=5)["lines"]
        self.assertNotIn("abcdef", "".join(lines))
        self.assertNotIn("hunter22", "".join(lines))
        row = '"","1001","1002","fusionvoice-phone","c","PJSIP/1001-1","PJSIP/1002-2","Dial","x","2026-01-01 10:00:00","","2026-01-01 10:00:09",9,4,"ANSWERED","D","u",""\n'
        out = row.replace("PJSIP/1002-2", "PJSIP/provider-3")
        inc = row.replace("fusionvoice-phone", "fusionvoice-inbound").replace("PJSIP/1001-1", "PJSIP/provider-9")
        with open(self.h.cdr_path, "w", encoding="utf-8") as f:
            f.write(row + out + inc + "broken line\n")
        self.assertEqual([c["kind"] for c in self.ok("calls")["calls"]], ["incoming", "outgoing", "internal"])


class GroupsAndHours(Base):
    HOURS = {"id": "office", "periods": [{"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "17:00"}], "holidays": "2030-01-01, 2030-12-25"}

    def build(self):
        self.setup_system()
        self.ok("group.save", group={"number": "2001", "name": "Sales", "members": ["1001", "1002"], "strategy": "inorder", "seconds": 10})
        self.ok("schedule.save", schedule={**self.HOURS, "open": "group:2001", "closed": "ext:1001"})
        self.ok("inbound.save", rule={"id": "main", "ring": [], "to": "time:office"})

    def test_dialplan(self):
        self.build()
        dp = self.fake.read("extensions.conf")
        self.assertIn("exten => 2001,1,NoOp(Ring group 2001)", dp)
        self.assertIn(" same => n,Dial(PJSIP/1001,10)\n same => n,Dial(PJSIP/1002,10)\n", dp)
        self.assertIn("[fusionvoice-time-office]", dp)
        self.assertIn("GotoIfTime(09:00-17:00,mon&tue&wed&thu&fri,*,*?open)", dp)
        self.assertIn('"2030-12-25"]?closed)', dp)
        self.assertIn("n(open),Goto(fusionvoice-local,2001,1)", dp)
        self.assertIn("Goto(fusionvoice-time-office,s,1)", dp)
        self.ok("group.save", group={"number": "2001", "name": "Sales", "members": ["1001", "1002"], "no_answer": "busy"})
        self.assertIn("Dial(PJSIP/1001&PJSIP/1002,20)\n same => n,Busy(20)", self.fake.read("extensions.conf"))

    def test_used_things_cannot_vanish(self):
        self.build()
        self.assertIn("still used by", self.no("group.delete", number="2001"))
        self.assertIn("still used by", self.no("schedule.delete", id="office"))
        self.assertIn("still used by", self.no("ext.delete", ext="1001"))
        self.assertIn("still used by", self.no("ext.update", ext="1001", enabled=False))
        self.ok("inbound.delete", id="main")
        self.ok("schedule.delete", id="office")
        self.ok("group.delete", number="2001")
        self.ok("ext.delete", ext="1002")

    def test_refusals(self):
        self.build()
        self.assertIn("back to itself", self.no("group.save", group={"number": "2001", "members": [], "no_answer": "time:office"}))
        self.no("group.save", group={"number": "2001", "members": [], "no_answer": "group:2001"})
        self.no("group.save", group={"number": "1001", "members": []})
        self.no("group.save", group={"number": "2002", "members": ["1099"]})
        self.no("group.save", group={"number": "2002", "members": [], "no_answer": "ext:1099"})
        self.no("ext.create", ext="2001", name="clash")
        for bad in ({"days": [], "start": "09:00", "end": "17:00"}, {"days": ["mon"], "start": "17:00", "end": "09:00"}, {"days": ["mon"], "start": "9", "end": "17:00"}):
            self.no("schedule.save", schedule={"id": "x1", "periods": [bad]})
        self.no("schedule.save", schedule={**self.HOURS, "holidays": "2030-13-01"})


class Voicemail(Base):
    def put(self, ext, folder, n, when, caller='"Ann" <+910000012345>'):
        path = os.path.join(self.h.vm_dir, "fusionvoice", ext, folder)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, f"msg{n:04d}.txt"), "w", encoding="utf-8") as f:
            f.write(f"[message]\ncallerid={caller}\norigtime={when}\nduration=7\n")
        with open(os.path.join(path, f"msg{n:04d}.wav"), "wb") as f:
            f.write(b"RIFF" + str(when).encode())
        return path

    def test_pin_shown_once_and_dialplan(self):
        r = self.ok("ext.create", name="Desk", voicemail=True)
        self.assertRegex(r["pin"], r"^[0-9]{6}$")
        self.assertIn(f"1001 => {r['pin']},Desk", self.fake.read("voicemail.conf"))
        self.assertIn("mailboxes=1001@fusionvoice\n", self.fake.read("pjsip.conf"))
        dp = self.fake.read("extensions.conf")
        self.assertIn("exten => *97,1,Answer()", dp)
        self.assertIn("VoiceMailMain(${CHANNEL(endpoint)}@fusionvoice)", dp)
        self.assertIn(" same => n,Goto(fusionvoice-vm,1001,1)", dp)
        self.assertIn('exten => 1001,1,VoiceMail(1001@fusionvoice,${IF($["${DIALSTATUS}" = "BUSY"]?b:u)})', dp)
        self.assertNotIn(r["pin"], json.dumps(self.ok("get")))
        new = self.ok("ext.pin", ext="1001")["pin"]
        self.assertNotEqual(new, r["pin"])
        off = self.ok("ext.update", ext="1001", voicemail=False)
        self.assertNotIn("pin", off)
        self.assertNotIn("1001 =>", self.fake.read("voicemail.conf"))
        self.assertNotIn("*97", self.fake.read("extensions.conf"))
        self.no("ext.pin", ext="1001")
        self.ok("ext.create", name="Plain")                               # without voicemail: no PIN
        self.assertNotIn("vm_pin\": \"1", self.state_text().split("Plain")[1])

    def test_voicemail_as_a_destination(self):
        self.ok("ext.create", name="Desk", voicemail=True)
        self.ok("inbound.save", rule={"id": "night", "ring": [], "to": "vm:1001"})
        self.assertIn("Goto(fusionvoice-vm,1001,1)", self.fake.read("extensions.conf"))
        self.assertIn("still used by", self.no("ext.update", ext="1001", voicemail=False))
        self.assertIn("still used by", self.no("ext.delete", ext="1001"))

    def test_list_play_delete_and_renumber(self):
        self.ok("ext.create", name="Desk", voicemail=True)
        folder = self.put("1001", "INBOX", 0, 1000)
        self.put("1001", "INBOX", 1, 2000, caller='"Unknown" <Unknown>')
        self.put("1001", "INBOX", 2, 3000)
        self.put("1001", "Old", 0, 500)
        rows = self.ok("voicemail.list")["messages"]
        self.assertEqual([(m["time"], m["new"]) for m in rows], [(3000, True), (2000, True), (1000, True), (500, False)])
        self.assertEqual((rows[0]["from"], rows[1]["from"], rows[0]["seconds"]), ("+910000012345", "", 7))
        audio = self.ok("voicemail.audio", box="1001", folder="INBOX", msg="msg0001", time=2000)["data"]
        self.assertEqual(base64.b64decode(audio), b"RIFF2000")
        for bad in ({"box": "1001", "folder": "..", "msg": "msg0000", "time": 1000}, {"box": "1001", "folder": "INBOX", "msg": "../x", "time": 1000},
                    {"box": "..", "folder": "INBOX", "msg": "msg0000", "time": 1000}, {"box": "1009", "folder": "INBOX", "msg": "msg0000", "time": 1000}):
            self.no("voicemail.audio", **bad)
        self.assertIn("changed", self.no("voicemail.delete", box="1001", folder="INBOX", msg="msg0000", time=999))
        self.ok("voicemail.delete", box="1001", folder="INBOX", msg="msg0000", time=1000)
        self.assertEqual(sorted(os.listdir(folder)), ["msg0000.txt", "msg0000.wav", "msg0001.txt", "msg0001.wav"])     # no gap
        self.assertEqual([m["time"] for m in self.ok("voicemail.list")["messages"]], [3000, 2000, 500])

    def test_messages_never_pass_to_a_new_owner(self):
        self.ok("ext.create", name="Old", voicemail=True)
        self.put("1001", "INBOX", 0, 1000)
        self.ok("ext.delete", ext="1001")
        self.assertFalse(os.path.exists(os.path.join(self.h.vm_dir, "fusionvoice", "1001")))
        self.put("1001", "INBOX", 0, 1000)                                 # left behind by something else
        self.ok("ext.create", name="New", voicemail=True)
        self.assertEqual(self.ok("voicemail.list")["messages"], [])


class UpdateRequests(Base):
    def test_the_helper_only_leaves_a_word(self):
        self.assertEqual(self.ok("update.status")["update"], {"configured": False})
        self.assertIn("not installed", self.no("update.install"))
        with open(self.h.update_status, "w", encoding="utf-8") as f:
            f.write('{"current": "0.1.0", "configured": true}')
        self.assertEqual(self.ok("update.status")["update"]["current"], "0.1.0")
        for op, word in (("update.check", "check"), ("update.install", "install")):
            self.ok(op, url="https://evil.example", file="/etc/passwd")          # nothing else of the request is used
            with open(self.h.update_request, encoding="ascii") as f:
                self.assertEqual(f.read(), word + "\n")

    def test_update_address_and_provider_addresses(self):
        with open(self.h.update_status, "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertIn("https://", self.no("update.source", url="http://example.com/x"))
        self.ok("update.source", url="https://updates.example.com/fv/", auto=True)
        with open(self.h.update_request, encoding="ascii") as f:
            self.assertEqual(f.read(), "source on https://updates.example.com/fv/\n")
        os.remove(self.h.update_request)
        for bad in (["0.0.0.0/0"], ["10.0.0.0/8"], ["203.0.113.5/24"], ["127.0.0.1"], ["example.com"]):
            self.no("settings.save", settings={"provider_nets": bad})
        self.assertFalse(os.path.exists(self.h.update_request))
        self.ok("settings.save", settings={"provider_nets": ["203.0.113.0/24", "198.51.100.7"]})
        with open(self.h.update_request, encoding="ascii") as f:
            self.assertEqual(f.read(), "network\n")

    def test_factory_reset_and_going_back_a_version(self):
        with open(self.h.update_status, "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertIn("ERASE", self.no("factory.reset"))
        self.assertIn("ERASE", self.no("factory.reset", confirm="erase"))
        self.assertFalse(os.path.exists(self.h.update_request))
        for op, extra, word in (("factory.reset", {"confirm": "ERASE"}, "factory-reset\n"), ("update.previous", {}, "previous\n")):
            self.ok(op, **extra)
            with open(self.h.update_request, encoding="ascii") as f:
                self.assertEqual(f.read(), word)
            os.remove(self.h.update_request)

    def test_changing_a_phone_port_asks_to_open_the_firewall(self):
        with open(self.h.update_status, "w", encoding="utf-8") as f:
            f.write("{}")
        self.ok("settings.save", settings={"ring_seconds": 20})
        self.assertFalse(os.path.exists(self.h.update_request))
        self.ok("settings.save", settings={"sip_port": 5080})
        with open(self.h.update_request, encoding="ascii") as f:
            self.assertEqual(f.read(), "network\n")


class Parsers(unittest.TestCase):
    def test_contacts_registrations_priorities(self):
        c = A.contacts("  Contact:  1001/sip:1001@192.0.2.5:5061;x=1  abc123 Avail       12.345\n")
        self.assertEqual(c["1001"], {"host": "192.0.2.5", "port": 5061, "status": "Avail", "rtt_ms": 12.3})
        self.assertEqual(A.registrations(" provider-reg/sip:sip.example.com:5060   provider-auth   Registered   (exp. 3000s)\n"), {"provider": "Registered"})
        self.assertEqual(A.priorities("-= 4 extensions (15 priorities) in 1 context. =-"), 15)
        self.assertEqual(A.priorities("-= 1 extension (1 priority) in 1 context. =-"), 1)
        self.assertIsNone(A.priorities("There is no existence of 'x' context"))
        self.assertEqual(A.endpoints(" Endpoint:  <Endpoint/CID.....>  <State>\n Endpoint:  1001/1001   Not in use\n"), {"1001"})


class Menus(Base):
    def _wav(self, rate=8000):
        import io as _io, wave as _wave
        buf = _io.BytesIO()
        with _wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x00\x00" * 400)
        return buf.getvalue()

    def test_ivr_crud_sound_and_protections(self):
        import uuid
        self.ok("ext.create", name="Sales")
        self.ok("ivr.save", ivr={"id": "main", "name": "Main", "choices": [{"key": "1", "label": "Sales", "to": "ext:1001"}],
                                  "invalid": "hangup", "timeout_to": "ext:1001"})
        self.assertIn("Goto(fusionvoice-local,1001,1)", self.fake.read("extensions.conf"))
        # cannot set greeting=custom before uploading
        self.assertIn("Upload", self.no("ivr.save", ivr={"id": "main", "name": "Main", "greeting": "custom", "choices": []}))
        # upload valid WAV
        os.makedirs(self.h.transfer_dir, exist_ok=True)
        tok = uuid.uuid4().hex
        with open(os.path.join(self.h.transfer_dir, tok + ".wav"), "wb") as f:
            f.write(self._wav())
        self.ok("ivr.sound", id="main", name=tok)
        self.assertFalse(os.path.exists(os.path.join(self.h.transfer_dir, tok + ".wav")))
        self.assertIn("ivr-main", self.fake.read("extensions.conf"))
        self.assertTrue(base64.b64decode(self.ok("ivr.sound.get", id="main")["data"]).startswith(b"RIFF"))
        # cannot delete extension while menu sends calls to it
        self.assertIn("still used by", self.no("ext.delete", ext="1001"))
        # cannot create a self-loop
        self.assertIn("back to itself", self.no("ivr.save", ivr={"id": "main", "name": "Main", "greeting": "custom",
                                                                 "choices": [{"key": "9", "label": "Loop", "to": "ivr:main"}]}))
        # delete menu removes sound file too
        self.ok("ivr.delete", id="main")
        self.assertFalse(os.path.exists(os.path.join(self.h.sounds_dir, "ivr-main.wav")))
        self.ok("ext.delete", ext="1001")

    def test_wizard_apply_creates_phones_menu_and_rules_at_once(self):
        r = self.ok("wizard.apply", phones=[{"name": "Reception", "voicemail": True}, {"name": "Office", "voicemail": False}],
                    trunk={"kind": "bridge", "name": "Line", "host": "127.0.0.1", "port": 5070},
                    inbound="ivr", outbound={"name": "Mobiles", "pattern": "_[6-9]XXXXXXXXX"})
        self.assertEqual([p["ext"] for p in r["phones"]], ["1001", "1002"])
        self.assertTrue(len(r["phones"][0]["password"]) >= 20 and len(r["phones"][0]["pin"]) == 6)
        dp = self.fake.read("extensions.conf")
        self.assertIn("[fusionvoice-ivr-welcome]", dp)
        self.assertIn("Goto(fusionvoice-ivr-welcome,s,1)", dp)
        self.assertIn("_[6-9]XXXXXXXXX", dp)

    def test_forwarding_loop_protection_and_recordings_ops(self):
        import io as _io, wave as _wave
        self.ok("ext.create", name="One")
        self.ok("ext.create", name="Two")
        self.ok("ext.update", ext="1001", fwd_always="ext:1002")
        self.assertIn("still used by", self.no("ext.delete", ext="1002"))
        self.assertIn("back to itself", self.no("ext.update", ext="1002", fwd_noanswer="ext:1001"))
        self.ok("ext.update", ext="1001", fwd_always="")
        os.makedirs(self.h.rec_dir, exist_ok=True)
        fname = "rec_20261224-120000_int_1001_1002_173504.wav"
        buf = _io.BytesIO()
        with _wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x10\x20" * 8000)
        with open(os.path.join(self.h.rec_dir, fname), "wb") as f:
            f.write(buf.getvalue())
        rows = self.ok("recordings.list")["recordings"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["from"], rows[0]["to"], rows[0]["seconds"]), ("1001", "1002", 1))
        self.assertTrue(base64.b64decode(self.ok("recordings.audio", file=fname)["data"]).startswith(b"RIFF"))
        self.no("recordings.audio", file="../evil.wav")
        self.ok("recordings.delete", file=fname)
        self.assertEqual(self.ok("recordings.list")["recordings"], [])

    def test_queues_and_conferences_crud_and_number_uniqueness(self):
        self.ok("ext.create", name="Agent")
        self.ok("queue.save", queue={"number": "3001", "name": "Support", "members": ["1001"], "no_answer": "ext:1001"})
        self.assertIn("[q-3001]", self.fake.read("queues.conf"))
        self.ok("conf.save", conf={"number": "4001", "name": "Meeting", "pin": "1234", "record": True})
        self.assertIn("[conf-4001-bridge]", self.fake.read("confbridge.conf"))
        self.assertIn("still used by", self.no("ext.delete", ext="1001"))
        self.assertIn("already in use", self.no("conf.save", conf={"number": "3001", "name": "Dup"}))
        self.assertIn("already in use", self.no("queue.save", queue={"number": "1001", "name": "Dup", "members": []}))
        self.ok("queue.delete", number="3001")
        self.ok("conf.delete", number="4001")
        self.ok("ext.delete", ext="1001")


if __name__ == "__main__":
    unittest.main()
