import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "engine"))
from fusionvoice import wiring as W   # noqa: E402

STATE = {"extensions": [{"ext": "1001", "name": "Desk", "md5": "a" * 32}]}


def read(*p):
    with open(os.path.join(*p), encoding="utf-8", newline="") as f:
        return f.read()


class Wiring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for name, text in (("pjsip.conf", "; sample\n"), ("extensions.conf", "[general]\n"), ("modules.conf", "[modules]\nautoload=yes\n"), ("rtp.conf", "[general]\nrtpstart=1\n")):
            with open(os.path.join(self.root, name), "w", encoding="utf-8", newline="") as f:
                f.write(text)

    def tearDown(self):
        self.tmp.cleanup()

    def test_apply_backs_up_and_is_idempotent(self):
        first = W.apply(STATE, self.root)
        self.assertEqual(sorted(first), sorted(["confbridge.conf", "extensions.conf", "modules.conf", "pjsip.conf", "queues.conf", "rtp.conf", "fusionvoice/confbridge.conf", "fusionvoice/extensions.conf", "fusionvoice/pjsip.conf", "fusionvoice/queues.conf", "fusionvoice/rtp.conf", "fusionvoice/transport.conf", "fusionvoice/voicemail.conf", "voicemail.conf"]))
        self.assertEqual(W.apply(STATE, self.root), [])
        self.assertIn('#include "fusionvoice/pjsip.conf"', read(self.root, "pjsip.conf"))
        self.assertEqual(read(self.root, "pjsip.conf" + W.BACKUP), "; sample\n")
        self.assertEqual(read(self.root, "rtp.conf" + W.BACKUP), "[general]\nrtpstart=1\n")
        self.assertIn('#include "fusionvoice/rtp.conf"', read(self.root, "rtp.conf"))
        self.assertIn("[modules]\n; added by fusionvoice\nnoload => chan_sip.so\nnoload => chan_iax2.so\n", read(self.root, "modules.conf"))

    def test_only_the_changed_file_is_rewritten(self):
        W.apply(STATE, self.root)
        more = {"extensions": STATE["extensions"] + [{"ext": "1002", "name": "Two", "md5": "b" * 32}]}
        self.assertEqual(sorted(W.apply(more, self.root)), ["fusionvoice/extensions.conf", "fusionvoice/pjsip.conf"])

    def test_noload_not_doubled(self):
        out = W.add_noload("[modules]\nnoload => chan_sip.so ; by the distribution\n")
        self.assertEqual(out.count("chan_sip.so"), 1)
        self.assertIn("noload => chan_iax2.so", out)
        self.assertEqual(W.add_noload(out), out)


if __name__ == "__main__":
    unittest.main()
