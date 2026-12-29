import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "engine"))
from fusionvoice import webauth as W          # noqa: E402
from fusionvoice.web import App, Server, needs_code, describe     # noqa: E402

PASSWORD = "correct-horse-battery"


class Clock:
    """a code for a step that was not used yet (every code works once)"""

    def __init__(self):
        self.offset = -1

    def code(self, secret):
        import time
        self.offset += 1
        if self.offset > 1:
            raise AssertionError("out of fresh codes: reset auth.used_step")
        return W.totp_code(secret, int(time.time() // 30) + self.offset)


class Client:
    def __init__(self, port):
        self.port, self.cookie, self.csrf, self.set_cookie = port, "", "", ""

    def call(self, path, body=None, headers=None, raw=False):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {"Cookie": self.cookie} if self.cookie else {}
        data = None
        if body is not None:
            data = json.dumps(body)
            h.update({"Content-Type": "application/json", "X-FV-CSRF": self.csrf})
        h.update(headers or {})
        c.request("POST" if body is not None else "GET", path, data, h)
        r = c.getresponse()
        payload = r.read()
        self.headers = dict(r.getheaders())
        sc = r.getheader("Set-Cookie")
        if sc:
            self.set_cookie, self.cookie = sc, sc.split(";")[0]
        c.close()
        return r.status, (payload if raw else json.loads(payload))


class Web(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.asked = []
        self.app = App(self.tmp.name, self.helper, secure=False, transfer=self.tmp.name)
        self.auth = self.app.auth
        self.srv = Server(("127.0.0.1", 0), self.app)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.c = Client(self.srv.server_address[1])

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def helper(self, req):
        self.asked.append(req)
        if req["op"] == "get":
            return {"ok": True, "conferences": [{"number": "4001", "pin": "2468"}]}
        if req["op"] in ("voicemail.audio", "ivr.sound.get"):
            return {"ok": True, "data": "UklGRg=="}
        return {"ok": True, "password": "shown-once"}

    def fresh(self):
        self.auth.used_step.clear()

    def admin(self):
        """set-up link -> administrator -> two-factor; -> the secret"""
        token = self.auth.make_setup_token()
        code, r = self.c.call("/api/setup", {"token": token, "user": "boss", "password": PASSWORD})
        self.assertEqual(code, 200, r)
        self.c.csrf = self.c.call("/api/me")[1]["csrf"]
        secret = self.c.call("/api/account/totp-begin", {})[1]["secret"]
        self.assertEqual(self.c.call("/api/account/totp-confirm", {"code": Clock().code(secret)})[0], 200)
        self.fresh()
        return secret

    def code(self, secret):
        self.fresh()
        return Clock().code(secret)

    def test_first_run_needs_the_link(self):
        self.assertTrue(self.c.call("/api/me")[1]["first_run"])
        self.assertEqual(self.c.call("/api/setup", {"token": "guess", "user": "x1", "password": PASSWORD})[0], 400)
        token = self.auth.make_setup_token()
        self.assertEqual(self.c.call("/api/setup", {"token": token, "user": "boss", "password": "short"})[0], 400)
        self.assertEqual(self.c.call("/api/setup", {"token": token, "user": "boss", "password": PASSWORD})[0], 200)
        self.assertIn("HttpOnly", self.c.set_cookie)
        self.assertIn("SameSite=Strict", self.c.set_cookie)
        self.assertEqual(Client(self.c.port).call("/api/setup", {"token": token, "user": "evil", "password": PASSWORD})[0], 400)   # used up
        with self.assertRaises(W.AuthError):
            self.auth.make_setup_token()

    def test_nothing_before_two_factor(self):
        token = self.auth.make_setup_token()
        self.c.call("/api/setup", {"token": token, "user": "boss", "password": PASSWORD})
        me = self.c.call("/api/me")[1]
        self.assertEqual(me["todo"], "two_factor")
        self.c.csrf = me["csrf"]
        self.assertEqual(self.c.call("/api/config")[0], 403)
        self.assertEqual(self.c.call("/api/op", {"op": "reload"})[0], 403)
        self.assertEqual(self.asked, [])

    def test_login_codes_and_replay(self):
        secret = self.admin()
        other = Client(self.c.port)
        self.assertEqual(other.call("/api/config")[0], 401)
        self.assertTrue(other.call("/api/login", {"user": "boss", "password": PASSWORD})[1]["need_code"])
        code = self.code(secret)
        self.assertEqual(other.call("/api/login", {"user": "boss", "password": PASSWORD, "code": code})[0], 200)
        self.assertEqual(Client(self.c.port).call("/api/login", {"user": "boss", "password": PASSWORD, "code": code})[0], 403)   # a code works once

    def test_lock_out(self):
        self.admin()
        for _ in range(5):
            self.assertEqual(self.c.call("/api/login", {"user": "boss", "password": "wrong-password-x"})[0], 403)
        self.assertEqual(self.c.call("/api/login", {"user": "boss", "password": PASSWORD})[0], 429)

    def test_csrf_and_step_up(self):
        secret = self.admin()
        good, self.c.csrf = self.c.csrf, "wrong"
        self.assertEqual(self.c.call("/api/op", {"op": "reload"})[0], 403)
        self.c.csrf = good
        code, r = self.c.call("/api/op", {"op": "ext.create", "name": "Desk"})
        self.assertEqual((code, r.get("need_code")), (403, True))
        self.assertEqual(self.c.call("/api/op", {"op": "ext.create", "name": "Desk", "code": "000000"})[0], 400)
        self.assertEqual(self.asked, [])
        code, r = self.c.call("/api/op", {"op": "ext.create", "name": "Desk", "code": self.code(secret)})
        self.assertEqual((code, r["password"]), (200, "shown-once"))
        self.assertEqual(self.asked[-1], {"op": "ext.create", "name": "Desk", "who": "boss"})       # the code is not passed on
        self.assertEqual(self.c.call("/api/op", {"op": "inbound.delete", "id": "x"})[0], 200)
        self.assertEqual(self.c.call("/api/op", {"op": "status"})[0], 400)                          # only changing operations here
        with open(self.auth.audit_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("ext.create done", log)
        self.assertNotIn("shown-once", log)
        self.assertNotIn(PASSWORD, log)

    def test_viewer_may_only_look(self):
        secret = self.admin()
        r = self.c.call("/api/users", {"action": "add", "name": "eve", "role": "viewer", "code": self.code(secret)})[1]
        v = Client(self.c.port)
        self.assertEqual(v.call("/api/login", {"user": "eve", "password": r["password"]})[0], 200)
        v.csrf = v.call("/api/me")[1]["csrf"]
        self.assertEqual(v.call("/api/config")[0], 403)                              # must change the password first
        self.assertEqual(v.call("/api/account/password", {"old": r["password"], "new": "another-long-password"})[0], 200)
        s2 = v.call("/api/account/totp-begin", {})[1]["secret"]
        self.assertEqual(v.call("/api/account/totp-confirm", {"code": self.code(s2)})[0], 200)
        self.assertEqual(v.call("/api/config")[0], 200)
        self.assertEqual(v.call("/api/config")[1]["conferences"][0]["pin"], "set")       # not the PIN itself
        self.assertEqual(self.c.call("/api/config")[1]["conferences"][0]["pin"], "2468")
        for path in ("/api/log", "/api/audit", "/api/users"):
            self.assertEqual(v.call(path)[0], 403, path)
        self.assertEqual(v.call("/api/op", {"op": "reload"})[0], 403)
        self.assertEqual(v.call("/api/users", {"action": "add", "name": "x2", "role": "admin", "code": "1"})[0], 403)
        self.assertEqual(self.c.call("/api/users", {"action": "delete", "name": "eve", "code": self.code(secret)})[0], 200)
        self.assertEqual(v.call("/api/config")[0], 401)                              # the session ends with the account

    def test_replacing_two_factor_needs_the_old_one(self):
        self.admin()
        code, r = self.c.call("/api/account/totp-begin", {})
        self.assertEqual((code, r.get("need_code")), (403, True))

    def test_files_and_headers(self):
        for path in ("/", "/app.js", "/pages.js", "/calls.js", "/qr.js", "/app.css", "/favicon.svg"):
            self.assertEqual(self.c.call(path, raw=True)[0], 200, path)
        self.assertIn("default-src 'none'", self.c.headers["Content-Security-Policy"])
        for path in ("/../web.py", "/static/app.js", "/users.json", "/%2e%2e/web.py"):
            self.assertEqual(self.c.call(path, raw=True)[0], 404, path)
        self.assertEqual(self.c.call("/api/login", None, raw=True)[0], 401)

    def test_damaged_user_file_does_not_reopen_setup(self):
        self.admin()
        with open(self.auth.users_path, "w") as f:
            f.write("{broken")
        with self.assertRaises(ValueError):
            self.auth.make_setup_token()

    def test_voicemail_recording(self):
        path = "/api/voicemail/audio?box=1001&folder=INBOX&msg=msg0000&time=5"
        self.assertEqual(self.c.call(path)[0], 401)
        self.admin()
        code, data = self.c.call(path, raw=True)
        self.assertEqual((code, data, self.c.headers["Content-Type"]), (200, b"RIFF", "audio/wav"))
        self.assertIn("media-src 'self'", self.c.headers["Content-Security-Policy"])
        self.assertEqual(self.asked[-1], {"op": "voicemail.audio", "box": "1001", "folder": "INBOX", "msg": "msg0000", "time": "5"})
        with open(self.auth.audit_path, encoding="utf-8") as f:
            self.assertIn("voicemail played box=1001", f.read())
        self.assertTrue(needs_code({"op": "ext.pin"}))

    def test_scheduled_backups_and_alerts_are_for_administrators_and_need_a_code(self):
        self.assertEqual(self.c.call("/api/watch")[0], 401)
        secret = self.admin()
        code, r = self.c.call("/api/watch")
        self.assertEqual((code, r["backup"]["every"], r["files"]), (200, "off", []))
        body = {"section": "backup", "values": {"every": "daily", "hour": 3, "passphrase": "nightly backup words"}}
        code, r = self.c.call("/api/watch", body)
        self.assertEqual((code, r.get("need_code")), (403, True))
        self.assertEqual(self.c.call("/api/watch", {**body, "code": self.code(secret)})[0], 200)
        code, r = self.c.call("/api/watch")
        self.assertEqual((r["backup"]["every"], r["backup"]["has_passphrase"], "passphrase" in r["backup"]), ("daily", True, False))
        code, r = self.c.call("/api/watch/download", {"name": "../users.json"})
        self.assertEqual((code, r.get("need_code")), (403, True))
        self.assertEqual(self.c.call("/api/watch/test", {})[0], 400)          # nowhere to send yet

    def test_encryption_changes_need_a_code_and_the_certificate_needs_a_login(self):
        self.assertTrue(needs_code({"op": "ext.update", "ext": "1001", "encrypted": False}))
        self.assertTrue(needs_code({"op": "settings.save", "settings": {"encrypt_all": True}}))
        self.app.ca_file = os.path.join(self.tmp.name, "ca.crt")
        with open(self.app.ca_file, "wb") as f:
            f.write(b"-----BEGIN CERTIFICATE-----\n")
        self.assertEqual(self.c.call("/api/ca.crt", raw=True)[0], 401)
        self.admin()
        self.assertEqual(self.c.call("/api/ca.crt", raw=True), (200, b"-----BEGIN CERTIFICATE-----\n"))

    def test_updates_are_for_administrators_and_need_a_code(self):
        self.assertEqual(self.c.call("/api/update")[0], 401)
        self.admin()
        self.assertEqual(self.c.call("/api/update")[0], 200)
        self.assertEqual(self.asked[-1], {"op": "update.status"})
        self.assertTrue(needs_code({"op": "update.install"}))
        self.assertTrue(needs_code({"op": "update.source", "url": ""}))
        self.assertTrue(needs_code({"op": "factory.reset", "confirm": "ERASE"}))
        self.assertTrue(needs_code({"op": "update.previous"}))
        self.assertTrue(needs_code({"op": "ext.update", "ext": "1001", "email": "me@example.com"}))
        self.assertFalse(needs_code({"op": "ext.update", "ext": "1001", "email": ""}))
        self.assertTrue(needs_code({"op": "settings.save", "settings": {"provider_nets": ["203.0.113.0/24"]}}))
        self.assertFalse(needs_code({"op": "settings.save", "settings": {"provider_nets": []}}))
        code, r = self.c.call("/api/op", {"op": "update.install"})
        self.assertEqual((code, r.get("need_code")), (403, True))

    def test_which_changes_need_a_code(self):
        self.assertTrue(needs_code({"op": "outbound.save"}))
        self.assertTrue(needs_code({"op": "ext.update", "outbound": True}))
        self.assertFalse(needs_code({"op": "ext.update", "outbound": False}))
        self.assertTrue(needs_code({"op": "settings.save", "settings": {"outbound_enabled": True}}))
        self.assertFalse(needs_code({"op": "inbound.save"}))
        self.assertNotIn("Secret.value1", describe({"op": "trunk.save", "trunk": {"id": "p", "secret": "Secret.value1"}}))

    def test_ivr_sound_upload_and_download(self):
        import http.client
        self.assertEqual(self.c.call("/api/ivr/sound?id=main")[0], 401)
        self.admin()
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        conn.request("POST", "/api/ivr/sound?id=main", b"RIFF" + b"\x00" * 60,
                     {"Cookie": self.c.cookie, "Content-Type": "application/octet-stream", "X-FV-CSRF": self.c.csrf})
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        self.assertEqual((resp.status, body.get("ok")), (200, True))
        self.assertEqual(self.asked[-1]["op"], "ivr.sound")
        self.assertEqual(self.asked[-1]["id"], "main")
        code, data = self.c.call("/api/ivr/sound?id=main", raw=True)
        self.assertEqual((code, data, self.c.headers["Content-Type"]), (200, b"RIFF", "audio/wav"))

    def test_firmware_upload_and_os_update_require_two_factor(self):
        import http.client
        self.assertTrue(needs_code({"op": "update.os"}))
        self.assertTrue(needs_code({"op": "update.reboot"}))
        self.assertTrue(needs_code({"op": "wizard.apply"}))
        self.assertEqual(describe({"op": "wizard.apply", "phones": [{"name": "A"}], "trunk": {"secret": "TopSecret123"}}), "wizard.apply phones=1")
        secret = self.admin()
        self.assertEqual(self.c.call("/api/op", {"op": "update.upload", "name": "a" * 32, "code": self.code(secret)})[0], 400)
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        conn.request("POST", "/api/update/upload", b"FVFW", {"Cookie": self.c.cookie, "Content-Type": "application/octet-stream",
                                                            "X-FV-CSRF": self.c.csrf})
        r1 = conn.getresponse(); r1.read(); conn.close()
        self.assertEqual(r1.status, 403)
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        conn.request("POST", "/api/update/upload", b"FVFW", {"Cookie": self.c.cookie, "Content-Type": "application/octet-stream",
                                                            "X-FV-CSRF": self.c.csrf, "X-FV-Code": self.code(secret)})
        r2 = conn.getresponse(); body = json.loads(r2.read()); conn.close()
        self.assertEqual((r2.status, body.get("ok")), (200, True))
        self.assertEqual(self.asked[-1]["op"], "update.upload")

    def test_recordings_and_recording_2fa_rules(self):
        self.assertTrue(needs_code({"op": "ext.update", "record": True}))
        self.assertFalse(needs_code({"op": "ext.update", "dnd": True}))
        self.assertTrue(needs_code({"op": "inbound.save", "rule": {"record": True}}))
        self.assertFalse(needs_code({"op": "inbound.save", "rule": {"record": False}}))
        self.assertTrue(needs_code({"op": "queue.save", "queue": {"record": True}}))
        self.assertFalse(needs_code({"op": "queue.save", "queue": {"record": False}}))
        self.assertTrue(needs_code({"op": "conf.save", "conf": {"record": True}}))
        self.assertFalse(needs_code({"op": "conf.save", "conf": {"record": False}}))
        self.assertEqual(self.c.call("/api/recordings")[0], 401)
        self.admin()
        self.assertEqual(self.c.call("/api/recordings")[0], 200)
        self.assertEqual(self.asked[-1], {"op": "recordings.list"})


if __name__ == "__main__":
    unittest.main()
