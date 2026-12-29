import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "engine"))
from fusionvoice import rules as R   # noqa: E402


def sample():
    return R.clean_state({
        "extensions": [
            {"ext": "1001", "name": "Desk", "device": "Zoiper", "md5": "a" * 32, "outbound": True},
            {"ext": "1002", "name": "Guest", "device": "Zoiper", "md5": "b" * 32, "outbound": False},
            {"ext": "1003", "name": "Off", "device": "Zoiper", "md5": "c" * 32, "enabled": False}],
        "trunks": [{"id": "provider", "name": "Provider", "kind": "sip", "host": "sip.example.com", "port": 5060, "username": "acct1", "secret": "S3cret.value!"},
                   {"id": "bridge1", "name": "Local bridge", "kind": "bridge", "caller_header": "X-Caller"}],
        "inbound": [{"id": "guest", "name": "Guest calls", "callers": ["+91 90000 12345"], "ring": ["1001", "1002"]},
                    {"id": "default", "name": "Everyone", "ring": ["1001"], "seconds": 20, "no_answer": "busy"}],
        "outbound": [{"id": "mobile", "name": "Mobile", "pattern": "_[6-9]XXXXXXXXX", "prepend": "0", "trunk": "bridge1"},
                     {"id": "world", "name": "World", "pattern": "_00.", "strip": 2, "prepend": "+", "trunk": "provider"}]})


class Checks(unittest.TestCase):
    def test_extension_and_labels(self):
        self.assertEqual(R.check_ext("1001"), "1001")
        for bad in ("1000", "12", "abcd", "10010", "0999", None):
            with self.assertRaises(R.RuleError):
                R.check_ext(bad)
        for bad in ('Evil"\n[x]', "a;b", "", "x" * 40, "-lead", "a/b", "a#b"):
            with self.assertRaises(R.RuleError):
                R.check_label(bad, "Name")

    def test_callers(self):
        self.assertEqual(R.check_callers("+91 90000 12345"), ["+919000012345"])
        self.assertEqual(R.check_callers(["09000012345", "9000012345"]), ["09000012345", "9000012345"])
        self.assertEqual(R.check_callers(""), [])
        for bad in ("12", "abc", ["+9190000123451234"], "0"):
            with self.assertRaises(R.RuleError):
                R.check_callers(bad)
        self.assertEqual(R.caller_tail("+919000012345"), "9000012345")
        self.assertEqual(R.caller_tail("+1234567"), "1234567")

    def test_trunk_rules(self):
        t = R.check_trunk({"id": "p1", "host": "sip.example.com", "username": "u1", "secret": "longenough1"})
        self.assertEqual((t["kind"], t["port"], t["register"]), ("sip", 5060, True))
        for bad in ({"id": "p1", "host": "bad host", "username": "u", "secret": "longenough1"},
                    {"id": "p1", "host": "h.example", "username": "u", "secret": "short"},
                    {"id": "p1", "host": "h.example", "username": "u", "secret": "has;semi-colon1"},
                    {"id": "P1", "host": "h.example", "username": "u", "secret": "longenough1"},
                    {"id": "p1", "kind": "other", "host": "h.example"},
                    {"id": "p1", "host": "h.example", "username": "u\n", "secret": "longenough1"}):
            with self.assertRaises(R.RuleError):
                R.check_trunk(bad)
        kept = R.check_trunk({"id": "p1", "host": "h.example", "username": "u"}, keep_secret="keptsecret1")
        self.assertEqual(kept["secret"], "keptsecret1")           # editing a trunk without retyping its secret
        b = R.check_trunk({"id": "b1", "kind": "bridge"})
        self.assertEqual((b["host"], b["port"], b["secret"]), ("127.0.0.1", 5070, ""))

    def test_patterns_and_rules(self):
        for ok in ("_[6-9]XXXXXXXXX", "911", "_00.", "_+X."):
            R.check_pattern(ok)
        for bad in ("_.", "_!", "", "_X;", "a b", "_${EXTEN}", "x" * 40, "_X\nX"):
            with self.assertRaises(R.RuleError):
                R.check_pattern(bad)
        with self.assertRaises(R.RuleError):
            R.check_outbound_rule({"id": "o1", "pattern": "911", "trunk": "nope"}, {"p"})
        with self.assertRaises(R.RuleError):
            R.check_inbound_rule({"id": "i1", "ring": ["1001", "1001"]}, set())
        with self.assertRaises(R.RuleError):
            R.check_inbound_rule({"id": "i1", "no_answer": "explode"}, set())


