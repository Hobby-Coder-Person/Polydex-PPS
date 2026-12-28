"""Patch layers: site states, application, idempotency, backups,
newline handling, preflight abort and rollback."""

import os
import unittest

import util
from util import (SEM_CRLF, SEM_INDENTED, SEM_LF, make_install, make_log,
                  read, stock_dll, stock_exe, tempdir)
import PolydexProSetup as pps


class TestSiteStates(unittest.TestCase):
    def test_dll_states(self):
        stock = bytearray(stock_dll())
        self.assertEqual(pps.dll_site(stock)[0], "stock")
        legacy = bytearray(stock_dll())
        legacy[0x2f80:0x2f8a] = pps.DLL_STUB_LEGACY
        self.assertEqual(pps.dll_site(legacy)[0], "enabled")
        new = bytearray(stock_dll())
        new[0x2f80:0x2f8a] = pps.DLL_STUB
        self.assertEqual(pps.dll_site(new)[0], "enabled")
        junk = bytearray(stock_dll())
        junk[0x2f80:0x2f90] = b"\x90" * 16
        self.assertEqual(pps.dll_site(junk)[0], "unknown")

    def test_exe_states(self):
        sites = pps.exe_sites(bytearray(stock_exe()))
        self.assertEqual([s for _g, s, _f in sites], ["stock", "stock"])
        patched = bytearray(stock_exe())
        patched[0x141b80:0x141b83] = pps.EXE_GETTERS[0]["stub"]
        sites = pps.exe_sites(patched)
        self.assertEqual([s for _g, s, _f in sites], ["enabled", "stock"])

    def test_semantic_states(self):
        self.assertEqual(pps.semantic_site(SEM_LF), "stock")
        self.assertEqual(pps.semantic_site(SEM_CRLF), "stock")
        self.assertEqual(pps.semantic_site(SEM_INDENTED), "unknown")
        self.assertEqual(
            pps.semantic_site(SEM_LF + pps.shim_text("\n")), "enabled")
        self.assertEqual(
            pps.semantic_site(SEM_CRLF + pps.shim_text("\r\n")), "enabled")
        # two top-level imports are ambiguous
        self.assertEqual(pps.semantic_site(SEM_LF + "import polydex\n"),
                         "unknown")


