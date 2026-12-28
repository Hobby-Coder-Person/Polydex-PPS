"""Model handling, elevation arguments, process control and helpers."""

import builtins
import hashlib
import os
import ssl
import subprocess
import unittest
import urllib.error
from unittest import mock

from util import make_install, make_log, read, tempdir
import PolydexProSetup as pps


class TestElevationParams(unittest.TestCase):
    APPDATA = r"C:\Users\u\AppData\Roaming"

    def _params(self, argv, frozen=False):
        with mock.patch.object(pps.sys, "frozen", frozen, create=True):
            with mock.patch.dict(os.environ, {"APPDATA": self.APPDATA}):
                return pps.elevation_params(argv)

    def test_trailing_backslash_survives_quoting(self):
        # the 1.0.0 bug: a naive quote turned a trailing backslash into an
        # escaped quote, swallowing the next flag. list2cmdline doubles it.
        params = self._params([r"--install-dir",
                               r"C:\Program Files\Polydex\Polydex\\",
                               "--no-model"])
        self.assertIn(r'"C:\Program Files\Polydex\Polydex\\\\"', params)
        self.assertIn("--no-model", params)

    def test_appdata_forwarded_to_elevated_child(self):
        params = self._params(["--no-model"])
        self.assertIn("--appdata", params)
        self.assertIn(self.APPDATA, params)

    def test_appdata_not_duplicated(self):
        params = self._params(["--appdata", "X:\\mine", "--no-model"])
        self.assertEqual(params.count("--appdata"), 1)
        params = self._params(["--appdata=X:\\mine", "--no-model"])
        self.assertNotIn(" --appdata ", " " + params + " ")

    def test_frozen_uses_argv_directly(self):
        params = self._params(["--no-model"], frozen=True)
        self.assertEqual(params, subprocess.list2cmdline(
            ["--no-model", "--appdata", self.APPDATA]))