class State(unittest.TestCase):
    def test_damaged_entries_are_dropped(self):
        st = R.clean_state({"extensions": [{"ext": "1001", "name": "Good", "md5": "a" * 32}, {"ext": "1002", "name": 'Evil"\n[x]', "md5": "a" * 32},
                                           {"ext": "1003", "name": "NoMd5", "md5": "zz"}, {"ext": "1001", "name": "Dup", "md5": "b" * 32}, "junk"],
                            "inbound": [{"id": "bad", "ring": ["nonsense"]}, {"id": "ok", "ring": ["1001", "1099"]}],
                            "settings": {"ring_seconds": 7, "sip_port": 5060, "rtp_start": 20000, "rtp_end": 10000}})
        self.assertEqual([e["ext"] for e in st["extensions"]], ["1001"])
        self.assertEqual([r["id"] for r in st["inbound"]], ["ok"])         # the damaged rule is gone: it can never ring everybody
        self.assertEqual(st["inbound"][0]["ring"], ["1001"])              # an extension that no longer exists is removed from the ring list
        self.assertEqual(st["settings"]["ring_seconds"], 30)
        self.assertEqual((st["settings"]["rtp_start"], st["settings"]["rtp_end"]), (10000, 20000))
        self.assertEqual(R.clean_state("garbage")["extensions"], [])


