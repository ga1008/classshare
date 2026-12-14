"""Phase A simulations. Exercise with tools/test_backend.py, never a real device session."""

import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.exceptions import InvalidTag

from tools.classecho_lab import contracts as lab


class LoginSimulation(unittest.TestCase):
    def test_channels_single_redeemer(self):
        for channel in ("wechat", "qq"):
            for target in ("web", "desktop"):
                with self.subTest(channel=channel, target=target):
                    c = lab.Challenge(channel, target, 3, 90)
                    self.assertFalse(c.advance("redeem", 1, channel, target, 3, c.private))
                    self.assertFalse(c.advance("confirm", 2, "unknown", target, 3))
                    self.assertFalse(c.advance("confirm", 2, channel, "wrong", 3))
                    self.assertTrue(c.advance("confirm", 2, channel, target, 3))
                    self.assertFalse(c.advance("confirm", 3, channel, target, 3))
                    self.assertFalse(c.advance("redeem", 4, channel, target, 3, b"wrong"))
                    with ThreadPoolExecutor(max_workers=12) as pool:
                        receipts = list(
                            pool.map(
                                lambda _, c=c: c.advance("redeem", 4, c.channel, c.target, 3, c.private),
                                range(200),
                            )
                        )
                    self.assertEqual(sum(receipts), 1)

    def test_cancel_expiry_and_unbinding(self):
        for cancel, moment, revision in [(True, 6, 1), (False, 90, 1), (False, 6, 2)]:
            c = lab.Challenge("qq", "web", 1, 90)
            self.assertTrue(c.advance("confirm", 5, "qq", "web", 1))
            if cancel:
                self.assertTrue(c.advance("cancel", 6, "qq", "web", 1))
            self.assertFalse(c.advance("redeem", moment, "qq", "web", revision, c.private))


class HandoffSimulation(unittest.TestCase):
    def setUp(self):
        self.public = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.personal = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = secrets.token_bytes(32)
        self.note = b"PRIVATE-TEACHER-A"
        lab.seal(self.public, self.key, "a", 0, self.note)
        self.home = lab.namespace(self.public, self.key, "a")

    def test_power_loss_and_reset(self):
        shutil.copytree(self.home, lab.namespace(self.personal, self.key, "a"))
        # Simulate a process dying in its own scratch while writing an uncommitted segment.
        child = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                (
                    "import os;f=open('1.part','xb');f.write(os.urandom(64));"
                    "f.flush();os.fsync(f.fileno());os._exit(71)"
                ),
            ],
            cwd=self.home,
            check=False,
            timeout=15,
        )
        self.assertEqual(child.returncode, 71)
        self.assertEqual(lab.recover(self.public, self.key, "a", 2), ({0: self.note}, [1]))
        self.assertNotIn(self.note, (self.home / "0.sealed").read_bytes())
        b = secrets.token_bytes(32)
        self.assertEqual(lab.recover(self.public, b, "a", 2), ({}, [0, 1]))
        shutil.copytree(self.home, lab.namespace(self.public, b, "a"))
        with self.assertRaises(InvalidTag):
            lab.recover(self.public, b, "a", 2)
        lab.seal(self.public, b, "b", 1, b"private-b")
        self.assertEqual(lab.recover(self.public, b, "b", 2), ({1: b"private-b"}, [0]))
        # Reset only this test's synthetic cache.
        for name in ("0.sealed", "1.part"):
            (self.home / name).unlink()
        self.assertEqual(lab.recover(self.public, self.key, "a", 2), ({}, [0, 1]))
        self.assertEqual(lab.recover(self.personal, self.key, "a", 2), ({0: self.note}, [1]))

    def test_corrupt_segment_and_rebinding_rejected(self):
        shutil.copytree(self.home, lab.namespace(self.public, self.key, "another-class"))
        with self.assertRaises(FileExistsError):
            lab.seal(self.public, self.key, "a", 0, b"late")
        self.assertEqual(lab.recover(self.public, self.key, "a", 1), ({0: self.note}, []))
        with self.assertRaises(InvalidTag):
            lab.recover(self.public, self.key, "another-class", 1)
        path = self.home / "0.sealed"
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaises(InvalidTag):
            lab.recover(self.public, self.key, "a", 1)


class StyleCorpus(unittest.TestCase):
    def test_owner_source_and_withdrawal(self):
        fixture = json.loads(Path(lab.__file__).with_name("fixture.json").read_text(encoding="utf8"))
        a = lab.examples(fixture, "teacher-a", set())
        b = lab.examples(fixture, "teacher-b", set())
        self.assertEqual(set(a), {("net-01", 1000), ("net-01", 12400)})
        self.assertEqual(set(b), {("net-02", 1700), ("net-02", 9200)})
        self.assertIn("楼栋", a["net-01", 1000])
        self.assertIn("二进制", b["net-02", 1700])
        self.assertNotIn(fixture["ai"], list(a.values()) + list(b.values()))
        self.assertEqual(lab.examples(fixture, "student", set()), {})
        removed = {("net-01", 1000)}
        after = lab.examples(fixture, "teacher-a", removed)
        self.assertEqual(set(after), {("net-01", 12400)})
        self.assertEqual(lab.examples(fixture, "teacher-a", removed), after)
        self.assertEqual(lab.examples(fixture, "teacher-b", removed), b)
