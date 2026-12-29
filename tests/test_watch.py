"""Scheduled backups and alerts (fusionvoice.watch): when a backup is due, what is kept, when somebody is told, and that secrets stay."""
import collections
import email
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "engine"))
sys.path.insert(0, HERE)
from fusionvoice import backup as B          # noqa: E402
from fusionvoice import watch as W           # noqa: E402
from fusionvoice.web import App              # noqa: E402
import test_backup                           # noqa: E402

PASS = "nightly backup words"
Usage = collections.namedtuple("Usage", "total used free")


def at(hour, day=10):
    return time.mktime((2026, 3, day, hour, 0, 0, 0, 0, -1))


class Schedule(unittest.TestCase):
    def test_when_a_backup_is_due(self):
        daily = {"every": "daily", "hour": 2}
        self.assertFalse(W.due({"every": "off", "hour": 2}, {}, at(3)))
        self.assertTrue(W.due(daily, {}, at(3)))                                            # none yet
        self.assertFalse(W.due(daily, {"backup_try": at(2)}, at(23)))                       # today's is made
        self.assertTrue(W.due(daily, {"backup_try": at(2)}, at(2, day=11)))                 # the next night
        self.assertTrue(W.due(daily, {"backup_try": at(2, day=8)}, at(15)))                 # the box was off at 2
        weekly = {"every": "weekly", "hour": 2}
        self.assertFalse(W.due(weekly, {"backup_try": at(2)}, at(3, day=13)))
        self.assertTrue(W.due(weekly, {"backup_try": at(2)}, at(3, day=17)))

    def test_a_failed_backup_is_tried_again_after_an_hour_not_every_minute(self):
        daily = {"every": "daily", "hour": 2}
        state = {"backup_try": at(2), "backup_ok": False}
        self.assertFalse(W.due(daily, state, at(2) + 60))
        self.assertTrue(W.due(daily, state, at(3)))


class Settings(unittest.TestCase):
    def test_passwords_are_kept_only_for_the_same_server(self):
        old = W.DEFAULTS["alerts"]
        mail = {"on": True, "host": "smtp.example.com", "port": 587, "security": "starttls", "user": "box", "password": "secret-1",
                "sender": "box@example.com", "to": "me@example.com, boss@example.com"}
        first = W.clean_alerts(old, {"email": mail})
        again = W.clean_alerts(first, {"email": {**mail, "password": ""}})
        self.assertEqual(again["email"]["password"], "secret-1")
        with_other_server = W.clean_alerts(first, {"email": {**mail, "password": "", "host": "smtp.elsewhere.example"}})
        self.assertEqual(with_other_server["email"]["password"], "")

    def test_bad_values_are_refused(self):
        old = W.DEFAULTS["alerts"]
        good = {"on": True, "host": "smtp.example.com", "sender": "box@example.com", "to": "me@example.com"}
        for bad in ({"host": "smtp.example.com\nx"}, {"security": "none"}, {"sender": "nobody"}, {"to": "a@b.example\nBcc: x@y.example"}, {"port": 0}):
            with self.assertRaises(W.WatchError, msg=bad):
                W.clean_alerts(old, {"email": {**good, **bad}})
        with self.assertRaises(W.WatchError):
            W.clean_alerts(old, {"telegram": {"on": True, "token": "not-a-token", "chat": "12345"}})
        for bad in ({"every": "hourly"}, {"every": "daily"}, {"every": "daily", "passphrase": "short"}, {"hour": 24}, {"keep": 0}):
            with self.assertRaises(W.WatchError, msg=bad):
                W.clean_backup(W.DEFAULTS["backup"], bad)