class Generated(unittest.TestCase):
    def test_pjsip(self):
        pj = R.gen_pjsip(sample())
        self.assertIn("[1001]\ntype=endpoint", pj)
        self.assertIn("context=fusionvoice-phone\n", pj)
        self.assertIn("context=fusionvoice-local\n", pj)
        self.assertIn("md5_cred=" + "a" * 32, pj)
        self.assertNotIn("1003", pj)                          # disabled = not defined at all
        self.assertIn("[provider-reg]\ntype=registration", pj)
        self.assertIn("password=S3cret.value!", pj)           # the trunk secret is needed in clear by Asterisk
        self.assertIn("[bridge1]\ntype=aor\ncontact=sip:127.0.0.1:5070", pj)
        self.assertNotIn("1001-auth\ntype=auth\nauth_type=userpass", pj)
        st = sample()
        st["trunks"][0]["register"] = False
        self.assertNotIn("provider-reg", R.gen_pjsip(st))

    def test_dialplan_phones_and_outbound(self):
        dp = R.gen_dialplan(sample())
        self.assertIn("exten => 1002,1,NoOp(Ext 1002)", dp)
        self.assertIn("same => n,Dial(PJSIP/1002,30)", dp)
        self.assertNotIn("PJSIP/1003", dp)
        self.assertIn("exten => _[6-9]XXXXXXXXX,1,NoOp(OUT mobile)\n same => n,Dial(PJSIP/0${FILTER(0-9+*#,${EXTEN})}@bridge1,60)", dp)
        self.assertIn("exten => _00.,1,NoOp(OUT world)\n same => n,Dial(PJSIP/+${FILTER(0-9+*#,${EXTEN:2})}@provider,60)", dp)
        self.assertIn("[fusionvoice-phone]\ninclude => fusionvoice-local\ninclude => fusionvoice-out\n", dp)
        self.assertGreater(dp.index("exten => _00.,1"), dp.index("[fusionvoice-out]"))
        st = sample()
        st["settings"]["outbound_enabled"] = False
        dp = R.gen_dialplan(st)
        self.assertNotIn("@provider", dp)
        self.assertIn("switched OFF", dp)

    def test_dialplan_inbound(self):
        dp = R.gen_dialplan(sample())
        self.assertIn("[fusionvoice-in-bridge1]", dp)
        self.assertIn('ExecIf($["${PJSIP_HEADER(read,X-Caller)}" != ""]?Set(CALLERID(num)=${PJSIP_HEADER(read,X-Caller)}))', dp)
        self.assertIn('GotoIf($[("${CALLERID(num):-10}" = "9000012345")]?r0)', dp)
        self.assertIn(" same => n,Goto(r1)", dp)                       # the catch-all rule has no condition
        self.assertIn("same => n(r0),Dial(PJSIP/1001&PJSIP/1002,30)", dp)
        self.assertIn("same => n(r1),Dial(PJSIP/1001,20)", dp)
        self.assertIn("Goto(end-busy,1)", dp)
        self.assertIn("exten => end-busy,1,Busy(20)", dp)

    def test_inbound_rule_for_one_trunk_and_nobody(self):
        st = sample()
        st["inbound"][1]["trunk"] = "bridge1"
        self.assertIn('GotoIf($["${CHANNEL(endpoint)}" = "bridge1"]?r1)', R.gen_dialplan(st))
        st["inbound"] = []
        dp = R.gen_dialplan(st)
        self.assertIn("same => n,Goto(nobody)", dp)
        self.assertNotIn("Dial(PJSIP/1001&", dp)                      # no rule: nothing rings

    def test_disabled_extension_is_not_rung(self):
        st = sample()
        st["inbound"][0]["ring"] = ["1001", "1003"]
        self.assertIn("Dial(PJSIP/1001,30)", R.gen_dialplan(st))        # 1003 is disabled: left out

    def test_transport_and_rtp(self):
        st = sample()
        st["settings"].update({"external_address": "pbx.example.com", "local_nets": ["192.168.1.0/24"]})
        b = R.gen_base_hint(st)
        self.assertIn("bind=0.0.0.0:5060", b)
        self.assertIn("external_media_address=pbx.example.com", b)
        self.assertIn("local_net=192.168.1.0/24", b)
        self.assertIn("rtpstart=10000", R.gen_rtp(st))

    def test_ivr_menus_clean_and_dialplan(self):
        st = sample()
        st["ivrs"] = [{"id": "main", "name": "Main menu", "greeting": "custom", "timeout": 10, "retries": 2, "direct_dial": True,
                       "choices": [{"key": "2", "label": "Support", "to": "ext:1002"}, {"key": "1", "label": "Sales", "to": "ext:1001"}],
                       "invalid": "busy", "timeout_to": "ext:1001"}]
        st["inbound"][1]["to"] = "ivr:main"
        c = R.clean_state(st)
        self.assertEqual([x["key"] for x in c["ivrs"][0]["choices"]], ["1", "2"])
        dp = R.gen_dialplan(c, sounds_dir="/tmp/sounds")
        self.assertIn("[fusionvoice-ivr-main]", dp)
        self.assertIn("Background(/tmp/sounds/ivr-main)", dp)
        self.assertIn("WaitExten(10)", dp)
        self.assertIn("exten => 1,1,NoOp(Choice 1)\n same => n,Goto(fusionvoice-local,1001,1)", dp)
        self.assertIn("exten => 1001,1,Goto(fusionvoice-local,1001,1)", dp)
        self.assertNotIn("exten => 1003,1", dp)
        self.assertIn("same => n(fail),Busy(20)", dp)
        self.assertIn("Goto(fusionvoice-ivr-main,s,1)", dp)
        # loop detection catches A -> B -> A through an IVR
        c["ivrs"].append({"id": "sub", "name": "Sub", "choices": [{"key": "1", "label": "Back", "to": "ivr:main"}]})
        c["ivrs"][0]["choices"].append({"key": "3", "label": "Sub", "to": "ivr:sub"})
        self.assertIn(R.find_loop(c), ("Main menu", "Sub"))

    def test_forwarding_dnd_and_recording_dialplan(self):
        st = sample()
        st["extensions"][0]["dnd"] = True
        st["extensions"][0]["fwd_busy"] = "ext:1002"
        st["extensions"][1]["record"] = True
        st["inbound"][0]["record"] = True
        st["outbound"][0]["record"] = True
        c = R.clean_state(st)
        dp = R.gen_dialplan(c, rec_dir="/tmp/rec")
        self.assertIn("[fusionvoice-rec]", dp)
        self.assertIn("MixMonitor(/tmp/rec/rec_", dp)
        self.assertIn("GoSub(fusionvoice-rec,s,1(int,1002))", dp)
        self.assertIn("GoSub(fusionvoice-rec,s,1(in,guest))", dp)
        self.assertIn("GoSub(fusionvoice-rec,s,1(out,", dp)
        # 1001 has DND on, so inbound/group dial skips 1001 and direct dial goes to fwd_busy (1002)
        self.assertIn("same => n(r0),GoSub(fusionvoice-rec,s,1(in,guest))\n", dp)
        self.assertIn("same => n,Dial(PJSIP/1002,30,U(fusionvoice-ans^", dp)          # a recorded phone rung by a rule
        self.assertIn("[fusionvoice-ans]", dp)
        self.assertIn("same => n(r1),Goto(fusionvoice-local,1001,1)", dp)             # the only ticked phone has DND: its own choice applies
        self.assertIn("exten => 1001,1,NoOp(Ext 1001)", dp)
        # forwarding loop 1001 -> 1002 -> 1001 is caught
        c["extensions"][0]["dnd"] = False
        c["extensions"][0]["fwd_always"] = "ext:1002"
        c["extensions"][1]["fwd_noanswer"] = "ext:1001"
        self.assertIsNotNone(R.find_loop(c))

    def test_queues_and_conferences(self):
        st = sample()
        st["queues"] = [{"number": "3001", "name": "Support", "members": ["1001", "1002"], "strategy": "rrmemory",
                         "timeout": 15, "max_wait": 120, "announce_pos": True, "record": True, "no_answer": "vm:1001"}]
        st["conferences"] = [{"number": "4001", "name": "Team", "pin": "4321", "wait_music": True, "announce": True, "record": True}]
        st["inbound"][1]["to"] = "queue:3001"
        c = R.clean_state(st)
        dp = R.gen_dialplan(c, rec_dir="/tmp/rec")
        self.assertIn("exten => 3001,1,NoOp(Queue 3001)", dp)
        self.assertIn("Queue(q-3001,,,,120)", dp)
        self.assertIn("ConfBridge(4001,conf-4001-bridge,conf-4001-user)", dp)
        self.assertIn("Goto(fusionvoice-local,3001,1)", dp)
        qc = R.gen_queues(c)
        self.assertIn("[q-3001]", qc)
        self.assertIn("member => PJSIP/1001", qc)
        cc = R.gen_confbridge(c, rec_dir="/tmp/rec")
        self.assertIn("[conf-4001-bridge]", cc)
        self.assertIn("record_file=/tmp/rec/conf_4001.wav", cc)
        self.assertIn("pin=4321", cc)
        # a recorded agent is recorded when answering; a do-not-disturb or forwarding agent is no agent
        st["extensions"][0]["record"] = True
        st["extensions"][1]["dnd"] = True
        r = R.clean_state(st)
        dp = R.gen_dialplan(r, rec_dir="/tmp/rec")
        self.assertIn("Queue(q-3001,,,,120,,fusionvoice-qans)", dp)
        self.assertIn("[fusionvoice-qans]", dp)
        self.assertIn("GoSub(fusionvoice-rec,s,1(int,3001))", dp)        # and calls a recorded phone makes to the queue
        self.assertIn("GoSub(fusionvoice-rec,s,1(int,4001))", dp)        # or to a room
        self.assertIn("member => PJSIP/1001", R.gen_queues(r))
        self.assertNotIn("member => PJSIP/1002", R.gen_queues(r))
        # queue loop caught
        c["queues"][0]["no_answer"] = "queue:3001"
        self.assertIsNotNone(R.find_loop(c))