class TestApplyAndIdempotency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.install = make_install(self.tmp.name)
        self.log = make_log(self.tmp.name)
        self.addCleanup(self.log.close)

    def test_apply_all_layers(self):
        plan = pps.preflight(self.install, self.log)
        self.assertIsNotNone(plan)
        self.assertTrue(pps.apply_layers(self.install, plan, self.log,
                                         dry=False))
        dll = read(os.path.join(self.install, "entitlement.dll"))
        self.assertEqual(dll[0x2f80:0x2f8a], pps.DLL_STUB)
        exe = read(os.path.join(self.install, "Polydex.exe"))
        self.assertEqual(exe[0x141b80:0x141b83], pps.EXE_GETTERS[0]["stub"])
        self.assertEqual(exe[0x141f40:0x141f43], pps.EXE_GETTERS[1]["stub"])
        sem = read(os.path.join(self.install, pps.SEM_REL)).decode()
        self.assertIn(pps.shim_text("\n"), sem)

    def test_apply_is_idempotent_without_rewrites(self):
        pps.apply_layers(self.install, pps.preflight(self.install, self.log),
                         self.log, dry=False)
        dll_path = os.path.join(self.install, "entitlement.dll")
        exe_path = os.path.join(self.install, "Polydex.exe")
        before = (os.path.getmtime(dll_path), os.path.getmtime(exe_path))
        plan = pps.preflight(self.install, self.log)
        pps.apply_layers(self.install, plan, self.log, dry=False)
        after = (os.path.getmtime(dll_path), os.path.getmtime(exe_path))
        self.assertEqual(before, after)          # nothing was rewritten
        self.assertFalse(os.path.exists(dll_path + ".pps-tmp"))
        self.assertFalse(os.path.exists(exe_path + ".pps-tmp"))

    def test_partial_failure_mutates_nothing(self):
        # stock DLL but an unknown exe site -> preflight must abort before
        # any write, and no backups may appear
        bad_exe = stock_exe({0x141f40: b"\x00" * 8})
        make_install(self.tmp.name, exe=bad_exe)
        install = os.path.join(self.tmp.name, "Polydex")
        plan = pps.preflight(install, self.log)
        self.assertIsNone(plan)
        self.assertFalse(os.path.exists(
            os.path.join(install, "entitlement.dll.bak")))
        self.assertEqual(read(os.path.join(install, "entitlement.dll")),
                         stock_dll())

    def test_semantic_crlf_preserved(self):
        install = make_install(os.path.join(self.tmp.name, "crlf"),
                               sem=SEM_CRLF)
        plan = pps.preflight(install, self.log)
        pps.apply_layers(install, plan, self.log, dry=False)
        text = read(os.path.join(install, pps.SEM_REL)).decode()
        self.assertIn(pps.shim_text("\r\n"), text)
        # no lone LF was introduced anywhere
        self.assertEqual(text.count("\n"), text.count("\r\n"))

    def test_semantic_indented_import_refused(self):
        install = make_install(os.path.join(self.tmp.name, "ind"),
                               sem=SEM_INDENTED)
        plan = pps.preflight(install, self.log)
        self.assertIsNone(plan)
        # nothing was written into the file
        self.assertEqual(read(os.path.join(install, pps.SEM_REL)).decode(),
                         SEM_INDENTED)

    def test_semantic_restore_roundtrip(self):
        pps.apply_layers(self.install, pps.preflight(self.install, self.log),
                         self.log, dry=False)
        self.assertTrue(pps.restore_semantic(self.install, self.log,
                                             dry=False))
        self.assertEqual(read(os.path.join(self.install, pps.SEM_REL)
                              ).decode(), SEM_LF)

    def test_pycache_cleared(self):
        pycache = os.path.join(self.install, os.path.dirname(pps.SEM_REL),
                               "__pycache__")
        os.makedirs(pycache, exist_ok=True)
        open(os.path.join(pycache, "__init__.cpython-311.pc"), "wb").close()
        pps.apply_layers(self.install, pps.preflight(self.install, self.log),
                         self.log, dry=False)
        self.assertFalse(os.path.isdir(pycache))


class TestBackups(unittest.TestCase):
    def setUp(self):
        self.tmp = tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.live = os.path.join(self.tmp.name, "entitlement.dll")
        with open(self.live, "wb") as f:
            f.write(stock_dll())
        self.log = make_log(self.tmp.name)
        self.addCleanup(self.log.close)

    def test_backup_created_from_stock(self):
        pps.fresh_backup(self.live, is_stock=True, log=self.log, dry=False)
        self.assertEqual(read(self.live + ".bak"), stock_dll())

    def test_no_backup_from_enabled_binary(self):
        with open(self.live, "wb") as f:
            f.write(stock_dll({0x2f80: pps.DLL_STUB_LEGACY}))
        pps.fresh_backup(self.live, is_stock=False, log=self.log, dry=False)
        self.assertFalse(os.path.exists(self.live + ".bak"))

    def test_stale_backup_archived_with_single_bak_suffix(self):
        with open(self.live + ".bak", "wb") as f:
            f.write(b"\x00" * 16)          # different build (size differs)
        pps.fresh_backup(self.live, is_stock=True, log=self.log, dry=False)
        self.assertFalse(os.path.exists(self.live + ".bak.bak"))  # old bug
        archived = [n for n in os.listdir(self.tmp.name)
                    if n.startswith("entitlement.dll.bak-")]
        self.assertEqual(len(archived), 1)
        self.assertEqual(read(os.path.join(self.tmp.name, archived[0])),
                         b"\x00" * 16)
        # a fresh backup replaced the archived one
        self.assertEqual(read(self.live + ".bak"), stock_dll())


if __name__ == "__main__":
    unittest.main()
