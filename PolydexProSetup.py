#!/usr/bin/env python3
"""Polydex PPS - Pro Search setup for Polydex 1.1.1 (Windows x64).

A self-contained, dependency-free setup that enables Polydex's local
Pro Search feature and installs the semantic search model it runs on.

What it does
    1. Locates the Polydex install (registry key or default path).
    2. Verifies the build is 1.1.1 and that every patch site is either
       stock or already enabled.
    3. Closes a running Polydex, backs up the two binaries (once), and
       applies the local improvements:
         entitlement.dll  polydex::entitlement::verify   -> local Pro flags
         Polydex.exe      EntitlementClient.hasProPlan / isTrial getters
         server/src/semantic/__init__.py                 -> Python-tier shim
    4. Installs the search model bundle (SigLIP 2 base/16@384, ONNX) into
       %APPDATA%\\Polydex\\models - downloaded from the public export, or
       copied from --model-dir on offline machines.
    5. Reads everything back and prints a PASS/FAIL summary.

Usage
    PolydexProSetup              full install (patches + model)
    PolydexProSetup --no-model   patch-only pass
    PolydexProSetup --restore    roll back to the stock build
    PolydexProSetup --dry-run    show the plan, change nothing
    PolydexProSetup --help       all options

Every step is idempotent: re-run after a Polydex self-update has replaced
the binaries. Self-elevates (UAC) when started without administrator
rights; a PyInstaller --uac-admin build carries the manifest instead, so
the prompt appears on launch.

Log: console and %TEMP%\\PolydexProSetup.log (override with --log).
Exit codes: 0 success, 1 a check failed, 2 elevation declined.
"""

import argparse
import ctypes
import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import winreg

__version__ = "1.0.0"

APP_NAME = "Polydex"
VERSION_SUPPORTED = "1.1.1"
APP_DIR_DEFAULT = r"C:\Program Files\Polydex\Polydex"

# --- patch sites -----------------------------------------------------------
# entitlement.dll::polydex::entitlement::verify, VA 0x180003b80
# (.text VA 0x1000 @ raw 0x400 -> file offset 0x2f80 on the 1.1.1 build).
DLL_IMG_BASE = 0x180000000
DLL_VA_VERIFY = 0x180003B80
DLL_STUB = bytes.fromhex("4889C8"          # mov rax, rcx          (sret)
                         "C70001010100"   # mov dword [rax], 0x00010101
                         "C3")            # ret
DLL_STOCK = bytes.fromhex("488BC4488958084889701848897820")  # original prologue
DLL_WINDOW = 19  # bytes 10..19 refreshed from the backup (no-op on stock)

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
SEM_ANCHOR = "import polydex\n"
SEM_SHIM = ("# Local build: Pro-tier features enabled by default.\n"
            "polydex.has_pro_plan = lambda: True\n")

# --- search model bundle ---------------------------------------------------
MODEL_ID = "siglip2-b16-384"
HF_REPO = "https://huggingface.co/onnx-community/siglip2-base-patch16-384-ONNX/resolve/main"
# (remote path, local name, reference size from the verified install)
MODEL_FILES = [
    ("onnx/text_model_fp16.onnx", "text_model.onnx", 564_862_230),
    ("onnx/vision_model.onnx", "vision_model.onnx", 372_975_112),
    ("tokenizer.model", "tokenizer.model", 4_241_003),
]
# minimum plausible sizes; a file at or above this is accepted as complete
MIN_SANE = {"text_model.onnx": 400_000_000,
            "vision_model.onnx": 300_000_000,
            "tokenizer.model": 1_000_000}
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


# --- helpers ----------------------------------------------------------------

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return True


def ensure_admin(argv, log):
    if is_admin():
        return
    log.say("administrator rights are required; relaunching elevated ...")
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, quote_args(argv)
    else:
        exe = sys.executable
        params = quote_args([os.path.abspath(__file__)] + argv)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    if rc <= 32:
        log.say("elevation declined - cannot continue.")
        sys.exit(2)
    sys.exit(0)  # the elevated child continues in its own console


def quote_args(args):
    return " ".join('"' + a.replace('"', "") + '"' for a in args)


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


def va_to_fo(data, img_base, va):
    """VA -> file offset via the PE section table of an in-memory image."""
    rva = va - img_base
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    sec = pe + 24 + optsz
    for i in range(nsec):
        off = sec + 40 * i
        vsz, srva, _rsz, raw = struct.unpack_from("<IIII", data, off + 8)
        if srva <= rva < srva + vsz:
            return raw + (rva - srva)
    raise SetupError("no PE section covers VA %#x" % va)


