"""Shared fixtures: synthetic PE32+ images and fake Polydex install trees.

Everything here is small (KBs, not the real 27 MB exe) - the patch logic
only needs valid PE headers and the right bytes at the right offsets.
"""

import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import PolydexProSetup as pps  # noqa: E402

PE_OFFSET = 0x80
OPTSZ = 0xF0          # PE32+ optional header with 16 data directories


def build_pe(img_base, rva=0x1000, raw=0x400, vsize=0x10000, rsize=0x10000,
             content=None, total=None):
    """Minimal single-section PE32+ image; `content` maps file offset ->
    bytes to place."""
    size = total if total is not None else raw + rsize
    buf = bytearray(b"\xCC" * size)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, PE_OFFSET)
    buf[PE_OFFSET:PE_OFFSET + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, PE_OFFSET + 4, 0x8664)      # machine x64
    struct.pack_into("<H", buf, PE_OFFSET + 6, 1)          # sections
    struct.pack_into("<H", buf, PE_OFFSET + 20, OPTSZ)
    struct.pack_into("<H", buf, PE_OFFSET + 24, 0x20B)      # PE32+ magic
    struct.pack_into("<Q", buf, PE_OFFSET + 24 + 24, img_base)
    sec = PE_OFFSET + 24 + OPTSZ
    buf[sec:sec + 8] = b".text\x00\x00\x00"
    struct.pack_into("<IIII", buf, sec + 8, vsize, rva, rsize, raw)
    for off, data in (content or {}).items():
        buf[off:off + len(data)] = data
    return bytes(buf)


# verify() is VA 0x180003B80 -> file offset 0x2f80 (.text VA 0x1000 @ 0x400)
def stock_dll(extra=None):
    content = {0x2f80: pps.DLL_STOCK}
    content.update(extra or {})
    return build_pe(pps.DLL_IMG_BASE, rva=0x1000, raw=0x400,
                    vsize=0x53b7, rsize=0x5400, content=content,
                    total=0x14000)


def stock_exe(extra=None):
    # getters at file offsets 0x141b80 / 0x141f40 (VAs 0x140142780/0x140142B40)
    content = {0x141b80: pps.EXE_GETTERS[0]["stock"],
               0x141f40: pps.EXE_GETTERS[1]["stock"]}
    content.update(extra or {})
    return build_pe(pps.EXE_IMG_BASE, rva=0x1000, raw=0x400,
                    vsize=0x143000, rsize=0x143000, content=content,
                    total=0x143400)


SEM_LF = '"""Semantic search policy."""\nimport polydex\n\nVALUE = 1\n'
SEM_CRLF = SEM_LF.replace("\n", "\r\n")
SEM_INDENTED = (
    '"""Only an indented import here."""\n'
    'def f():\n'
    '    import polydex\n'      # column 4 - must NOT count as the anchor
    '\n'
    'VALUE = 1\n'
)


def make_install(root, dll=None, exe=None, sem=None):
    """Fake Polydex install tree; returns the install directory."""
    d = os.path.join(root, "Polydex")
    sem_dir = os.path.join(d, "server", "src", "semantic")
    os.makedirs(sem_dir, exist_ok=True)
    with open(os.path.join(d, "entitlement.dll"), "wb") as f:
        f.write(dll if dll is not None else stock_dll())
    with open(os.path.join(d, "Polydex.exe"), "wb") as f:
        f.write(exe if exe is not None else stock_exe())
    with open(os.path.join(d, pps.SEM_REL), "w", encoding="utf-8",
              newline="") as f:
        f.write(sem if sem is not None else SEM_LF)
    return d


def make_log(root):
    return pps.Log(os.path.join(root, "test.log"))


def tempdir():
    return tempfile.TemporaryDirectory()


def read(path):
    with open(path, "rb") as f:
        return f.read()