class FakeResponse:
    def __init__(self, data, length):
        self.data = data
        self.pos = 0
        self.headers = {"Content-Length": str(length)}

    def read(self, n=-1):
        if n < 0:
            n = len(self.data)
        chunk = self.data[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestFetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.log = make_log(self.tmp.name)
        self.addCleanup(self.log.close)
        self.sleep = mock.patch.object(pps.time, "sleep", lambda s: None)
        self.sleep.start()
        self.addCleanup(self.sleep.stop)
        self.content = b"x" * 100
        self.h = hashlib.sha256(self.content).hexdigest()

    def _fetch(self, resp):
        with mock.patch.object(pps.urllib.request, "urlopen",
                               return_value=resp):
            pps.fetch("https://example.invalid/file",
                      os.path.join(self.tmp.name, "f.bin"),
                      self.log, len(self.content), self.h)

    def test_complete_download_passes(self):
        self._fetch(FakeResponse(self.content, len(self.content)))
        self.assertEqual(read(os.path.join(self.tmp.name, "f.bin")),
                         self.content)

    def test_truncated_download_fails(self):
        with self.assertRaises(pps.SetupError):
            self._fetch(FakeResponse(self.content[:50], len(self.content)))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "f.bin")))

    def test_hash_mismatch_fails(self):
        other = b"y" * 100
        with self.assertRaises(pps.SetupError):
            self._fetch(FakeResponse(other, len(other)))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "f.bin")))

    def test_cert_verify_failure_logs_a_hint(self):
        # a cold Windows certificate store fails TLS verification; the
        # user gets one actionable hint and the retry loop still runs
        bad = urllib.error.URLError(
            ssl.SSLCertVerificationError("certificate verify failed"))
        log_path = os.path.join(self.tmp.name, "hint.log")
        log = pps.Log(log_path)
        self.addCleanup(log.close)
        with mock.patch.object(pps.urllib.request, "urlopen") as up:
            up.side_effect = bad
            with self.assertRaises(pps.SetupError):
                pps.fetch("https://example.invalid/f.bin",
                          os.path.join(self.tmp.name, "f.bin"),
                          log, len(self.content), self.h)
        self.assertEqual(up.call_count, 3)       # all attempts were made
        with open(log_path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("certificate store", text)  # the hint
        self.assertEqual(text.count("certificate store"), 1)  # once only


class TestPlaceFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src.bin")
        with open(self.src, "wb") as f:
            f.write(b"payload")

    def test_hardlinked_not_copied(self):
        dst = os.path.join(self.tmp.name, "dst.bin")
        pps.place_file(self.src, dst)
        self.assertTrue(os.path.samefile(self.src, dst))
        # idempotent second call
        pps.place_file(self.src, dst)
        self.assertTrue(os.path.samefile(self.src, dst))

    def test_falls_back_to_copy(self):
        dst = os.path.join(self.tmp.name, "dst.bin")
        with open(dst, "wb") as f:
            f.write(b"stale")
        with mock.patch.object(pps.os, "link",
                               side_effect=OSError("no links")):
            pps.place_file(self.src, dst)
        self.assertEqual(read(dst), b"payload")
        self.assertFalse(os.path.samefile(self.src, dst))


class TestModelPins(unittest.TestCase):
    def test_pins_are_wellformed(self):
        self.assertEqual(len(pps.MODEL_FILES), 3)
        for remote, name, size, h in pps.MODEL_FILES:
            self.assertRegex(name, r"\.(onnx|model)$")
            self.assertGreater(size, 1_000_000)
            self.assertEqual(len(h), 64)
            int(h, 16)
        self.assertEqual(len(pps.HF_REVISION), 40)
        int(pps.HF_REVISION, 16)

    def test_manifest_lists_the_files(self):
        self.assertEqual(pps.MANIFEST["files"],
                         [f[1] for f in pps.MODEL_FILES])
        self.assertEqual(pps.MANIFEST["model_id"], pps.MODEL_ID)


class TestLocateInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.install = make_install(self.tmp.name)
        self.log = make_log(self.tmp.name)
        self.addCleanup(self.log.close)

    def test_explicit_path_is_authoritative(self):
        self.assertEqual(pps.locate_install(self.install, self.log),
                         self.install)

    def test_explicit_parent_resolves_nested(self):
        self.assertEqual(
            pps.locate_install(os.path.dirname(self.install), self.log),
            self.install)

    def test_explicit_wrong_path_does_not_fall_back(self):
        bogus = os.path.join(self.tmp.name, "nowhere")
        self.assertIsNone(pps.locate_install(bogus, self.log))


class TestStopApp(unittest.TestCase):
    def test_kills_the_process_tree(self):
        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with tempdir() as t:
            log = pps.Log(os.path.join(t, "log"))
            with mock.patch.object(pps.subprocess, "run", fake_run), \
                    mock.patch.object(pps, "_polydex_running",
                                     lambda: False):
                pps.stop_app(log)
            log.close()
        self.assertEqual(calls[0], ["taskkill", "/f", "/t",
                                    "/im", "Polydex.exe"])


class TestHelpers(unittest.TestCase):
    def test_file_sha256(self):
        with tempdir() as t:
            p = os.path.join(t, "f")
            with open(p, "wb") as f:
                f.write(b"abc")
            self.assertEqual(pps.file_sha256(p),
                             hashlib.sha256(b"abc").hexdigest())

    def test_atomic_write_leaves_no_temp(self):
        with tempdir() as t:
            p = os.path.join(t, "f.bin")
            pps.atomic_write_bytes(p, b"data")
            self.assertEqual(read(p), b"data")
            self.assertEqual(os.listdir(t), ["f.bin"])

    def test_shim_text_styles(self):
        self.assertIn("\r\n", pps.shim_text("\r\n"))
        self.assertNotIn("\r", pps.shim_text("\n"))

    def test_stub_layout(self):
        # C7 00 <imm32>: the new stub pins valid=1, pro=1, trial=0; the
        # legacy 1.0.0 stub (trial byte set) is recognized, never rewritten
        self.assertEqual(pps.DLL_STUB[5:9], bytes.fromhex("01010000"))
        self.assertEqual(pps.DLL_STUB_LEGACY[5:9],
                         bytes.fromhex("01010100"))
        self.assertEqual(len(pps.DLL_STUB), len(pps.DLL_STUB_LEGACY))

    def test_maybe_pause_never_blocks_automation(self):
        args = mock.Mock(no_pause=True)
        with mock.patch.object(builtins, "input",
                               side_effect=AssertionError("paused")):
            pps.maybe_pause(args)            # --no-pause: instant
        with mock.patch.dict(os.environ, {"PPS_NO_PAUSE": "1"}):
            pps.maybe_pause(mock.Mock(no_pause=False))
        with mock.patch.object(pps.sys, "stdin",
                               mock.Mock(isatty=lambda: False)):
            pps.maybe_pause(mock.Mock(no_pause=False))  # piped stdin


if __name__ == "__main__":
    unittest.main()
