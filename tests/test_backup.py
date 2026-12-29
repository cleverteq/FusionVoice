"""Backup and restore without a box: real encryption, a real helper against a stand-in Asterisk, the real web server."""
import base64
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "engine"))
sys.path.insert(0, HERE)
from fusionvoice import backup as B         # noqa: E402
from fusionvoice.helper import Helper       # noqa: E402
from fusionvoice.web import App, Server     # noqa: E402
from fusionvoice.webauth import Auth        # noqa: E402
import test_helper                          # noqa: E402
import test_web                             # noqa: E402

PASS = "correct horse battery é"


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.box = self.make_box("a")
        self.work = os.path.join(t, "work")
        os.makedirs(self.work)

    def tearDown(self):
        self.tmp.cleanup()

    def make_box(self, name):
        from fusionvoice import rules as R, wiring
        t = os.path.join(self.tmp.name, name)
        box = type("Box", (), {})()
        box.gen, box.vm, box.transfer, box.data = (os.path.join(t, x) for x in ("gen", "vm", "transfer", "web"))
        for d in (box.gen, box.vm, box.transfer, box.data):
            os.makedirs(d)
        for n, text in wiring.generated(R.clean_state({})).items():
            wiring.write(os.path.join(box.gen, n), text)
        box.fake = test_helper.FakeAsterisk(box.gen)
        box.cdr = os.path.join(t, "Master.csv")
        box.helper = Helper(os.path.join(t, "state.json"), box.gen, ast=box.fake, settle=0, vm_dir=box.vm, cdr_path=box.cdr,
                            log_path=os.path.join(t, "messages.log"), transfer_dir=box.transfer, update_status=os.path.join(t, "status.json"))
        box.auth = Auth(box.data)
        return box

    def ask(self, box, op, **kw):
        r = box.helper.handle({"op": op, **kw})
        self.assertTrue(r["ok"], r)
        return r

    def fill(self, box):
        ext = self.ask(box, "ext.create", name="Desk", voicemail=True)
        self.ask(box, "trunk.save", trunk={"id": "provider", "host": "sip.example.com", "username": "u1", "secret": "Trunk.secret1"})
        self.ask(box, "group.save", group={"number": "2001", "name": "Sales", "members": [ext["ext"]]})
        self.ask(box, "inbound.save", rule={"id": "all", "ring": [], "to": "group:2001"})
        mailbox = os.path.join(box.vm, "fusionvoice", ext["ext"])
        os.makedirs(os.path.join(mailbox, "INBOX"))
        files = {"INBOX/msg0000.txt": b"[message]\norigtime=5\n", "INBOX/msg0000.wav": b"RIFFsound", "unavail.wav": b"RIFFgreet",
                 "secret.conf": b"; written by Asterisk\n[general]\npassword=246810\n", "junk.tmp": b"never"}
        for n, data in files.items():
            with open(os.path.join(mailbox, *n.split("/")), "wb") as f:
                f.write(data)
        with open(box.cdr, "w") as f:
            f.write("a call record\n")
        box.auth.add_user("boss", "a-long-password-1", "admin", must_change=False)
        return ext

    def make_backup(self, box, passphrase=PASS):
        out = os.path.join(self.work, "b.fvbk")
        B.create(box.helper.handle, box.auth.users_path, self.work, box.transfer, passphrase, out)
        return out


class Format(Base):
    def test_encrypted_and_leaves_nothing_behind(self):
        self.fill(self.box)
        out = self.make_backup(self.box)
        with open(out, "rb") as f:
            blob = f.read()
        self.assertTrue(blob.startswith(B.MAGIC))
        for secret in (b"Trunk.secret1", b"a-long-password", b"RIFFsound", b"state.json"):
            self.assertNotIn(secret, blob)
        self.assertEqual(os.listdir(self.box.transfer), [])
        self.assertEqual(os.listdir(self.work), ["b.fvbk"])

    def test_wrong_passphrase_damage_and_short_passphrase(self):
        self.fill(self.box)
        out = self.make_backup(self.box)
        other = self.make_box("b")
        with self.assertRaisesRegex(B.BackupError, "Wrong password"):
            B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, "another passphrase")
        with open(out, "r+b") as f:
            f.seek(os.path.getsize(out) - 100)
            byte = f.read(1)
            f.seek(-1, 1)
            f.write(bytes([byte[0] ^ 1]))
        with self.assertRaisesRegex(B.BackupError, "or the file is damaged"):
            B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, PASS)
        self.assertEqual(other.auth.users(), {})
        self.assertEqual(other.helper.load()["extensions"], [])
        with self.assertRaisesRegex(B.BackupError, "at least"):
            self.make_backup(self.box, "short")
        with open(out, "wb") as f:
            f.write(b"something else")
        with self.assertRaisesRegex(B.BackupError, "not a FusionVoice backup"):
            B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, PASS)

    def test_a_newer_backup_is_refused(self):
        self.fill(self.box)
        real, B.__version__ = B.__version__, "9.0.0"
        try:
            out = self.make_backup(self.box)
        finally:
            B.__version__ = real
        with self.assertRaisesRegex(B.BackupError, "newer version"):
            B.restore(self.box.helper.handle, self.box.auth.replace_all, out, self.work, self.box.transfer, PASS)


