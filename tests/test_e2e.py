"""End-to-end runs of main() against fake Polydex install trees.

The fake exe has no version resource, so install/restore flows pass
--force-version; elevation is stubbed (the real UAC path is exercised in
the release VM validation, not in unit tests).
"""

import os
import unittest
from unittest import mock

from util import SEM_LF, make_install, read, stock_dll, stock_exe, tempdir
import PolydexProSetup as pps


def setUpModule():
    os.environ["PPS_NO_PAUSE"] = "1"


def call_main(argv):
    with mock.patch("sys.argv", ["PolydexProSetup.py"] + argv):
        with mock.patch.object(pps, "is_admin", lambda: True):
            return pps.main()


class E2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.install = make_install(self.tmp.name)
        self.log = os.path.join(self.tmp.name, "run.log")

    def argv(self, *extra):
        return ["--install-dir", self.install, "--force-version",
                "--log", self.log] + list(extra)

    def test_dry_run_changes_nothing(self):
        before = read(os.path.join(self.install, "entitlement.dll"))
        code = call_main(self.argv("--no-model", "--dry-run"))
        self.assertEqual(code, 0)
        self.assertEqual(read(os.path.join(self.install, "entitlement.dll")),
                         before)
        self.assertFalse(os.path.exists(
            os.path.join(self.install, "entitlement.dll.bak")))

    def test_full_install_then_idempotent_rerun(self):
        code = call_main(self.argv("--no-model"))
        self.assertEqual(code, 0)
        dll = read(os.path.join(self.install, "entitlement.dll"))
        self.assertEqual(dll[0x2f80:0x2f8a], pps.DLL_STUB)
        exe = read(os.path.join(self.install, "Polydex.exe"))
        self.assertEqual(exe[0x141b80:0x141b83],
                         pps.EXE_GETTERS[0]["stub"])
        self.assertEqual(exe[0x141f40:0x141f43],
                         pps.EXE_GETTERS[1]["stub"])
        sem = read(os.path.join(self.install, pps.SEM_REL)).decode()
        self.assertIn(pps.shim_text("\n"), sem)
        self.assertEqual(read(os.path.join(self.install,
                                           "entitlement.dll.bak")),
                         stock_dll())
        # second run: green, and no file is touched
        dll_p = os.path.join(self.install, "entitlement.dll")
        exe_p = os.path.join(self.install, "Polydex.exe")
        mtimes = (os.path.getmtime(dll_p), os.path.getmtime(exe_p))
        code = call_main(self.argv("--no-model"))
        self.assertEqual(code, 0)
        self.assertEqual((os.path.getmtime(dll_p), os.path.getmtime(exe_p)),
                         mtimes)

    def test_restore_roundtrip(self):
        self.assertEqual(call_main(self.argv("--no-model")), 0)
        self.assertEqual(call_main(self.argv("--restore")), 0)
        self.assertEqual(read(os.path.join(self.install, "entitlement.dll")),
                         stock_dll())
        exe = read(os.path.join(self.install, "Polydex.exe"))
        self.assertEqual(exe[0x141b80:0x141b88],
                         pps.EXE_GETTERS[0]["stock"])
        self.assertEqual(read(os.path.join(self.install, pps.SEM_REL)
                              ).decode(), SEM_LF)

    def test_restore_purge_model_verified(self):
        appdata = os.path.join(self.tmp.name, "appdata")
        models = os.path.join(appdata, "Polydex", "models",
                               pps.MODEL_ID)
        os.makedirs(models)
        open(os.path.join(models, "text_model.onnx"), "wb").close()
        code = call_main(self.argv("--restore", "--purge-model",
                                   "--appdata", appdata))
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(
            os.path.join(appdata, "Polydex", "models")))

    def test_partial_failure_leaves_everything_untouched(self):
        # dll stock, one exe getter corrupted: the run must fail with the
        # dll still stock and no backups taken (the 1.0.0 bug wrote the
        # dll before discovering the exe mismatch)
        bad_exe = stock_exe({0x141f40: b"\x11" * 8})
        bad_install = make_install(os.path.join(self.tmp.name, "bad"),
                                   exe=bad_exe)
        argv = ["--install-dir", bad_install, "--force-version",
                "--no-model", "--log", self.log]
        self.assertEqual(call_main(argv), 1)
        self.assertEqual(read(os.path.join(bad_install,
                                           "entitlement.dll")),
                         stock_dll())
        self.assertFalse(os.path.exists(
            os.path.join(bad_install, "entitlement.dll.bak")))

    def test_unknown_install_dir_refuses_to_guess(self):
        argv = ["--install-dir", os.path.join(self.tmp.name, "missing"),
                "--no-model", "--log", self.log]
        self.assertEqual(call_main(argv), 1)
        with open(self.log, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("refusing to guess", log)

    def test_missing_appdata_guard(self):
        with mock.patch.dict(os.environ, {"APPDATA": ""}):
            argv = ["--install-dir", self.install, "--force-version",
                    "--log", self.log]
            self.assertEqual(call_main(argv), 1)
        with open(self.log, encoding="utf-8") as f:
            self.assertIn("--appdata", f.read())

    def test_version_flag_exits_zero(self):
        with mock.patch("sys.argv", ["PolydexProSetup.py", "--version"]):
            with self.assertRaises(SystemExit) as cm:
                pps.main()
        self.assertEqual(cm.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
