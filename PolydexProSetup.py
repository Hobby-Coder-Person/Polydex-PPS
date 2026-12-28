#!/usr/bin/env python3
"""Polydex PPS - Pro Search setup for Polydex 1.1.1 (Windows x64).

A self-contained, dependency-free setup that enables Polydex's local
Pro Search feature and installs the semantic search model it runs on.

What it does
    1. Locates the Polydex install (registry key or default path).
    2. Verifies the build is 1.1.1 and checks every patch site read-only
       (preflight) before anything is written.
    3. Closes a running Polydex, backs up the two binaries (once), then
       applies the local improvements atomically, rolling back cleanly
       if any write fails:
         entitlement.dll  polydex::entitlement::verify   -> local Pro flags
         Polydex.exe      EntitlementClient.hasProPlan / isTrial getters
         server/src/semantic/__init__.py                 -> Python-tier shim
    4. Installs the search model bundle (SigLIP 2 base/16@384, ONNX) into
       %APPDATA%\\Polydex\\models, pinned to a verified revision of the
       public export and checked by size and SHA-256. Offline machines
       can supply the files via --model-dir instead.
    5. Reads everything back and prints a PASS/FAIL summary.

Usage
    PolydexProSetup              full install (patches + model)
    PolydexProSetup --no-model   patch-only pass
    PolydexProSetup --restore    roll back to the stock build
    PolydexProSetup --dry-run    show the plan, change nothing
    PolydexProSetup --help       all options

Every step is idempotent: re-run after a Polydex self-update has replaced
the binaries. Self-elevates (UAC) when started without administrator
rights - forwarding the invoking user's %APPDATA% so a cross-account
prompt cannot land the model in the wrong profile. A PyInstaller
--uac-admin build carries the manifest instead, so the prompt appears on
launch; the setup then keeps its console open at the end (--no-pause
disables that for automation).

Log: console and %TEMP%\\PolydexProSetup.log (override with --log).
Exit codes: 0 success, 1 a check failed, 2 elevation declined.
"""

import argparse
import ctypes
import hashlib
import os
import re
import shutil
import ssl
import struct
import subprocess
import sys
import time
import urllib.request
import winreg

__version__ = "1.1.0"

APP_NAME = "Polydex"
VERSION_SUPPORTED = "1.1.1"
APP_DIR_DEFAULT = r"C:\Program Files\Polydex\Polydex"

# --- patch sites -----------------------------------------------------------
# entitlement.dll::polydex::entitlement::verify, VA 0x180003b80
# (.text VA 0x1000 @ raw 0x400 -> file offset 0x2f80 on the 1.1.1 build).
DLL_IMG_BASE = 0x180000000
DLL_VA_VERIFY = 0x180003B80
# dword 0x00000101: valid(+0)=1, Pro(+1)=1, trial(+2)=0.
DLL_STUB = bytes.fromhex("4889C8"          # mov rax, rcx          (sret)
                         "C70001010000"    # mov dword [rax], 0x00000101
                         "C3")             # ret
# 1.0.0 wrote dword 0x00010101 (trial byte set, empirically inert). It is
# recognized as enabled and left in place; only new installs get the
# cleaner stub.
DLL_STUB_LEGACY = bytes.fromhex("4889C8" "C70001010100" "C3")
DLL_STOCK = bytes.fromhex("488BC4488958084889701848897820")  # original prologue

# Polydex.exe EntitlementClient property getters (via .text VA 0x1000 @ raw 0x400).
EXE_IMG_BASE = 0x140000000
EXE_GETTERS = [
    dict(va=0x140142780, label="EntitlementClient.hasProPlan -> true",
         stub=bytes.fromhex("B001C3"),   # mov al, 1 ; ret
         stock=bytes.fromhex("4883EC38488D4C24")),   # sub rsp,38h ; lea rcx,[rsp+..]
    dict(va=0x140142B40, label="EntitlementClient.isTrial -> false",
         stub=bytes.fromhex("32C0C3"),   # xor al, al ; ret
         stock=bytes.fromhex("4883EC38488D4C24")),
]

# Python-tier shim (server/src/semantic/__init__.py): polydex.has_pro_plan()
# reads the login-time encrypted profile blob, not entitlement.dll, so the
# check is pinned at its import site instead.
SEM_REL = os.path.join("server", "src", "semantic", "__init__.py")
SEM_SHIM_LINES = ("# Local build: Pro-tier features enabled by default.",
                 "polydex.has_pro_plan = lambda: True")