class Restore(Base):
    def test_a_settings_only_backup_leaves_messages_and_history_alone(self):
        ext = self.fill(self.box)
        out = os.path.join(self.tmp.name, "settings.fvbk")
        B.create(self.box.helper.handle, self.box.auth.users_path, self.work, self.box.transfer, PASS, out, settings_only=True)
        other = self.make_box("b")
        inbox = os.path.join(other.vm, "fusionvoice", ext["ext"], "INBOX")
        os.makedirs(inbox)
        with open(os.path.join(inbox, "msg0007.wav"), "wb") as f:
            f.write(b"RIFFkept")
        with open(other.cdr, "w") as f:
            f.write("history of this box\n")
        B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, PASS)
        self.assertEqual(other.helper.load(), self.box.helper.load())
        self.assertEqual(other.auth.users(), self.box.auth.users())
        self.assertEqual(sorted(os.listdir(inbox)), ["msg0007.wav"])              # no message came, none was removed
        self.assertEqual(sorted(os.listdir(os.path.dirname(inbox))), ["INBOX", "secret.conf", "unavail.wav"])
        with open(other.cdr) as f:
            self.assertEqual(f.read(), "history of this box\n")

    def test_everything_comes_back_on_another_box(self):
        ext = self.fill(self.box)
        out = self.make_backup(self.box)
        other = self.make_box("b")
        self.ask(other, "ext.create", ext="1009", name="Stays not")
        os.makedirs(os.path.join(other.vm, "fusionvoice", "1009", "INBOX"))
        other.auth.add_user("temp", "a-long-password-2", "admin", must_change=False)
        done = B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, PASS)
        self.assertEqual(done["restored"], {"extensions": 1, "trunks": 1, "inbound": 1, "outbound": 0, "groups": 1, "schedules": 0, "ivrs": 0, "queues": 0, "conferences": 0})
        self.assertEqual(other.helper.load(), self.box.helper.load())                  # same digests: phones reconnect
        self.assertIn("password=Trunk.secret1", other.fake.read("pjsip.conf"))
        self.assertEqual(other.auth.users(), self.box.auth.users())
        mailbox = os.path.join(other.vm, "fusionvoice", ext["ext"])
        self.assertEqual(sorted(os.listdir(mailbox)), ["INBOX", "secret.conf", "unavail.wav"])      # the junk file was never taken
        with open(os.path.join(mailbox, "INBOX", "msg0000.wav"), "rb") as f:
            self.assertEqual(f.read(), b"RIFFsound")
        self.assertFalse(os.path.exists(os.path.join(other.vm, "fusionvoice", "1009")))
        with open(other.cdr) as f:
            self.assertEqual(f.read(), "a call record\n")
        self.assertIn("voicemail reload", other.fake.cmds)
        self.assertEqual(os.listdir(other.transfer), [])

    def test_refused_by_the_engine_changes_nothing(self):
        self.fill(self.box)
        out = self.make_backup(self.box)
        other = self.make_box("b")
        other.auth.add_user("temp", "a-long-password-2", "admin", must_change=False)
        other.fake.refuse = "1001"
        with self.assertRaisesRegex(B.BackupError, "previous settings are back"):
            B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, PASS)
        self.assertEqual(other.helper.load()["extensions"], [])
        self.assertEqual(list(other.auth.users()), ["temp"])
        self.assertEqual([x for x in os.listdir(other.vm) if x.startswith(".")], [])

    def test_hostile_contents_are_refused(self):
        def tar(name, data=b"x", kind=tarfile.REGTYPE):
            path = os.path.join(self.work, "evil.tar")
            with tarfile.open(path, "w") as tf:
                info = tarfile.TarInfo(name)
                info.size, info.type, info.linkname = len(data) if kind == tarfile.REGTYPE else 0, kind, "/etc/shadow"
                tf.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
            return path

        for i, args in enumerate([("../x",), ("voicemail/1001/INBOX/../../../x",), ("voicemail/1001/INBOX/run.sh",), ("voicemail/etc/msg0000.wav",),
                                  ("/etc/passwd",), ("state.json", b"", tarfile.SYMTYPE), ("voicemail/1001/secret.conf", b"#exec /bin/sh\n")]):
            with self.assertRaises(B.BackupError, msg=str(args)):
                B.unpack_phone(tar(*args), os.path.join(self.work, f"out{i}"))
        for users in ({}, {"a b": {}}, {"boss": {"hash": "plain", "role": "admin", "totp": "", "must_change": False}},
                      {"eve": {"hash": "scrypt$aa$bb", "role": "viewer", "totp": "", "must_change": False}}):
            with self.assertRaises(B.BackupError, msg=str(users)[:40]):
                B.check_users(users)


