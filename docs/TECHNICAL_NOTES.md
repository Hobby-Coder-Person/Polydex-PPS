# Technical notes

How Polydex 1.1.1 (Windows x64, Qt 6.8 C++ GUI + embedded Python 3.11 backend) gates the local Pro
Search pipeline, and what the setup writes at each site.

**Install layout:** `C:\Program Files\Polydex\Polydex\`
**Per-user data:** `%APPDATA%\Polydex\` (settings, encrypted profile blob, models, logs)
**QML cache:** `%LOCALAPPDATA%\Polydex\cache\qmlcache` - compiled QML units; treat as load-bearing

---

## 1. Overview

Polydex consults the plan in **four independent places**; full enablement addresses each:

| # | Consumer | Source of truth | Treatment |
|---|----------|-----------------|-----------|
| 1 | C++ core / pyd encoder (`polydex::entitlement::current()`) | `entitlement.dll` `verify()` on the stored JWS | entry stub returning local Pro flags |
| 2 | QML UI (`EntitlementClient.hasProPlan` / `.isTrial`) | C++ getters in `Polydex.exe` | getter stubs returning `true` / `false` |
| 3 | Python backend (`polydex.has_pro_plan()`) | **encrypted profile blob** (`metadata`, key in `.user-key`) written at login | one-line shim at the import site |
| 4 | The semantic encoder itself | the model bundle in `models\siglip2-b16-384\` | install of the public SigLIP 2 ONNX export |

Eligibility (from `server/src/semantic/__init__.py`):
`eligible() == polydex.has_pro_plan() and model.installed()`. In the stock build, `has_pro_plan()`
is fed by the login-time profile, and the model bundle is normally downloaded via a signed URL the
backend only issues to Pro accounts (`poliigon_client/api.py: get_search_model_url`).

---

## 2. Layer 1 — `entitlement.dll::verify()`

**Target:** `polydex::entitlement::verify`, VA `0x180003B80`, file offset
`0x2F80` (image base `0x180000000`, `.text` RVA `0x1000` @ raw `0x400`).
`current()` is `verify(storedJws())`, so one stub covers every DLL consumer.

**Stub (10 bytes, overwrites the original prologue; nothing outside the 10
stub bytes is touched):**

```asm
mov rax, rcx                 ; 48 89 C8   sret pointer
mov dword ptr [rax], 00000101h   ; C7 00 01 01 00 00
ret                          ; C3
```

1.0.0 deployed `00010101h` (trial byte set, empirically inert). 1.1.0 pins trial to `0`;
the setup recognizes **both** byte patterns as *enabled* and never rewrites a binary that
already carries either one.

**Flag layout** (`EntitlementFlags`, resolved empirically - see §6):

| offset | meaning | stub value |
|--------|---------|------------|
| +0 | `valid` | 1 |
| +1 | Pro-plan flag (read by the pyd encoder check: `*(char*)(flags+1)`) | 1 |
| +2 | trial flag — `0` in the 1.1.0 stub (`1` in a 1.0.0 install is accepted; the QML `isTrial` getter is pinned false by layer 2 either way) | 0 |
| +8 | `exp` (int64) | left as caller's zero → no expiry |

**Do not** write the `exp` qword at `[rax+8]` in the stub: at least one caller passes a return slot
with only 8 writable bytes before a guard page; the qword store faults (confirmed in a crashpad
minidump: fault `entitlement.dll+0x3B8F`, exception `0xC0000005`, on `mov [rax+8], r8`).

---

## 3. Layer 2 — `Polydex.exe` EntitlementClient getters

**Locating chain** (on the stripped exe, manual RIP-relative scans beat built-in xrefs):

```
RTTI ".?AVEntitlementClient@@"  (0x1419D91C8)
  → type_info (name − 16) → RVA 0x19D91B8
  → Complete Object Locator (dword RVA @ +12, sig 1) @ file 0x1989C18
  → pointer to COL @ file 0x1611BF8 → vftable VA 0x141613200
  → ctor writes vftable @ 0x1401427FD (singleton getter FUN_1401427A0)
  → vtable[2] = qt_metacall 0x1400263F0
  → dispatch helper 0x140008930: ReadProperty switch
       case 0 → FUN_140142780  hasProPlan
       case 1 → FUN_140142B40  isTrial