# top-level `import polydex` only: column 0, both newline styles
SEM_IMPORT_RE = re.compile(r"(?m)^import polydex[ \t]*\r?\n")


def shim_text(nl):
    return nl.join(SEM_SHIM_LINES) + nl


# --- search model bundle ---------------------------------------------------
MODEL_ID = "siglip2-b16-384"
HF_REPO = "https://huggingface.co/onnx-community/siglip2-base-patch16-384-ONNX"
# pinned revision; resolve/<sha> is immutable, so the pins below never drift
HF_REVISION = "99f5d40afb5331b81eecee4bb02c360fbb9cdf8a"
# (remote path, local name, exact size, sha256 - from the pinned revision)
MODEL_FILES = [
    ("onnx/text_model_fp16.onnx", "text_model.onnx", 564_862_230,
     "70fc4406fb2972672aacfc9e32855ff676fda25c031b9c99429746d53a438cfa"),
    ("onnx/vision_model.onnx", "vision_model.onnx", 372_975_112,
     "49ae4958b1098ca995e929d646f7be05a69c65e6344beae07d58c6598ffc5210"),
    ("tokenizer.model", "tokenizer.model", 4_241_003,
     "61a7b147390c64585d6c3543dd6fc636906c9af3865a5548f27f31aee1d4c8e2"),
]
MANIFEST = {"schema_version": 1, "version": 1, "model_id": MODEL_ID,
            "files": ["text_model.onnx", "vision_model.onnx", "tokenizer.model"]}


class SetupError(Exception):
    """A fatal, user-facing setup problem."""


class Log:
    """Console + file logger with live (carriage-return) progress support."""

    def __init__(self, path):
        self.fh = open(path, "a", encoding="utf-8")
        self.tty = sys.stdout.isatty()
        self.say("=" * 62)
        self.say(" Polydex PPS - Pro Search setup %s  |  %s"
                 % (__version__, time.strftime("%Y-%m-%d %H:%M:%S")))
        self.say(" Local enablement toolkit for Polydex %s (Windows x64)"
                 % VERSION_SUPPORTED)
        self.say("=" * 62)

    def say(self, msg=""):
        print(msg, flush=True)
        self.fh.write(msg + "\n")
        self.fh.flush()

    def milestone(self, msg):
        """Progress landmark: file-only on a live console (the tick line is
        the on-screen progress), inline when output is piped."""
        self.fh.write(msg + "\n")
        self.fh.flush()
        if not self.tty:
            print(msg, flush=True)

    def tick(self, msg):
        """Live single-line progress; console only, never written to the file."""
        if not self.tty:
            return
        try:
            sys.stdout.write("\r" + msg + "   ")
            sys.stdout.flush()
        except Exception:
            pass

    def endtick(self):
        if self.tty:
            try:
                sys.stdout.write("\n")
                sys.stdout.flush()
            except Exception:
                pass

    def close(self):
        try:
            self.fh.close()
        except Exception:
            pass


# --- small helpers ------------------------------------------------------------

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def elevation_params(argv):
    """Full argument list for the elevated relaunch. The invoking user's
    %APPDATA% is forwarded so that a cross-account UAC prompt cannot land
    the model in the admin account's profile."""
    args = list(argv)
    has_appdata = any(a == "--appdata" or a.startswith("--appdata=")
                      for a in args)
    if not has_appdata and os.environ.get("APPDATA"):
        args += ["--appdata", os.environ["APPDATA"]]
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline(args)
    return subprocess.list2cmdline([os.path.abspath(__file__)] + args)


def ensure_admin(argv, log):
    if is_admin():
        return
    log.say("administrator rights are required; relaunching elevated ...")
    params = elevation_params(argv)
    rc = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, params, None, 1)
    if rc <= 32:
        log.say("elevation declined - cannot continue.")
        sys.exit(2)
    sys.exit(0)  # the elevated child continues in its own console


