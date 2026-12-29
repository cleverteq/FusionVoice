"""Limits that must hold: recording needs the two-factor code however it is asked for, wrong attempts are counted per address and per account
(also when many arrive together), and the root services do not read or write through links in folders that other accounts own."""
import concurrent.futures
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "engine"))
sys.path.insert(0, os.path.join(HERE, "..", "installer"))
sys.path.insert(0, HERE)
import updates                                  # noqa: E402
from fusionvoice import backup as B           # noqa: E402
from fusionvoice import rules as R            # noqa: E402
from fusionvoice import webauth as W            # noqa: E402
from fusionvoice.web import needs_code          # noqa: E402
import test_helper                              # noqa: E402

PASSWORD = "a-long-password-1"


class Recording(test_helper.Base):
    def test_every_way_of_saying_on_needs_the_code(self):
        for value in (True, 1, "no", "false", [0]):
            for req in ({"op": "inbound.save", "rule": {"record": value}}, {"op": "queue.save", "queue": {"record": value}},
                        {"op": "conf.save", "conf": {"record": value}}):
                self.assertTrue(needs_code(req), req)
        self.assertFalse(needs_code({"op": "inbound.save", "rule": {"record": False}}))

    def test_only_true_or_false_is_accepted(self):
        for op, key, item in (("inbound.save", "rule", {"id": "all"}), ("queue.save", "queue", {"number": "3001"}),
                              ("conf.save", "conf", {"number": "4001"})):
            for value in (1, "no", None):
                self.assertIn("true or false", self.no(op, **{key: {**item, "record": value}}), (op, value))


class Destroying(unittest.TestCase):
    def test_deleting_messages_and_recordings_needs_the_code(self):
        for op in ("voicemail.delete", "recordings.delete"):
            self.assertTrue(needs_code({"op": op}), op)

    def test_many_backups_on_one_day_push_out_nothing_older(self):
        older = [f"fusionvoice-auto-202603{d:02d}-0200.fvbk" for d in (8, 9, 10)]
        burst = [f"fusionvoice-auto-20260311-10{m:02d}.fvbk" for m in range(20)]
        drop = B.surplus(older + burst, 4)
        self.assertEqual(sorted(set(older + burst) - set(drop)), older + [burst[-1]])
        self.assertEqual(B.surplus(older, 2), [older[0]])


class CallerNumbers(test_helper.Base):
    def test_only_digits_of_a_caller_number_reach_the_dialplan_expression(self):
        state = R.clean_state({"trunks": [{"id": "line", "name": "Line", "kind": "bridge", "caller_header": "X-Caller"}],
                               "inbound": [{"id": "vip", "callers": ["+919000012345"], "ring": []}]})
        plan = R.gen_dialplan(state)
        self.assertIn('"${FILTER(0-9+,${CALLERID(num)}):-10}" = "9000012345"', plan)
        self.assertIn("Set(FVCID=${FILTER(0-9+,${PJSIP_HEADER(read,X-Caller)})})", plan)
        self.assertNotIn('"${CALLERID(num)', plan)
        self.assertNotIn('"${PJSIP_HEADER', plan)


class Attempts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = W.Auth(self.tmp.name)
        for name, role in (("boss", "admin"), ("eye", "viewer")):
            self.auth.add_user(name, PASSWORD, role, must_change=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_signing_in_elsewhere_gives_no_new_guesses(self):
        for i in range(4):
            self.assertEqual(self.auth.login("192.0.2.1", "boss", f"wrong-{i}")[0], "bad")
        self.assertEqual(self.auth.login("192.0.2.1", "eye", PASSWORD)[0], "ok")
        self.assertEqual(self.auth.login("192.0.2.1", "boss", "wrong-again")[0], "bad")
        self.assertEqual(self.auth.login("192.0.2.1", "boss", PASSWORD)[0], "locked")

    def test_an_account_is_limited_across_addresses(self):
        results = [self.auth.login(f"192.0.2.{i}", "boss", "wrong-guess")[0] for i in range(W.ACCOUNT_TRIES + 3)]
        self.assertEqual(results.count("bad"), W.ACCOUNT_TRIES)
        self.assertEqual(self.auth.login("192.0.2.200", "boss", PASSWORD)[0], "locked")
        self.assertEqual(self.auth.login("192.0.2.200", "eye", PASSWORD)[0], "ok")           # others are not affected

    def test_many_at_once_are_counted_before_they_are_checked(self):
        running, peak, real = [0], [0], W.verify_password

        def slow(password, stored):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            running[0] -= 1
            return False

        W.verify_password = slow
        self.addCleanup(setattr, W, "verify_password", real)
        with concurrent.futures.ThreadPoolExecutor(max_workers=50) as pool:
            results = list(pool.map(lambda i: self.auth.login("192.0.2.9", "boss", f"guess-{i}")[0], range(100)))
        self.assertLessEqual(results.count("bad"), W.ADDRESS_TRIES)
        self.assertLessEqual(peak[0], W.HASHES_AT_ONCE)
        self.assertEqual(self.auth.pending, {})

    def test_a_right_password_still_works_after_a_few_wrong_ones(self):
        for i in range(3):
            self.auth.login("192.0.2.3", "boss", f"wrong-{i}")
        self.assertEqual(self.auth.login("192.0.2.3", "boss", PASSWORD)[0], "ok")


class DataFiles(unittest.TestCase):
    """the copies an update makes of the settings, and the way back"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "state.json")
        self.other = os.path.join(self.tmp.name, "other")
        with open(self.other, "wb") as f:
            f.write(b"not yours")

    def tearDown(self):
        self.tmp.cleanup()

    def link(self):
        try:
            os.symlink(self.other, self.path)
        except OSError:
            self.skipTest("this system does not let the test make a link")

    def owner(self):
        st = os.stat(self.tmp.name)
        return st.st_uid, st.st_gid

    def test_an_ordinary_file_is_read_and_put_back(self):
        updates.put_file(self.path, b"settings", *self.owner())
        self.assertEqual(updates.read_plain(self.path)[0], b"settings")
        self.assertIsNone(updates.read_plain(os.path.join(self.tmp.name, "missing")))
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["other", "state.json"])

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "the box runs Linux; this system cannot refuse a link")
    def test_a_link_is_not_read(self):
        self.link()
        self.assertIsNone(updates.read_plain(self.path))

    def test_a_link_is_replaced_and_what_it_pointed_to_is_left_alone(self):
        self.link()
        updates.put_file(self.path, b"settings", *self.owner())
        self.assertFalse(os.path.islink(self.path))
        with open(self.other, "rb") as f:
            self.assertEqual(f.read(), b"not yours")


if __name__ == "__main__":
    unittest.main()