def locate_install(explicit, log):
    candidates = []
    if explicit:
        candidates.append(explicit)
    else:
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
                try:
                    base = winreg.OpenKey(root, sub)
                except OSError:
                    continue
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
                            loc = winreg.QueryValueEx(ek, "InstallLocation")[0]
                            if loc:
                                candidates += [loc, os.path.join(loc, "Polydex")]
                    except OSError:
                        continue
    candidates.append(APP_DIR_DEFAULT)
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "Polydex.exe")) \
                and os.path.isfile(os.path.join(c, "entitlement.dll")):
            return c
    return None


def stop_app(log):
    r = subprocess.run(["taskkill", "/f", "/im", "Polydex.exe"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        log.say("  closed a running Polydex.")
    else:
        log.say("  Polydex is not running.")


def fresh_backup(live, log, dry):
    """Create <file>.bak once; archive a stale backup from another build."""
    bak = live + ".bak"
    if os.path.isfile(bak):
        same = (os.path.getsize(bak) == os.path.getsize(live)
                and file_version(bak) == file_version(live))
        if not same:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            log.say("  existing backup is from another build; archiving as %s.bak-%s"
                    % (os.path.basename(live), stamp))
            if not dry:
                os.replace(bak, "%s.bak-%s" % (bak, stamp))
        else:
            return  # keep the pristine copy
    if dry:
        log.say("  [dry-run] would back up " + live)
        return
    shutil.copy2(live, bak)
    log.say("  backup created: " + bak)


# --- patch steps -------------------------------------------------------------

def patch_dll(install, log, dry):
    path = os.path.join(install, "entitlement.dll")
    data = bytearray(open(path, "rb").read())
    fo = va_to_fo(data, DLL_IMG_BASE, DLL_VA_VERIFY)
    cur = bytes(data[fo:fo + len(DLL_STUB)])
    if cur == DLL_STUB:
        log.say("  already enabled: entitlement.dll verify() stub")
        return True
    if bytes(data[fo:fo + len(DLL_STOCK)]) != DLL_STOCK:
        log.say("  [FAIL] unexpected bytes at entitlement.dll verify() "
                "(offset %#x): %s" % (fo, cur.hex()))
        return False
    if dry:
        log.say("  [dry-run] would apply the verify() stub at offset %#x" % fo)
        return True
    bak = open(path + ".bak", "rb").read()
    data[fo:fo + len(DLL_STUB)] = DLL_STUB
    # keep the function tail byte-identical to the pristine build
    data[fo + len(DLL_STUB):fo + DLL_WINDOW] = \
        bak[fo + len(DLL_STUB):fo + DLL_WINDOW]
    open(path, "wb").write(bytes(data))
    log.say("  applied: entitlement.dll verify() stub @ offset %#x" % fo)
    return True


def patch_exe(install, log, dry):
    path = os.path.join(install, "Polydex.exe")
    data = bytearray(open(path, "rb").read())
    ok = True
    for g in EXE_GETTERS:
        fo = va_to_fo(data, EXE_IMG_BASE, g["va"])
        cur = bytes(data[fo:fo + len(g["stub"])])
        if cur == g["stub"]:
            log.say("  already enabled: " + g["label"])
            continue
        if bytes(data[fo:fo + len(g["stock"])]) != g["stock"]:
            log.say("  [FAIL] unexpected bytes at Polydex.exe %#x: %s"
                    % (g["va"], cur.hex()))
            ok = False
            continue
        if dry:
            log.say("  [dry-run] would apply %s @ %#x" % (g["label"], g["va"]))
            continue
        data[fo:fo + len(g["stub"])] = g["stub"]
        log.say("  applied: %s (offset %#x)" % (g["label"], fo))
    if ok and not dry:
        open(path, "wb").write(bytes(data))
    return ok


def patch_semantic(install, log, dry):
    path = os.path.join(install, SEM_REL)
    src = open(path, encoding="utf-8").read()
    if SEM_SHIM in src:
        log.say("  already enabled: semantic/__init__.py shim")
        return True
    if src.count(SEM_ANCHOR) != 1:
        log.say("  [FAIL] import anchor not found exactly once in " + SEM_REL)
        return False
    if dry:
        log.say("  [dry-run] would insert the Python-tier shim")
        return True
    open(path, "w", encoding="utf-8", newline="").write(
        src.replace(SEM_ANCHOR, SEM_ANCHOR + SEM_SHIM, 1))
    log.say("  applied: semantic/__init__.py shim")
    return True


def restore_semantic(install, log, dry):
    path = os.path.join(install, SEM_REL)
    src = open(path, encoding="utf-8").read()
    if SEM_SHIM not in src:
        log.say("  shim not present (already stock).")
        return
    if dry:
        log.say("  [dry-run] would remove the Python-tier shim")
        return
    open(path, "w", encoding="utf-8", newline="").write(src.replace(SEM_SHIM, ""))
    log.say("  shim removed.")


# --- model step --------------------------------------------------------------

def fetch(url, dest, log):
    part = dest + ".part"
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
            os.replace(part, dest)
            return
        except Exception as e:
            log.endtick()
            log.say("      attempt %d failed: %s" % (attempt, e))
            time.sleep(3 * attempt)
    try:
        os.remove(part)
    except OSError:
        pass
    raise SetupError("download failed: " + url)


def model_step(appdata, model_dir, log, dry):
    mroot = os.path.join(appdata, "Polydex", "models")
    msub = os.path.join(mroot, MODEL_ID)
    if dry:
        log.say("  [dry-run] would ensure the model bundle under " + mroot)
        return True
    os.makedirs(msub, exist_ok=True)
    ok = True
    for remote, name, ref in MODEL_FILES:
        dest = os.path.join(msub, name)
        size = os.path.getsize(dest) if os.path.isfile(dest) else 0
        if size >= MIN_SANE[name]:
            if size != ref:
                log.say("  %s present (%s B; reference %s B - export updated?)"
                        % (name, f"{size:,}", f"{ref:,}"))
            else:
                log.say("  %s present (%s B)" % (name, f"{size:,}"))
            continue
        local = os.path.join(model_dir, name) if model_dir else None
        if local and os.path.isfile(local) \
                and os.path.getsize(local) >= MIN_SANE[name]:
            log.say("  copying %s from %s" % (name, model_dir))
            shutil.copy2(local, dest)
        else:
            fetch("%s/%s" % (HF_REPO, remote), dest, log)
        size = os.path.getsize(dest)
        if size < MIN_SANE[name]:
            log.say("  [FAIL] %s is only %s B" % (name, f"{size:,}"))
            ok = False
    if not ok:
        return False
    # flat copies + manifest for the Python-side SearchModelService checks
    for _r, name, _s in MODEL_FILES:
        shutil.copy2(os.path.join(msub, name), os.path.join(mroot, name))
    import json
    with open(os.path.join(mroot, "manifest.json"), "w",
              encoding="utf-8") as f:
        json.dump(MANIFEST, f)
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

    data = bytearray(open(os.path.join(install, "entitlement.dll"), "rb").read())
    fo = va_to_fo(data, DLL_IMG_BASE, DLL_VA_VERIFY)
    check(bytes(data[fo:fo + len(DLL_STUB)]) == DLL_STUB,
          "entitlement.dll verify() stub")

    data = bytearray(open(os.path.join(install, "Polydex.exe"), "rb").read())
    for g in EXE_GETTERS:
        fo = va_to_fo(data, EXE_IMG_BASE, g["va"])
        check(bytes(data[fo:fo + len(g["stub"])]) == g["stub"], g["label"])

    sem = open(os.path.join(install, SEM_REL), encoding="utf-8").read()
    check(SEM_SHIM in sem, "semantic/__init__.py shim")

    if expect_model:
        mroot = os.path.join(appdata, "Polydex", "models")
        msub = os.path.join(mroot, MODEL_ID)
        for _r, name, ref in MODEL_FILES:
            p = os.path.join(msub, name)
            size = os.path.getsize(p) if os.path.isfile(p) else 0
            check(size >= MIN_SANE[name],
                  "model %s (%s B)" % (name, f"{size:,}"))
        check(os.path.isfile(os.path.join(mroot, "manifest.json")),
              "model manifest.json")
    return all(results)


def verify_stock(install, log):
    results = []

    def check(ok, label):
        results.append(ok)
        log.say("  [%s] %s" % ("PASS" if ok else "FAIL", label))

    data = bytearray(open(os.path.join(install, "entitlement.dll"), "rb").read())
    fo = va_to_fo(data, DLL_IMG_BASE, DLL_VA_VERIFY)
    check(bytes(data[fo:fo + len(DLL_STOCK)]) == DLL_STOCK,
          "entitlement.dll verify() is stock")

    data = bytearray(open(os.path.join(install, "Polydex.exe"), "rb").read())
    for g in EXE_GETTERS:
        fo = va_to_fo(data, EXE_IMG_BASE, g["va"])
        check(bytes(data[fo:fo + len(g["stock"])]) == g["stock"],
              g["label"].split(" -> ")[0] + " is stock")

    sem = open(os.path.join(install, SEM_REL), encoding="utf-8").read()
    check(SEM_SHIM not in sem, "semantic/__init__.py is stock")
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

def main():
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
    ap.add_argument("--log", help="log file path "
                    "(default: %%TEMP%%\\PolydexProSetup.log)")
    args = ap.parse_args()

    log = Log(args.log or os.path.join(
        os.environ.get("TEMP", os.getcwd()), "PolydexProSetup.log"))
    appdata = args.appdata or os.environ.get("APPDATA", "")
    log.say("log: " + log.fh.name)

    if not args.dry_run:
        ensure_admin(sys.argv[1:], log)

    log.say()
    log.say("[1/5] locating the Polydex install")
    install = locate_install(args.install_dir, log)
    if not install:
        log.say("  [FAIL] Polydex not found - pass --install-dir.")
        return 1
    ver = file_version(os.path.join(install, "Polydex.exe")) or "?"
    log.say("  install: %s  (Polydex %s)" % (install, ver))
    if ver != VERSION_SUPPORTED and not args.force_version:
        log.say("  [FAIL] expected Polydex %s - this is %s. Offsets are"
                % (VERSION_SUPPORTED, ver))
        log.say("         build-specific; use --force-version to try anyway.")
        return 1

    log.say("[2/5] preparing")
    if not args.dry_run:
        stop_app(log)
    else:
        log.say("  [dry-run] a running Polydex would be closed here")

    if args.restore:
        log.say("[3/5] restoring the stock build")
        for name in ("entitlement.dll", "Polydex.exe"):
            live = os.path.join(install, name)
            bak = live + ".bak"
            if os.path.isfile(bak):
                # entitlement.dll carries no version resource, so compare
                # sizes first and only distrust a backup whose version
                # resource actually disagrees with the live file.
                same = (os.path.getsize(bak) == os.path.getsize(live)
                        and (file_version(bak) is None
                             or file_version(live) is None
                             or file_version(bak) == file_version(live)))
                if not same and not args.force_version:
                    log.say("  [FAIL] %s.bak is from another build than the"
                            % name)
                    log.say("         installed files - refusing "
                            "(use --force-version).")
                    return 1
                if args.dry_run:
                    log.say("  [dry-run] would restore " + bak)
                else:
                    shutil.copy2(bak, live)
                    log.say("  restored " + live)
            else:
                log.say("  no backup for %s (leaving as is)" % name)
        restore_semantic(install, log, args.dry_run)
        if args.purge_model:
            log.say("[4/5] removing the model bundle")
            purge_model(appdata, log, args.dry_run)
        log.say("[5/5] verifying")
        if args.dry_run:
            log.say("  [dry-run] checks run on a real pass")
        ok = verify_stock(install, log) if not args.dry_run else True
        log.say()
        if args.dry_run:
            log.say("Dry-run complete - nothing was changed.")
        elif ok:
            summary_stock(log)
        else:
            log.say("Some checks failed - see the [FAIL] lines above.")
        return 0 if ok else 1

    log.say("[3/5] backing up and applying the local improvements")
    for name in ("entitlement.dll", "Polydex.exe"):
        fresh_backup(os.path.join(install, name), log, args.dry_run)
    ok = patch_dll(install, log, args.dry_run)
    ok = patch_exe(install, log, args.dry_run) and ok
    ok = patch_semantic(install, log, args.dry_run) and ok
    if not ok:
        log.say()
        log.say("  A patch site did not match this build - nothing further")
        log.say("  will be done. If Polydex was updated, re-run once the")
        log.say("  stock binaries are back in place.")
        return 1

    if args.no_model:
        log.say("[4/5] model installation skipped (--no-model)")
    else:
        log.say("[4/5] installing the search model (SigLIP 2, ONNX)")
        if not model_step(appdata, args.model_dir, log, args.dry_run):
            log.say("  [FAIL] model installation incomplete - see above.")
            return 1

    log.say("[5/5] verifying")
    if args.dry_run:
        log.say("  [dry-run] checks run on a real pass")
    ok = verify(install, appdata, log, expect_model=not args.no_model) \
        if not args.dry_run else True
    log.say("-" * 62)
    if args.dry_run:
        log.say("Dry-run complete - nothing was changed.")
    elif ok:
        summary_enabled(log, model=not args.no_model)
        if args.launch:
            os.startfile(os.path.join(install, "Polydex.exe"))
    else:
        log.say("Some checks failed - see the [FAIL] lines above.")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SetupError as e:
        print("\n[ERROR] %s" % e, file=sys.stderr, flush=True)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nAborted by user.", flush=True)
        sys.exit(130)
