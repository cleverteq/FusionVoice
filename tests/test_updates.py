"""Signed updates, without a device: real openssl signatures on real packages; installing itself is replaced by a stand-in."""
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "installer"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import release     # noqa: E402
import updates     # noqa: E402

INIT = "engine/fusionvoice/__init__.py"


def version_file(v):
    return {INIT: f'__version__ = "{v}"\n'.encode()}


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed")
class Updates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        k = cls.keys.name
        cls.key, _ = release.keygen(os.path.join(k, "private"), passphrase=False, public_dir=os.path.join(k, "trust"))
        cls.other, _ = release.keygen(os.path.join(k, "private2"), name="stranger", passphrase=False, public_dir=os.path.join(k, "trust2"))
        cls.trust, cls.trust2 = os.path.join(k, "trust"), os.path.join(k, "trust2")

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.saved = {n: getattr(updates, n) for n in ("KEYS", "WORK", "CONFIG", "CODE", "REQUEST", "lock", "active_calls", "back_up", "finish")}
        updates.KEYS, updates.WORK, updates.CONFIG = self.trust, os.path.join(t, "work"), os.path.join(t, "update.json")
        updates.CODE, updates.REQUEST = os.path.join(t, "code"), os.path.join(t, "request")
        os.makedirs(os.path.join(updates.CODE, "fusionvoice"))
        with open(os.path.join(updates.CODE, "fusionvoice", "__init__.py"), "w") as f:
            f.write('__version__ = "0.1.0"\n')
        self.installed = []
        updates.lock = lambda: io.StringIO()
        updates.active_calls = lambda: 0
        updates.back_up = lambda: "previous"
        updates.finish = lambda new, version, previous, before: self.installed.append((version, updates.installed_version(os.path.join(new, "engine")))) or updates.set_status("done", "ok")

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(updates, n, v)
        self.tmp.cleanup()

    def release(self, version, key=None, trusted=None, **kw):
        out = os.path.join(self.tmp.name, "rel-" + version)
        release.build(key or self.key, out, notes="new things", trusted=trusted or self.trust, replace=version_file(version), **kw)
        return out

    def test_a_newer_signed_release_is_found_and_installed(self):
        source = self.release("0.2.0")
        r = updates.run("check", source)
        self.assertEqual((r["state"], r["available"], r["current"]), ("available", "0.2.0", "0.1.0"))
        self.assertEqual(self.installed, [])
        self.assertEqual(updates.run("install", source)["state"], "done")
        self.assertEqual(self.installed, [("0.2.0", "0.2.0")])

    def test_same_and_older_versions_are_not_installed(self):
        for v in ("0.1.0", "0.0.9"):
            self.assertEqual(updates.run("install", self.release(v))["state"], "uptodate")
        self.assertEqual(self.installed, [])

    def test_wrong_key_and_no_key(self):
        source = self.release("0.3.0", key=self.other, trusted=self.trust2)
        r = updates.run("install", source)
        self.assertEqual(r["state"], "failed")
        self.assertIn("NOT signed", r["message"])
        updates.KEYS = os.path.join(self.tmp.name, "nokeys")
        self.assertIn("no update key", updates.run("install", self.release("0.4.0"))["message"])
        self.assertEqual(self.installed, [])

    def test_changed_description_or_package_is_refused(self):
        source = self.release("0.2.0")
        manifest = os.path.join(source, "latest.json")
        with open(manifest) as f:
            text = f.read()
        with open(manifest, "w", newline="\n") as f:
            f.write(text.replace("new things", "other things"))
        self.assertIn("NOT signed", updates.run("install", source)["message"])
        source = self.release("0.5.0")
        package = os.path.join(source, "fusionvoice-0.5.0.tar.gz")
        with open(package, "r+b") as f:
            f.seek(100)
            byte = f.read(1)
            f.seek(100)
            f.write(bytes([byte[0] ^ 1]))
        self.assertIn("does not match", updates.run("install", source)["message"])
        self.assertEqual(self.installed, [])

    def test_a_package_may_not_leave_its_folder(self):
        for name, kind in (("../evil", tarfile.REGTYPE), ("/etc/passwd", tarfile.REGTYPE), ("installer/link", tarfile.SYMTYPE), ("etc/x", tarfile.REGTYPE)):
            path = os.path.join(self.tmp.name, "bad.tar.gz")
            with tarfile.open(path, "w:gz") as tf:
                info = tarfile.TarInfo(name)
                info.type, info.linkname = kind, "/etc/shadow"
                tf.addfile(info)
            with self.assertRaises(updates.UpdateError, msg=name):
                updates.unpack(path, os.path.join(self.tmp.name, "out"))

    def test_a_call_in_progress_postpones(self):
        updates.active_calls = lambda: 2
        source = self.release("0.2.0")
        self.assertIn("call is in progress", updates.run("install", source)["message"])
        self.assertEqual(self.installed, [])
        self.assertEqual(updates.run("install", source, force=True)["state"], "done")

    def test_only_https_addresses(self):
        for bad in ("http://example.com/r", "ftp://example.com/r", "file:///etc", "example.com"):
            with self.assertRaises(updates.UpdateError, msg=bad):
                updates.check_source(bad)
        self.assertEqual(updates.check_source("https://example.com/r"), "https://example.com/r/")

    def test_only_known_words_are_taken_from_the_request(self):
        for text, word in (("check\n", "check"), ("install", "install"), ("network\n", "network"), ("install; reboot", ""), ("x" * 500, "")):
            with open(updates.REQUEST, "w") as f:
                f.write(text)
            self.assertEqual(updates.take_request(), word, text[:20])
            self.assertFalse(os.path.exists(updates.REQUEST))

    def test_an_older_version_only_when_asked_for(self):
        older = os.path.join(self.release("0.0.9"), "fusionvoice-0.0.9.fvfw")
        r = updates.run("install", bundle=older)
        self.assertEqual((r["state"], self.installed), ("uptodate", []))
        self.assertIn("older version", r["message"])
        self.assertEqual(updates.run("install", bundle=older, older=True)["state"], "done")
        self.assertEqual(self.installed, [("0.0.9", "0.0.9")])
        for word in ("previous", "factory-reset", "upload " + "a" * 32 + " older"):
            with open(updates.REQUEST, "w") as f:
                f.write(word)
            self.assertEqual(updates.take_request(), word)

    def test_going_back_to_the_kept_version(self):
        self.assertEqual(updates.go_previous()["state"], "failed")                  # nothing kept yet
        kept = os.path.join(updates.private(), "previous", "code", "fusionvoice")
        os.makedirs(kept)
        with open(os.path.join(kept, "__init__.py"), "w") as f:
            f.write('__version__ = "0.0.8"\n')
        self.assertEqual(updates.previous_version(), "0.0.8")
        updates.finish = lambda new, version, previous, before: {"state": "done", "version": version, "from": new}   # tearDown restores it
        r = updates.go_previous()
        self.assertEqual(r["version"], "0.0.8")
        self.assertTrue(os.path.isfile(os.path.join(r["from"], "fusionvoice", "__init__.py")))

    def test_the_web_page_sets_the_update_address(self):
        for text in ("source on https://updates.example.com/fv\n", "source off -\n"):
            with open(updates.REQUEST, "w") as f:
                f.write(text)
            self.assertEqual(updates.take_request(), text.strip())
        for text in ("source on http://example.com/x", "source maybe https://example.com/x", "source on https://a b"):
            with open(updates.REQUEST, "w") as f:
                f.write(text)
            self.assertEqual(updates.take_request(), "", text)
        updates.save_source("on", "https://updates.example.com/fv")
        self.assertEqual(updates.config(), {"url": "https://updates.example.com/fv/", "auto": True})
        updates.save_source("off", "-")
        self.assertEqual(updates.config(), {"url": "", "auto": False})

    def test_the_private_key_stays_outside_the_project(self):
        with self.assertRaises(SystemExit):
            release.keygen(os.path.join(release.ROOT, "keys-here"), passphrase=False, public_dir=self.tmp.name)
        with self.assertRaises(SystemExit):                       # a key the devices do not know makes no release
            release.build(self.other, os.path.join(self.tmp.name, "x"), trusted=self.trust)

    def test_only_newly_failing_checks_roll_an_update_back(self):
        updates.finish = self.saved["finish"]
        runs, state = [], {"failing": [{"old problem"}, {"old problem"}]}
        real = {n: getattr(updates, n) for n in ("apply_from", "failures", "go_back")}
        self.addCleanup(lambda: [setattr(updates, n, v) for n, v in real.items()])
        updates.apply_from = lambda path: runs.append(path) or (True, "")
        updates.failures = lambda path: state["failing"].pop(0)
        updates.go_back = lambda previous, before: runs.append("back") or (True, "")
        os.makedirs(updates.WORK, exist_ok=True)
        r = updates.finish("new", "0.2.0", "previous", {"old problem"})
        self.assertEqual(r["state"], "done")
        pause, updates.time.sleep = updates.time.sleep, lambda seconds: None
        self.addCleanup(setattr, updates.time, "sleep", pause)
        state["failing"] = [{"old problem", "a slow start"}, {"old problem"}]      # fails once, right after the restart: not a reason
        self.assertEqual(updates.finish("new", "0.2.5", "previous", {"old problem"})["state"], "done")
        state["failing"] = [{"old problem", "the SIP port answers"}] * 2
        r = updates.finish("new", "0.3.0", "previous", {"old problem"})
        self.assertEqual(r["state"], "failed")
        self.assertIn("the SIP port answers", r["message"])
        self.assertEqual(runs[-1], "back")

    def test_going_back_is_tried_twice(self):
        answers = [(False, "not yet"), (True, "")]
        real = {n: getattr(updates, n) for n in ("apply_from", "failures")}
        self.addCleanup(lambda: [setattr(updates, n, v) for n, v in real.items()])
        updates.apply_from = lambda path, log="": answers.pop(0)
        updates.failures = lambda path: set()
        pause, updates.time.sleep = updates.time.sleep, lambda seconds: None
        self.addCleanup(setattr, updates.time, "sleep", pause)
        os.makedirs(os.path.join(self.tmp.name, "previous"))
        self.assertEqual(updates.go_back(os.path.join(self.tmp.name, "previous"), set()), (True, ""))
        self.assertEqual(answers, [])

    def test_release_contents(self):
        source = self.release("0.2.0")
        with tarfile.open(os.path.join(source, "fusionvoice-0.2.0.tar.gz")) as tf:
            names = tf.getnames()
        self.assertIn("installer/installer.py", names)
        self.assertIn("engine/fusionvoice/helper.py", names)
        self.assertFalse([n for n in names if n.endswith((".key", ".pyc")) or n.startswith(("docs", "tests", "bridge", "tools"))])
        with open(os.path.join(source, "latest.json")) as f:
            self.assertEqual(json.load(f)["version"], "0.2.0")
        self.assertTrue(os.path.isfile(os.path.join(source, "fusionvoice-0.2.0.fvfw")))

    def test_single_file_firmware_bundle_and_requests(self):
        source = self.release("0.2.0")
        bundle = os.path.join(source, "fusionvoice-0.2.0.fvfw")
        self.assertEqual(updates.run("install", bundle=bundle)["state"], "done")
        self.assertEqual(self.installed, [("0.2.0", "0.2.0")])
        bad = os.path.join(self.tmp.name, "bad.fvfw")
        with open(bad, "wb") as f:
            f.write(b"not a bundle")
        self.assertEqual(updates.run("install", bundle=bad)["state"], "failed")
        req = updates.REQUEST
        for good in ("os", "reboot", "upload " + "a" * 32):
            with open(req, "w", encoding="ascii") as f:
                f.write(good + "\n")
            self.assertEqual(updates.take_request(), good)
        for bad_req in ("upload ../x", "reboot now", "rm -rf"):
            with open(req, "w", encoding="ascii") as f:
                f.write(bad_req + "\n")
            self.assertEqual(updates.take_request(), "")


if __name__ == "__main__":
    unittest.main()