```

**Patches** (file offsets via `.text` RVA `0x1000` @ raw `0x400`):

| getter | VA | file offset | bytes | effect |
|--------|----|-------------|-------|--------|
| `hasProPlan` | `0x140142780` | `0x141B80` | `B0 01 C3` | returns `true` |
| `isTrial` | `0x140142B40` | `0x141F40` | `32 C0 C3` | returns `false` |

MOC property order was read from the `EntitlementClient` metaobject string table
(`hasProPlan, isTrial, hasProBadge, hasHadTrial, isNonRenewing, isPaused, trialDaysRemaining,
daysUntilPlanEnds, aiGenerationCreditBalance`).

---

## 4. Layer 3 — Python backend shim

`polydex.has_pro_plan()` (pybind, `polydex.cp311-win_amd64.pyd`) does **not** consult
`entitlement.dll`; it reads an AES-encrypted profile blob (`%APPDATA%\Polydex\metadata`, key material
in `.user-key`) written at login by `NetworkClient::parseAndPersistUserProfile` (`plan_name` ∈
free/polydex/unlimited, `has_had_trial`, `trial_end_date`, …). The blob is left untouched; the check
is pinned at the import site instead:

```python
# server/src/semantic/__init__.py, directly after `import polydex`
# Local build: Pro-tier features enabled by default.
polydex.has_pro_plan = lambda: True
```

Both consumers resolve the attribute at call time (`semantic.eligible()` and `service.py` `"pro"`
status), so the one shim covers them. The backend picks it up on next launch.

---

## 5. The search model bundle

### 5.1 What the stock flow does

`POST /search-model/download` (local) → `get_search_model_url(version)` → remote
`GET /users/download/search-model?version=N` → **signed URL, issued only to logged-in Pro accounts**
(401 signed out, 403 not Pro) → `search-model.zip` streamed and unpacked.

### 5.2 What the setup installs instead

The bundle is the public SigLIP 2 base/16@384 ONNX export; paths and tensor names were taken from
the app's own string tables:

```
%APPDATA%\Polydex\models\
├── manifest.json                  {"schema_version":1,"version":1,
│                                   "model_id":"siglip2-b16-384", ...}
├── text_model.onnx                (flat copies for the Python installer's
├── vision_model.onnx               SearchModelService manifest/file checks)
├── tokenizer.model
└── siglip2-b16-384\               ← layout the C++ encoder expects
    ├── text_model.onnx            (fp16 export; REQUIRED_FILES accepts it)
    ├── vision_model.onnx
    └── tokenizer.model            (SentencePiece)
```

Sources: `https://huggingface.co/onnx-community/siglip2-base-patch16-384-ONNX`
(`onnx/text_model_fp16.onnx`, `onnx/vision_model.onnx`, `tokenizer.model`).
Since 1.1.0 the setup downloads from a **pinned immutable revision**
(`resolve/99f5d40afb5331b81eecee4bb02c360fbb9cdf8a`) and verifies every file against pinned
sizes and SHA-256 hashes after transfer, so a changed upstream export can never silently land.

Tensor names, verified against the C++ encoder's expectations:

- text: inputs `input_ids` → output `pooler_output`
- vision: inputs `pixel_values` → output `pooler_output`

Working result on the reference install: `ONNX Runtime 1.30.0 loaded … (webgpu)`,
`siglip2-b16-384 vision graph loaded (webgpu)`, semantic scan indexing ~10.5k thumbnails in
background passes, `Semantic search enabled` in the log.

---

## 6. Crash notes (what *not* to do)

1. **Do not store `exp` in the stub** — see §2. Fault signature:
   `entitlement.dll+0x3B8F`, exception `0xC0000005`, on `[rax+8]`.