class BridgePort(unittest.TestCase):
    """a bridge that sends its calls to a port of its own (the Jio preset uses 5560)"""

    def state(self, **trunk):
        return R.clean_state({"trunks": [{"id": "jio", "name": "Jio", "kind": "bridge", "port": 5070, **trunk}]})

    def test_the_box_listens_there_on_itself_only(self):
        self.assertIn("[transport-box-5560]\ntype=transport\nprotocol=udp\nbind=127.0.0.1:5560", R.gen_base_hint(self.state(listen_port=5560)))

    def test_nothing_extra_without_it_or_when_switched_off(self):
        for trunk in ({}, {"listen_port": 0}, {"listen_port": 5060}, {"listen_port": 5560, "enabled": False}):
            self.assertNotIn("transport-box", R.gen_base_hint(self.state(**trunk)), trunk)

    def test_bad_values_are_refused(self):
        for bad in (-1, 70000, "5560", True, 5070):
            with self.assertRaises(R.RuleError, msg=repr(bad)):
                R.check_trunk({"id": "jio", "name": "Jio", "kind": "bridge", "port": 5070, "listen_port": bad})


class Encryption(unittest.TestCase):
    """TLS for the connection, SRTP for the sound: never less than asked for"""

    def state(self, settings=None, **ext):
        return R.clean_state({"settings": settings or {}, "extensions": [{"ext": "1001", "name": "Desk", "md5": "0" * 32, **ext}],
                              "trunks": [{"id": "line", "name": "Line", "host": "sip.example.com", "port": 5061, "username": "u1", "secret": "Trunk.secret1",
                                          "tls": True}]})

    def test_a_plain_phone_is_as_before(self):
        text = R.gen_pjsip(self.state(), tls=True).split("[line]")[0]
        self.assertNotIn("media_encryption", text)
        self.assertNotIn("secure", text + R.gen_dialplan(self.state()))

    def test_an_encrypted_phone_must_use_both(self):
        for state in (self.state(encrypted=True), self.state({"encrypt_all": True})):
            text = R.gen_pjsip(state, tls=True)
            for line in ("transport=transport-tls", "context=fusionvoice-secure-phone", "media_encryption=sdes"):
                self.assertIn(line, text)
            plan = R.gen_dialplan(state)
            self.assertIn('[fusionvoice-secure-phone]\nexten => _[0-9*#+]!,1,GotoIf($["${CHANNEL(pjsip,secure)}" = "1"]?fusionvoice-phone,${EXTEN},1)\n'
                          " same => n,Hangup(21)", plan)

    def test_without_a_certificate_the_sound_is_still_demanded_encrypted(self):
        text = R.gen_pjsip(self.state(encrypted=True), tls=False)
        self.assertIn("media_encryption=sdes", text)
        self.assertNotIn("transport-tls", text)
        self.assertNotIn("transport-tls", R.gen_base_hint(self.state(), tls=False))

    def test_an_encrypted_outside_line(self):
        text = R.gen_pjsip(self.state(), tls=True)
        for line in ("contact=sip:sip.example.com:5061\\;transport=tls", "server_uri=sip:sip.example.com:5061\\;transport=tls", "media_encryption=sdes"):
            self.assertIn(line, text)
        self.assertIn("verify_server=yes", R.gen_base_hint(self.state(), tls=True))

    def test_the_tls_port_is_not_given_to_anything_else(self):
        self.assertEqual(R.clean_state({"settings": {"sip_port": R.TLS_PORT}})["settings"]["sip_port"], 5060)


if __name__ == "__main__":
    unittest.main()