class Watching(test_backup.Base):
    def setUp(self):
        super().setUp()
        self.fill(self.box)
        self.now, self.sent, self.free = at(3), [], 0.5
        app = App(self.box.data, self.box.helper.handle, secure=False, transfer=self.box.transfer)
        self.watch = W.Watch(app, clock=lambda: self.now,
                             senders={"telegram": lambda cfg, subject, body: self.sent.append(body.splitlines()[0]), "email": None},
                             disk=lambda path: Usage(10 ** 10, 0, int(10 ** 10 * self.free)))

    def test_scheduled_backups_are_made_kept_and_can_be_opened(self):
        self.watch.set("backup", {"every": "daily", "hour": 2, "keep": 2, "passphrase": PASS})
        for day in (10, 11, 12):
            self.now = at(3, day=day)
            self.watch.tick()
            self.watch.tick()                                        # a second look the same night makes nothing
        names = [f["name"] for f in self.watch.files()]
        self.assertEqual(names, ["fusionvoice-auto-20260312-0300.fvbk", "fusionvoice-auto-20260311-0300.fvbk"])
        other = self.make_box("b")
        B.restore(other.helper.handle, other.auth.replace_all, os.path.join(self.watch.folder, names[0]), self.work, other.transfer, PASS)
        self.assertEqual(other.auth.users(), self.box.auth.users())
        self.assertFalse([n for n in os.listdir(self.watch.folder) if not n.endswith(".fvbk")])
        view = json.dumps(self.watch.view())
        self.assertNotIn(PASS, view)
        self.assertIn('"has_passphrase": true', view)

    def test_somebody_is_told_after_five_minutes_and_again_when_fixed(self):
        self.watch.set("alerts", {"telegram": {"on": True, "token": "123456789:" + "A" * 35, "chat": "123456789"}})
        self.free = 0.01
        self.watch.check()
        self.assertEqual((self.sent, self.watch.active_texts()), ([], []))                  # not yet: it may pass
        self.now += W.CONFIRM
        self.watch.check()
        self.watch.check()
        self.assertEqual([x for x in self.sent if "disk" in x], ["The disk of the box is almost full."])
        self.assertIn("The disk of the box is almost full.", self.watch.active_texts())
        self.free = 0.5
        self.watch.check()
        self.assertEqual([x for x in self.sent if "disk" in x][-1], "Fixed: The disk of the box is almost full.")
        view = json.dumps(self.watch.view())
        self.assertNotIn("A" * 35, view)

    def test_a_channel_that_fails_is_noted_without_its_secrets(self):
        token = "123456789:" + "B" * 35
        self.watch.set("alerts", {"telegram": {"on": True, "token": token, "chat": "123456789"}})

        def broken(cfg, subject, body):
            raise OSError("https://api.telegram.org/bot" + token)

        self.watch.senders["telegram"] = broken
        with self.assertRaisesRegex(W.WatchError, "telegram \\(OSError\\)") as e:
            self.watch.test_send()
        self.assertNotIn(token, str(e.exception))


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed")
class RealMail(unittest.TestCase):
    """the real sending code against a small mail server on this machine: implicit TLS with a verified certificate, sign-in, attachment"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        key, cert = os.path.join(self.tmp.name, "key.pem"), os.path.join(self.tmp.name, "cert.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.commands, self.data = [], b""
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, args=(context,), daemon=True)
        self.thread.start()
        self.before = os.environ.get("SSL_CERT_FILE")
        os.environ["SSL_CERT_FILE"] = cert
        self.cert = cert

    def tearDown(self):
        os.environ.pop("SSL_CERT_FILE") if self.before is None else os.environ.update(SSL_CERT_FILE=self.before)
        self.server.close()
        self.tmp.cleanup()

    def serve(self, context):
        try:
            raw, _ = self.server.accept()
            with context.wrap_socket(raw, server_side=True) as conn, conn.makefile("rb") as lines:
                conn.sendall(b"220 localhost ready\r\n")
                for line in lines:
                    word = line.split(b" ")[0].strip().upper()
                    self.commands.append(line.strip())
                    if word == b"EHLO":
                        conn.sendall(b"250-localhost\r\n250 AUTH PLAIN\r\n")
                    elif word == b"AUTH":
                        conn.sendall(b"235 ok\r\n")
                    elif word == b"DATA":
                        conn.sendall(b"354 go on\r\n")
                        for part in lines:
                            if part == b".\r\n":
                                break
                            self.data += part
                        conn.sendall(b"250 kept\r\n")
                    elif word == b"QUIT":
                        conn.sendall(b"221 bye\r\n")
                        return
                    else:
                        conn.sendall(b"250 ok\r\n")
        except OSError:
            pass                                    # the test of a certificate nobody trusts ends here

    def cfg(self):
        return {"host": "localhost", "port": self.port, "security": "tls", "user": "box", "password": "mail-secret-1",
                "sender": "box@example.com", "to": "me@example.com"}

    def test_a_voice_message_arrives_with_its_recording(self):
        W.send_voicemail(self.cfg(), "owner@example.com", "New voicemail for Desk", "A voice message.", b"RIFF-recording")
        self.thread.join(10)
        msg = email.message_from_bytes(self.data)
        self.assertEqual((msg["To"], msg["Subject"]), ("owner@example.com", "New voicemail for Desk"))
        parts = [p for p in msg.walk() if p.get_content_type() == "audio/wav"]
        self.assertEqual((len(parts), parts[0].get_filename(), parts[0].get_payload(decode=True)), (1, "voicemail.wav", b"RIFF-recording"))
        self.assertTrue(any(c.startswith(b"AUTH PLAIN") for c in self.commands))

    def test_a_certificate_nobody_trusts_gets_no_password(self):
        os.environ.pop("SSL_CERT_FILE")
        with self.assertRaises(ssl.SSLError):
            W.send_email(self.cfg(), "test", "test")
        self.assertEqual(self.commands, [])
        os.environ["SSL_CERT_FILE"] = self.cert


class VoicemailByMail(test_backup.Base):
    def setUp(self):
        super().setUp()
        self.ext = self.fill(self.box)["ext"]
        self.now, self.mails, self.broken = 1000, [], False
        app = App(self.box.data, self.box.helper.handle, secure=False, transfer=self.box.transfer)

        def send(cfg, to, subject, body, audio):
            if self.broken:
                raise OSError("no route")
            self.mails.append((to, subject, audio))

        self.watch = W.Watch(app, clock=lambda: self.now, senders={"voicemail": send})
        self.watch.set("alerts", {"email": {"host": "smtp.example.com", "sender": "box@example.com"}})

    def message(self, number, when, name="msg0001"):
        inbox = os.path.join(self.box.vm, "fusionvoice", self.ext, "INBOX")
        with open(os.path.join(inbox, name + ".txt"), "w") as f:
            f.write(f"[message]\ncallerid=<{number}>\norigtime={when}\nduration=7\n")
        with open(os.path.join(inbox, name + ".wav"), "wb") as f:
            f.write(b"RIFF" + number.encode())

    def test_only_new_messages_go_to_the_address_and_only_once(self):
        self.message("0000000001", 500, "msg0000")                     # there before anybody gave an address
        self.assertEqual(self.watch.forward_voicemail(), 0)            # no address yet
        self.ask(self.box, "ext.update", ext=self.ext, email="me@example.com")
        self.assertEqual(self.watch.forward_voicemail(), 0)
        self.message("0000000002", 1100)
        self.now = 1160
        self.assertEqual(self.watch.forward_voicemail(), 1)
        self.assertEqual(self.watch.forward_voicemail(), 0)
        to, subject, audio = self.mails[0]
        self.assertEqual((to, audio), ("me@example.com", b"RIFF0000000002"))
        self.assertIn("from 0000000002", subject)

    def test_a_mail_that_fails_is_tried_again_and_then_left_alone(self):
        self.ask(self.box, "ext.update", ext=self.ext, email="me@example.com")
        self.watch.forward_voicemail()
        self.message("0000000003", 1100)
        self.broken = True
        for _ in range(W.MAIL_TRIES + 3):
            self.watch.forward_voicemail()
        notes = [h["text"] for h in self.watch.state()["history"]]
        self.assertEqual(len(notes), 2, notes)                         # said once at first, once when giving up
        self.broken = False
        self.assertEqual(self.watch.forward_voicemail(), 0)

    def test_bad_addresses_are_refused(self):
        for bad in ("nobody", "a@b.example\nBcc: x@y.example", "a@b.example, c@d.example", "x" * 260 + "@example.com"):
            self.assertFalse(self.box.helper.handle({"op": "ext.update", "ext": self.ext, "email": bad})["ok"], bad)


if __name__ == "__main__":
    unittest.main()