2. **Flag byte +1 must be set.** A first attempt (`01 00 01` — valid + trial-byte) passed runtime,
   but the pyd encoder's `*(char*)(flags+1)` check threw `"semantic search needs the Pro plan"`
   (pyd VA `0x18007FB40`, throw at `0x18007FC80`; string `0x180106370`).
3. **Do not delete `%LOCALAPPDATA%\Polydex\cache\qmlcache`** unless the stock binary is about to
   rebuild it. The cache is keyed by QML *source* content, so it stays valid across binary patches
   as long as the QML sources are original. Rebuild order that works: run the stock binary until
   the cache is complete, then patch.
4. **Embedded QML sources** (`MainPage.qml`, `SidebarComponent.qml` inside the RCC blobs):
   recompression is feasible (zlib, blocklen−4 padding) and round-trips byte-perfectly. QML-compile
   crashes first blamed on such edits were actually the bad DLL stub (§2); with the 10-byte stub
   the edited units compile and run fine. The setup intentionally does not touch QML blobs - with
   the getters pinned, the gated UI cannot appear anyway.
5. **The preview renderer can segfault on some assets — that is a stock bug** (the app itself logs
   `Asset caused crash, adding to ignore list`). One relaunch per offending asset; the ignore list
   is learned automatically.
6. **Minidumps** live in `%APPDATA%\Polydex\.sentry-native\reports\*.dmp` (crashpad intercepts
   before WER). Parse the exception stream's `ExceptionAddress` against the module list - no
   symbols needed to resolve module+offset.
7. **A GPU-less VM cannot run Polydex at all** - the stock build crashes during render init
   before the backend writes any log. Validate patches at the byte level there, and the running app
   on real hardware.

---

## 7. Verification checklist

1. The setup's own `[5/5] verifying` block shows `[PASS]` for every line.
2. An independent read of the patched bytes confirms:

   | site | expected |
   |---|---|
   | `entitlement.dll` @ `0x2F80` | `48 89 C8 C7 00 01 01 00 00 C3` (1.1.0 stub, trial `0`) — a 1.0.0 install shows `48 89 C8 C7 00 01 01 01 00 C3` and is equally valid |
   | `Polydex.exe` @ `0x141B80` | `B0 01 C3` |
   | `Polydex.exe` @ `0x141F40` | `32 C0 C3` |
   | `server/src/semantic/__init__.py` | shim line present, file's original newline style preserved |

3. Fresh log (`%APPDATA%\Polydex\logs\`) contains `siglip2-b16-384 vision graph loaded (webgpu)` and
   `Semantic scan finished: N encoded, 0 failed`.
4. No `"semantic search needs the Pro plan"` errors.
5. Clicking the Pro Search sidebar card routes to the search page (no modal).
6. QML cache file count stable; no new `.dmp` in sentry-native reports.

## 8. Rollback

`PolydexProSetup --restore` copies the `.bak` backups back over the patched binaries, removes the
Python shim and verifies every site is stock again. `--purge-model` also removes the model folder;
by default it is kept (it is inert without the patches). A restore refuses to run if a `.bak`
comes from a different build than the installed files - `--force-version` overrides.

## 9. Update survival

Polydex can self-update (`auto_download_updates` in `settings.ini`); an update installs fresh
binaries, which overwrites the local improvements on the exe/DLL layers — **turn automatic updates
off in Polydex's settings** to keep an enabled install stable. The search model survives updates
(it lives in app data). If an update lands anyway, just run the setup again — every step is
idempotent. A stale `.bak` from an older build is archived automatically as
`.bak-<timestamp>` before a fresh backup is taken.

## 10. Rebuilding the release exe

```
python -m PyInstaller --onefile --uac-admin --noconfirm --clean ^
  --name PolydexProSetup --distpath dist --workpath build PolydexProSetup.py
```

The `--uac-admin` manifest makes Windows show the UAC prompt on launch; without it, the script
self-elevates via `ShellExecuteW`. Running the `.py` directly with any Python 3.8+ behaves
identically to the packaged exe.
