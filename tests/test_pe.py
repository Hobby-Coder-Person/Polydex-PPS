"""va_to_fo: correct mapping plus the header and bounds validation."""

import unittest

import util
from util import build_pe
import PolydexProSetup as pps


class TestVaToFo(unittest.TestCase):
    def test_maps_va_to_file_offset(self):
        data = bytearray(build_pe(0x180000000))
        self.assertEqual(pps.va_to_fo(data, 0x180000000, 0x180003B80), 0x2f80)

    def test_rejects_bad_mz(self):
        data = bytearray(build_pe(0x180000000))
        data[0:2] = b"XX"
        with self.assertRaises(pps.SetupError):
            pps.va_to_fo(data, 0x180000000, 0x180003B80)

    def test_rejects_bad_pe_signature(self):
        data = bytearray(build_pe(0x180000000))
        data[0x80:0x84] = b"PX\x00\x00"
        with self.assertRaises(pps.SetupError):
            pps.va_to_fo(data, 0x180000000, 0x180003B80)

    def test_rejects_pe32(self):
        data = bytearray(build_pe(0x180000000))
        import struct
        struct.pack_into("<H", data, 0x80 + 24, 0x10B)
        with self.assertRaises(pps.SetupError):
            pps.va_to_fo(data, 0x180000000, 0x180003B80)

    def test_rejects_wrong_image_base(self):
        data = bytearray(build_pe(0x100000000))
        with self.assertRaises(pps.SetupError):
            pps.va_to_fo(data, 0x180000000, 0x180003B80)

    def test_rejects_va_in_uninitialized_data(self):
        # .text virtual size 0x20000 but only 0x1000 has raw data on disk
        data = bytearray(build_pe(0x180000000, vsize=0x20000, rsize=0x1000))
        with self.assertRaises(pps.SetupError):
            pps.va_to_fo(data, 0x180000000, 0x180005000)

    def test_rejects_short_file(self):
        data = bytearray(b"MZ" + b"\x00" * 0x30)
        with self.assertRaises(pps.SetupError):
            pps.va_to_fo(data, 0x180000000, 0x180003B80)


if __name__ == "__main__":
    unittest.main()