class Recordings(Base):
    def test_recordings_come_back_and_none_are_removed(self):
        self.fill(self.box)
        name = "rec_20261224-120000_int_1001_1002_1.wav"
        os.makedirs(self.box.helper.rec_dir, exist_ok=True)
        with open(os.path.join(self.box.helper.rec_dir, name), "wb") as f:
            f.write(b"RIFFrecording")
        out = self.make_backup(self.box)
        other = self.make_box("b")
        os.makedirs(other.helper.rec_dir, exist_ok=True)
        kept = os.path.join(other.helper.rec_dir, "rec_20261224-130000_int_1001_1002_2.wav")
        with open(kept, "wb") as f:
            f.write(b"RIFFnewer")
        B.restore(other.helper.handle, other.auth.replace_all, out, self.work, other.transfer, PASS)
        with open(os.path.join(other.helper.rec_dir, name), "rb") as f:
            self.assertEqual(f.read(), b"RIFFrecording")
        self.assertTrue(os.path.exists(kept))


class Web(Base):
    def test_download_and_restore_through_the_web_server(self):
        self.fill(self.box)
        app = App(self.box.data, self.box.helper.handle, secure=False, transfer=self.box.transfer)
        srv = Server(("127.0.0.1", 0), app)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        c = test_web.Client(srv.server_address[1])
        users = app.auth.users()
        secret = "JBSWY3DPEHPK3PXP"
        users["boss"]["totp"] = secret
        app.auth._save(users)
        clock = test_web.Clock()

        def code():
            app.auth.used_step.clear()
            clock.offset = -1
            return clock.code(secret)

        self.assertEqual(c.call("/api/backup", {"passphrase": PASS, "code": "1"})[0], 401)
        self.assertEqual(c.call("/api/login", {"user": "boss", "password": "a-long-password-1", "code": code()})[0], 200)
        c.csrf = c.call("/api/me")[1]["csrf"]
        r = c.call("/api/backup", {"passphrase": PASS})
        self.assertEqual((r[0], r[1].get("need_code")), (403, True))
        status, blob = c.call("/api/backup", {"passphrase": PASS, "code": code()}, raw=True)
        self.assertEqual(status, 200)
        self.assertIn("attachment", c.headers["Content-Disposition"])
        self.assertTrue(blob.startswith(B.MAGIC))
        self.assertEqual(c.call("/api/op", {"op": "backup.export", "name": "a" * 32, "code": code()})[0], 400)   # not through the general door

        self.ask(self.box, "ext.create", name="Later")

        def restore(passphrase, the_code, csrf=None, body=blob):
            import http.client
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=60)
            headers = {"Cookie": c.cookie, "Content-Type": "application/octet-stream", "X-FV-CSRF": c.csrf if csrf is None else csrf,
                       "X-FV-Passphrase": base64.b64encode(passphrase.encode()).decode()}
            if the_code:
                headers["X-FV-Code"] = the_code
            conn.request("POST", "/api/restore", body, headers)
            resp = conn.getresponse()
            out = resp.status, json.loads(resp.read())
            conn.close()
            return out

        self.assertEqual(restore(PASS, code(), csrf="wrong")[0], 403)
        self.assertEqual(restore(PASS, "")[1].get("need_code"), True)
        self.assertEqual(restore("not the passphrase", code())[0], 400)
        self.assertEqual(len(self.box.helper.load()["extensions"]), 2)
        status, out = restore(PASS, code())
        self.assertEqual(status, 200, out)
        self.assertEqual(len(self.box.helper.load()["extensions"]), 1)
        self.assertEqual(c.call("/api/config")[0], 401)                    # everybody is logged out
        self.assertEqual(os.listdir(self.box.transfer), [])
        with open(app.auth.audit_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("backup downloaded", log)
        self.assertIn("restored the backup of", log)
        self.assertNotIn("horse", log)

    def test_ivr_and_custom_greeting_survive_backup_and_restore(self):
        import io as _io, wave as _wave
        self.fill(self.box)
        self.ask(self.box, "ivr.save", ivr={"id": "main", "name": "Main", "choices": [{"key": "1", "label": "One", "to": "ext:1001"}]})
        buf = _io.BytesIO()
        with _wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x01\x02" * 200)
        with open(os.path.join(self.box.transfer, "abcd" * 8 + ".wav"), "wb") as f:
            f.write(buf.getvalue())
        self.ask(self.box, "ivr.sound", id="main", name="abcd" * 8)
        fvbk = os.path.join(self.tmp.name, "with-ivr.fvbk")
        B.create(self.box.helper.handle, self.box.auth.users_path, self.work, self.box.transfer, PASS, fvbk)
        box2 = self.make_box("b")
        out = B.restore(box2.helper.handle, box2.auth.replace_all, fvbk, self.work, box2.transfer, PASS)
        self.assertEqual(out["restored"]["ivrs"], 1)
        self.assertTrue(os.path.isfile(os.path.join(box2.helper.sounds_dir, "ivr-main.wav")))


if __name__ == "__main__":
    unittest.main()