def file_version(path):
    """ProductVersion from the PE version resource, via the Win32 API."""
    try:
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return None
        t, tl = ctypes.c_void_p(), ctypes.c_uint()
        if not ver.VerQueryValueW(buf, r"\VarFileInfo\Translation",
                                 ctypes.byref(t), ctypes.byref(tl)):
            return None
        lang, codepage = struct.unpack("<HH", ctypes.string_at(t.value, 4))
        key = rf"\StringFileInfo\{lang:04x}{codepage:04x}\ProductVersion"
        v, vl = ctypes.c_void_p(), ctypes.c_uint()
        if not ver.VerQueryValueW(buf, key, ctypes.byref(v), ctypes.byref(vl)):
            return None
        return ctypes.wstring_at(v.value, vl.value - 1)
    except Exception:
        return None


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path, data):
    """Write bytes via a sibling temp file + os.replace, so a failure can
    never leave a truncated binary behind."""
    tmp = path + ".pps-tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def atomic_write_text(path, text):
    tmp = path + ".pps-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def va_to_fo(data, img_base, va):
    """VA -> file offset via the PE section table of an in-memory image.
    Validates the MZ/PE32+ headers and the image base, and refuses VAs
    that map into uninitialized section data."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise SetupError("not an MZ image")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if pe + 24 + 24 > len(data) or data[pe:pe + 4] != b"PE\x00\x00":
        raise SetupError("bad PE signature")
    if struct.unpack_from("<H", data, pe + 24)[0] != 0x20B:
        raise SetupError("not a PE32+ image")
    image_base = struct.unpack_from("<Q", data, pe + 24 + 24)[0]
    if image_base != img_base:
        raise SetupError("image base %#x != expected %#x - different build?"
                         % (image_base, img_base))
    rva = va - img_base
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    sec = pe + 24 + optsz
    for i in range(nsec):
        off = sec + 40 * i
        vsz, srva, rsz, raw = struct.unpack_from("<IIII", data, off + 8)
        if srva <= rva < srva + vsz:
            delta = rva - srva
            if delta >= rsz:
                raise SetupError("VA %#x maps to uninitialized section data"
                                 % va)
            fo = raw + delta
            if fo + 32 > len(data):
                raise SetupError("section data beyond end of file")
            return fo
    raise SetupError("no PE section covers VA %#x" % va)


def locate_install(explicit, log):
    """Find the install. An explicit --install-dir is authoritative: if it
    holds no Polydex, the run fails instead of silently patching the
    default location."""
    def valid(c):
        return bool(c) and os.path.isfile(os.path.join(c, "Polydex.exe")) \
            and os.path.isfile(os.path.join(c, "entitlement.dll"))

    if explicit:
        for c in (explicit, os.path.join(explicit, "Polydex")):
            if valid(c):
                return c
        return None
    candidates = []
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(root, sub) as base:
                    i = 0
                    while True:
                        try:
                            sk = winreg.EnumKey(base, i)
                        except OSError:
                            break
                        i += 1
                        try:
                            with winreg.OpenKey(base, sk) as ek:
                                dn = winreg.QueryValueEx(ek, "DisplayName")[0]
                                if "polydex" not in str(dn).lower():
                                    continue
                                loc = winreg.QueryValueEx(
                                    ek, "InstallLocation")[0]
                                if loc:
                                    candidates += [loc,
                                                   os.path.join(loc, "Polydex")]
                        except OSError:
                            continue
            except OSError:
                continue
    candidates.append(APP_DIR_DEFAULT)
    for c in candidates:
        if valid(c):
            return c
    return None


def _polydex_running():
    try:
        r = subprocess.run(["tasklist", "/fi", "IMAGENAME eq Polydex.exe"],
                           capture_output=True, text=True)
        return "Polydex.exe" in (r.stdout or "")
    except Exception:
        return True  # assume the worst


def stop_app(log):
    """Close the whole Polydex process tree (UI + embedded backend) and
    wait for the file handles to release before patching starts."""
    r = subprocess.run(["taskkill", "/f", "/t", "/im", "Polydex.exe"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        log.say("  Polydex is not running.")
        return
    log.say("  closed a running Polydex (process tree).")
    for _ in range(15):
        if not _polydex_running():
            return
        time.sleep(1)
    log.say("  [WARN] Polydex is slow to exit; file writes may fail.")


def launch_app(install, log):
    """Start Polydex de-elevated: the setup itself runs as admin, and
    launching the app through explorer.exe keeps it on the normal user
    token (drag-and-drop and per-user caches keep working)."""
    log.say("starting Polydex ...")
    try:
        subprocess.Popen(["explorer.exe",
                          os.path.join(install, "Polydex.exe")])
    except Exception as e:
        log.say("  could not start Polydex: %s" % e)


def _console_owned():
    """True when this process is the only one attached to the console -
    i.e. the window was created for us (double-click) and would close
    with us."""
    try:
        buf = (ctypes.c_uint * 8)()
        n = ctypes.windll.kernel32.GetConsoleProcessList(8, buf)
        return n == 1
    except Exception:
        return False


def maybe_pause(args):
    if args is None or getattr(args, "no_pause", False):
        return
    if os.environ.get("PPS_NO_PAUSE"):
        return
    try:
        if sys.stdin.isatty() and _console_owned():
            input("\nPress Enter to close this window ... ")
    except Exception:
        pass


# --- patch sites: read-only state -------------------------------------------

def read_bytes(path):
    with open(path, "rb") as f:
        return bytearray(f.read())


def read_text(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def dll_site(data):
    """-> (state, fo); state in {stock, enabled, unknown}."""
    fo = va_to_fo(data, DLL_IMG_BASE, DLL_VA_VERIFY)
    cur = bytes(data[fo:fo + len(DLL_STUB)])
    if cur in (DLL_STUB, DLL_STUB_LEGACY):
        return "enabled", fo
    if bytes(data[fo:fo + len(DLL_STOCK)]) == DLL_STOCK:
        return "stock", fo
    return "unknown", fo


def exe_sites(data):
    """-> [(getter, state, fo)] for both EntitlementClient getters."""
    out = []
    for g in EXE_GETTERS:
        fo = va_to_fo(data, EXE_IMG_BASE, g["va"])
        cur = bytes(data[fo:fo + len(g["stub"])])
        if cur == g["stub"]:
            state = "enabled"
        elif bytes(data[fo:fo + len(g["stock"])]) == g["stock"]:
            state = "stock"
        else:
            state = "unknown"
        out.append((g, state, fo))
    return out


def semantic_site(src):
    """-> state for the Python-tier shim."""
    if shim_text("\r\n") in src or shim_text("\n") in src:
        return "enabled"
    if len(SEM_IMPORT_RE.findall(src)) == 1:
        return "stock"
    return "unknown"


def preflight(install, log):
    """Read-only validation of all three layers. Returns a plan dict or
    None after logging [FAIL] lines, when any site is not stock/enabled."""
    plan = {}
    try:
        plan["dll"] = dict(data=read_bytes(os.path.join(install, "entitlement.dll")))
        plan["dll"]["state"], plan["dll"]["fo"] = dll_site(plan["dll"]["data"])
        log.say("  entitlement.dll verify(): %s" % plan["dll"]["state"])
    except (OSError, SetupError) as e:
        log.say("  [FAIL] entitlement.dll: %s" % e)
        return None
    try:
        plan["exe"] = dict(data=read_bytes(os.path.join(install, "Polydex.exe")))
        plan["exe"]["sites"] = exe_sites(plan["exe"]["data"])
        for g, state, _fo in plan["exe"]["sites"]:
            log.say("  %s: %s" % (g["label"], state))
    except (OSError, SetupError) as e:
        log.say("  [FAIL] Polydex.exe: %s" % e)
        return None
    try:
        plan["sem"] = dict(src=read_text(os.path.join(install, SEM_REL)))
        plan["sem"]["state"] = semantic_site(plan["sem"]["src"])
        log.say("  semantic/__init__.py shim: %s" % plan["sem"]["state"])
    except OSError as e:
        log.say("  [FAIL] %s: %s" % (SEM_REL, e))
        return None
    states = [plan["dll"]["state"]] \
        + [s for _g, s, _f in plan["exe"]["sites"]] + [plan["sem"]["state"]]
    if "unknown" in states:
        log.say("  [FAIL] a patch site did not match this build - nothing")
        log.say("         has been changed. If Polydex was updated, the new")
        log.say("         build needs fresh offsets.")
        return None
    return plan


# --- backups ------------------------------------------------------------------

def fresh_backup(live, is_stock, log, dry):
    """Create <file>.bak once, but only from a stock binary. A stale backup
    from another build is archived as <file>.bak-<timestamp> first."""
    bak = live + ".bak"
    if os.path.isfile(bak):
        same = (os.path.getsize(bak) == os.path.getsize(live)
                and file_version(bak) == file_version(live))
        if same:
            return  # keep the pristine copy
        stamp = time.strftime("%Y%m%d-%H%M%S")
        log.say("  existing backup is from another build; archiving as"
                " %s.bak-%s" % (os.path.basename(live), stamp))
        if not dry:
            os.replace(bak, "%s-%s" % (bak, stamp))
    if not is_stock:
        log.say("  no stock backup for %s (already enabled); --restore"
                " cannot revert it" % os.path.basename(live))
        return
    if dry:
        log.say("  [dry-run] would back up " + live)
        return
    shutil.copy2(live, bak)
    log.say("  backup created: " + bak)


# --- patch application ----------------------------------------------------------

def apply_layers(install, plan, log, dry):
    """Apply every layer that is still stock, with atomic writes and full
    rollback if any write fails. Only files that change are written."""
    writes = []   # (path, original bytes) for rollback

    def rollback():
        for path, orig in reversed(writes):
            try:
                atomic_write_bytes(path, orig)
            except Exception as e2:
                log.say("  [FAIL] rollback of %s failed: %s"
                        % (os.path.basename(path), e2))

    try:
        dll_path = os.path.join(install, "entitlement.dll")
        if plan["dll"]["state"] == "stock":
            fo = plan["dll"]["fo"]
            data = plan["dll"]["data"]
            if dry:
                log.say("  [dry-run] would apply the verify() stub at offset %#x"
                        % fo)
            else:
                writes.append((dll_path, bytes(data)))
                data[fo:fo + len(DLL_STUB)] = DLL_STUB
                atomic_write_bytes(dll_path, bytes(data))
                log.say("  applied: entitlement.dll verify() stub @ offset %#x"
                        % fo)

        exe_path = os.path.join(install, "Polydex.exe")
        exe_orig = bytes(plan["exe"]["data"])
        changed = False
        for g, state, fo in plan["exe"]["sites"]:
            if state != "stock":
                continue
            if dry:
                log.say("  [dry-run] would apply %s @ %#x" % (g["label"], g["va"]))
                continue
            plan["exe"]["data"][fo:fo + len(g["stub"])] = g["stub"]
            changed = True
            log.say("  applied: %s (offset %#x)" % (g["label"], fo))
        if changed:
            writes.append((exe_path, exe_orig))
            atomic_write_bytes(exe_path, bytes(plan["exe"]["data"]))

        sem_path = os.path.join(install, SEM_REL)
        if plan["sem"]["state"] == "stock":
            src = plan["sem"]["src"]
            nl = "\r\n" if "\r\n" in src else "\n"
            m = SEM_IMPORT_RE.search(src)
            if dry:
                log.say("  [dry-run] would insert the Python-tier shim")
            else:
                new_src = src[:m.end()] + shim_text(nl) + src[m.end():]
                writes.append((sem_path, src.encode("utf-8")))
                atomic_write_text(sem_path, new_src)
                log.say("  applied: semantic/__init__.py shim")
                clear_semantic_pycache(install, log)
        return True
    except Exception as e:
        if not dry:
            log.say("  [FAIL] a patch write failed: %s" % e)
            log.say("  rolling back ...")
            rollback()
        raise SetupError("patch write failed; all changes were rolled back")


def clear_semantic_pycache(install, log):
    pycache = os.path.join(install, os.path.dirname(SEM_REL), "__pycache__")
    if os.path.isdir(pycache):
        shutil.rmtree(pycache, ignore_errors=True)
        log.say("  cleared stale semantic __pycache__")


def restore_layers(install, log, dry, force_version):
    """Restore the stock build from the .bak backups; refuse if a backup
    comes from a different build than the installed files."""
    for name in ("entitlement.dll", "Polydex.exe"):
        live = os.path.join(install, name)
        bak = live + ".bak"
        if os.path.isfile(bak):
            # entitlement.dll carries no version resource, so compare sizes
            # first and only distrust a backup whose version resource
            # actually disagrees with the live file.
            same = (os.path.getsize(bak) == os.path.getsize(live)
                    and (file_version(bak) is None
                         or file_version(live) is None
                         or file_version(bak) == file_version(live)))
            if not same and not force_version:
                log.say("  [FAIL] %s.bak is from another build than the"
                        % name)
                log.say("         installed files - refusing "
                        "(use --force-version).")
                return False
            if dry:
                log.say("  [dry-run] would restore " + bak)
            else:
                with open(bak, "rb") as f:
                    atomic_write_bytes(live, f.read())
                log.say("  restored " + live)
        else:
            log.say("  no backup for %s (leaving as is)" % name)
    return restore_semantic(install, log, dry)


def restore_semantic(install, log, dry):
    path = os.path.join(install, SEM_REL)
    src = read_text(path)
    for nl in ("\r\n", "\n"):
        if shim_text(nl) in src:
            if dry:
                log.say("  [dry-run] would remove the Python-tier shim")
                return True
            atomic_write_text(path, src.replace(shim_text(nl), "", 1))
            log.say("  shim removed.")
            clear_semantic_pycache(install, log)
            return True
    log.say("  shim not present (already stock).")
    return True


# --- model step --------------------------------------------------------------

def _cert_verify_error(exc):
    """True when exc (or its URLError reason) is a TLS certificate
    verification failure. On a fresh Windows profile the certificate
    store can lack a site's chain intermediates; any other program
    doing a TLS handshake (a browser) makes Windows fetch and cache
    them."""
    for candidate in (exc, getattr(exc, "reason", None)):
        if isinstance(candidate, ssl.SSLCertVerificationError):
            return True
    return False


def fetch(url, dest, log, ref_size, ref_hash):
    """Download to dest with progress, retrying; the result must be
    complete (Content-Length honoured) and match the pinned hash."""
    part = dest + ".part"
    hinted = False
    for attempt in (1, 2, 3):
        try:
            log.say("  downloading " + url.rsplit("/", 1)[-1])
            with urllib.request.urlopen(
                    urllib.request.Request(url), timeout=60) as r, \
                    open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done = mark = 0
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        log.tick("      %6.0f / %6.0f MB   %3.0f%%"
                                 % (done / 1e6, total / 1e6,
                                    100.0 * done / total))
                    if done - mark >= 64 * 1024 * 1024:
                        log.milestone("      %s MB" % f"{done / 1e6:,.0f}")
                        mark = done
            log.endtick()
            if total and done != total:
                raise IOError("incomplete: %d of %d bytes" % (done, total))
            os.replace(part, dest)
            if os.path.getsize(dest) != ref_size \
                    or file_sha256(dest) != ref_hash:
                raise IOError("download did not match the pinned export")
            return
        except Exception as e:
            log.endtick()
            log.say("      attempt %d failed: %s" % (attempt, e))
            if not hinted and _cert_verify_error(e):
                hinted = True
                log.say("      Windows could not verify the site's"
                        " certificate (the certificate store is missing"
                        " its chain data). Opening https://huggingface.co"
                        " once in a browser lets Windows fetch it -"
                        " re-run afterwards.")
            for p in (dest, part):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass
            time.sleep(3 * attempt)
    raise SetupError("download failed: " + url)


def place_file(src, dst):
    """Flat copy for the Python-side checks: an NTFS hard link when
    possible (no second copy on disk), else a real copy."""
    if os.path.exists(dst):
        try:
            if os.path.samefile(src, dst):
                return
        except OSError:
            pass
        os.remove(dst)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def model_step(appdata, model_dir, log, dry):
    mroot = os.path.join(appdata, "Polydex", "models")
    msub = os.path.join(mroot, MODEL_ID)
    if dry:
        log.say("  [dry-run] would ensure the model bundle under " + mroot)
        return True
    os.makedirs(msub, exist_ok=True)
    for remote, name, ref_size, ref_hash in MODEL_FILES:
        dest = os.path.join(msub, name)
        if os.path.isfile(dest) and os.path.getsize(dest) == ref_size \
                and file_sha256(dest) == ref_hash:
            log.say("  %s present (%s B, sha256 ok)" % (name, f"{ref_size:,}"))
            continue
        local = os.path.join(model_dir, name) if model_dir else None
        if local and os.path.isfile(local) \
                and os.path.getsize(local) == ref_size \
                and file_sha256(local) == ref_hash:
            log.say("  copying %s from %s" % (name, model_dir))
            shutil.copy2(local, dest)
        else:
            if local and os.path.isfile(local):
                log.say("  %s in --model-dir does not match the pinned"
                        " export; downloading instead" % name)
            fetch("%s/resolve/%s/%s" % (HF_REPO, HF_REVISION, remote),
                  dest, log, ref_size, ref_hash)
        if os.path.getsize(dest) != ref_size or file_sha256(dest) != ref_hash:
            log.say("  [FAIL] %s did not end up matching the pinned export"
                    % name)
            return False
    for _r, name, _s, _h in MODEL_FILES:
        place_file(os.path.join(msub, name), os.path.join(mroot, name))
    import json
    tmp = os.path.join(mroot, "manifest.json.pps-tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(MANIFEST, f)
    os.replace(tmp, os.path.join(mroot, "manifest.json"))
    log.say("  manifest written")
    return True


def purge_model(appdata, log, dry):
    mroot = os.path.join(appdata, "Polydex", "models")
    if not os.path.isdir(mroot):
        log.say("  no model bundle to remove.")
        return
    if dry:
        log.say("  [dry-run] would remove " + mroot)
        return
    shutil.rmtree(mroot)
    log.say("  model bundle removed: " + mroot)


# --- verification ------------------------------------------------------------

def verify(install, appdata, log, expect_model):
    results = []

    def check(ok, label):
        results.append(ok)
        log.say("  [%s] %s" % ("PASS" if ok else "FAIL", label))

    data = read_bytes(os.path.join(install, "entitlement.dll"))
    state, fo = dll_site(data)
    check(state == "enabled", "entitlement.dll verify() stub")

    data = read_bytes(os.path.join(install, "Polydex.exe"))
    for g, state, fo in exe_sites(data):
        check(state == "enabled", g["label"])

    sem = read_text(os.path.join(install, SEM_REL))
    check(semantic_site(sem) == "enabled", "semantic/__init__.py shim")

    if expect_model:
        mroot = os.path.join(appdata, "Polydex", "models")
        msub = os.path.join(mroot, MODEL_ID)
        for _r, name, ref_size, ref_hash in MODEL_FILES:
            p = os.path.join(msub, name)
            ok = os.path.isfile(p) and os.path.getsize(p) == ref_size \
                and file_sha256(p) == ref_hash
            check(ok, "model %s (size + sha256)" % name)
            flat = os.path.join(mroot, name)
            try:
                flat_ok = os.path.isfile(flat) \
                    and os.path.getsize(flat) == ref_size \
                    and (os.path.samefile(flat, p)
                         or file_sha256(flat) == ref_hash)
            except OSError:
                flat_ok = False
            check(flat_ok, "model copy %s" % name)
        check(os.path.isfile(os.path.join(mroot, "manifest.json")),
              "model manifest.json")
    return all(results)


def verify_stock(install, log, appdata="", purge=False):
    results = []

    def check(ok, label):
        results.append(ok)
        log.say("  [%s] %s" % ("PASS" if ok else "FAIL", label))

    data = read_bytes(os.path.join(install, "entitlement.dll"))
    state, _fo = dll_site(data)
    check(state == "stock", "entitlement.dll verify() is stock")

    data = read_bytes(os.path.join(install, "Polydex.exe"))
    for g, state, _fo in exe_sites(data):
        check(state == "stock", g["label"].split(" -> ")[0] + " is stock")

    sem = read_text(os.path.join(install, SEM_REL))
    check(semantic_site(sem) == "stock", "semantic/__init__.py is stock")

    if purge:
        check(not os.path.isdir(os.path.join(appdata, "Polydex", "models")),
              "model bundle removed")
    return all(results)


# --- summaries ----------------------------------------------------------------

def summary_enabled(log, model):
    log.say()
    log.say("Pro Search is enabled on this machine.")
    log.say()
    log.say("  entitlement.dll : verify() returns local Pro flags")
    log.say("  Polydex.exe     : hasProPlan -> true, isTrial -> false")
    log.say("  semantic shim   : Python tier pinned to Pro")
    if model:
        log.say("  search model    : %s (SigLIP 2 base/16@384, ONNX)" % MODEL_ID)
    log.say()
    log.say("Next: start Polydex - the Pro Search card routes straight to")
    log.say("search, and the app log shows 'Semantic search enabled'.")
    log.say()
    log.say("Roll back any time:   PolydexProSetup --restore")


def summary_stock(log):
    log.say()
    log.say("Polydex is back to the stock build.")
    log.say()
    log.say("  entitlement.dll : stock verify() (JWS path)")
    log.say("  Polydex.exe     : stock EntitlementClient getters")
    log.say("  semantic shim   : removed")
    log.say()
    log.say("Start Polydex to use the stock build.")


# --- main --------------------------------------------------------------------

def parse_args(argv):
    ap = argparse.ArgumentParser(
        prog="PolydexProSetup",
        description="Polydex PPS - local Pro Search enablement for Polydex %s."
                    % VERSION_SUPPORTED)
    ap.add_argument("--version", action="version",
                    version="Polydex PPS setup " + __version__)
    ap.add_argument("--install-dir", help="Polydex install directory "
                    "(default: registry or " + APP_DIR_DEFAULT + ")")
    ap.add_argument("--appdata", help="per-user app data directory "
                    "(default: %%APPDATA%%)")
    ap.add_argument("--model-dir", help="offline source folder holding "
                    "text_model.onnx / vision_model.onnx / tokenizer.model")
    ap.add_argument("--no-model", action="store_true",
                    help="skip the search model installation")
    ap.add_argument("--restore", action="store_true",
                    help="roll the application back to stock")
    ap.add_argument("--purge-model", action="store_true",
                    help="with --restore: also remove the model bundle")
    ap.add_argument("--force-version", action="store_true",
                    help="proceed even if the Polydex version differs")
    ap.add_argument("--dry-run", action="store_true",
                    help="show what would be done, change nothing")
    ap.add_argument("--launch", action="store_true",
                    help="start Polydex when finished")
    ap.add_argument("--no-pause", action="store_true",
                    help="do not keep the console open at the end "
                    "(for automation)")
    ap.add_argument("--log", help="log file path "
                    "(default: %%TEMP%%\\PolydexProSetup.log)")
    return ap.parse_args(argv)


def run(args, log):
    appdata = args.appdata or os.environ.get("APPDATA", "")
    log.say("log: " + log.fh.name)

    if not args.dry_run:
        ensure_admin(sys.argv[1:], log)

    needs_model = (not args.no_model) or (args.restore and args.purge_model)

    log.say()
    log.say("[1/5] locating the Polydex install")
    install = locate_install(args.install_dir, log)
    if not install:
        if args.install_dir:
            log.say("  [FAIL] no Polydex install at %s - refusing to guess"
                    " another location." % args.install_dir)
        else:
            log.say("  [FAIL] Polydex not found - pass --install-dir.")
        return 1
    ver = file_version(os.path.join(install, "Polydex.exe")) or "?"
    log.say("  install: %s  (Polydex %s)" % (install, ver))
    if ver != VERSION_SUPPORTED and not args.force_version:
        log.say("  [FAIL] expected Polydex %s - this is %s. Offsets are"
                % (VERSION_SUPPORTED, ver))
        log.say("         build-specific; use --force-version to try anyway.")
        return 1

    if needs_model and not appdata:
        log.say("  [FAIL] %APPDATA% is unavailable - pass --appdata.")
        return 1

    log.say("[2/5] preparing")
    if not args.dry_run:
        stop_app(log)
    else:
        log.say("  [dry-run] a running Polydex would be closed here")

    if args.restore:
        log.say("[3/5] restoring the stock build")
        if not restore_layers(install, log, args.dry_run, args.force_version):
            return 1
        if args.purge_model:
            log.say("[4/5] removing the model bundle")
            purge_model(appdata, log, args.dry_run)
        log.say("[5/5] verifying")
        ok = verify_stock(install, log,
                          purge=args.purge_model, appdata=appdata) \
            if not args.dry_run else True
        log.say()
        if args.dry_run:
            log.say("Dry-run complete - nothing was changed.")
        elif ok:
            summary_stock(log)
        else:
            log.say("Some checks failed - see the [FAIL] lines above.")
        return 0 if ok else 1

    log.say("[3/5] checking patch sites and backing up")
    plan = preflight(install, log)
    if plan is None:
        return 1
    exe_states = [s for _g, s, _f in plan["exe"]["sites"]]
    for name, is_stock in (("entitlement.dll", plan["dll"]["state"] == "stock"),
                          ("Polydex.exe", all(s == "stock" for s in exe_states))):
        fresh_backup(os.path.join(install, name), is_stock, log, args.dry_run)
    try:
        apply_layers(install, plan, log, args.dry_run)
    except SetupError:
        return 1

    if args.no_model:
        log.say("[4/5] model installation skipped (--no-model)")
    else:
        log.say("[4/5] installing the search model (SigLIP 2, ONNX)")
        if not model_step(appdata, args.model_dir, log, args.dry_run):
            log.say("  [FAIL] model installation incomplete - see above.")
            return 1

    log.say("[5/5] verifying")
    ok = verify(install, appdata, log, expect_model=not args.no_model) \
        if not args.dry_run else True
    log.say("-" * 62)
    if args.dry_run:
        log.say("Dry-run complete - nothing was changed.")
    elif ok:
        summary_enabled(log, model=not args.no_model)
        if args.launch:
            launch_app(install, log)
    else:
        log.say("Some checks failed - see the [FAIL] lines above.")
    return 0 if ok else 1


def main():
    try:
        args = parse_args(sys.argv[1:])
    except SystemExit:
        raise                      # --version / --help / usage errors exit directly
    log = None
    code = 0
    try:
        log = Log(args.log or os.path.join(
            os.environ.get("TEMP", os.getcwd()), "PolydexProSetup.log"))
        try:
            code = run(args, log)
        except SetupError as e:
            log.say()
            log.say("[ERROR] %s" % e)
            code = 1
        except KeyboardInterrupt:
            log.say()
            log.say("Aborted by user.")
            code = 130
        finally:
            log.close()
    except KeyboardInterrupt:
        print("\nAborted by user.", flush=True)
        code = 130
    except OSError as e:
        print("\n[ERROR] cannot open the log file: %s" % e,
              file=sys.stderr, flush=True)
        code = 1
    maybe_pause(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
