# Polydex-PPS

[![ci](https://github.com/Hobby-Coder-Person/Polydex-PPS/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Hobby-Coder-Person/Polydex-PPS/actions/workflows/ci.yml)

**Polydex PPS** ("Pro-less Pro Search") enables the local Pro Search feature of the **Polydex** asset
browser and installs the semantic search model it runs on.

Polydex ships a fully local Pro Search pipeline: a SigLIP 2 image/text encoder in ONNX, run in-process
on your GPU, that indexes your assets and answers plain-language searches. The stock build keeps it
behind a plan check. PPS is a single self-contained setup that switches the local pipeline on and
places the model files where the app looks for them. Everything runs on your PC; nothing leaves it.

A second run on an already-enabled install (`--dry-run`, paths shortened):

```
==============================================================
 Polydex PPS - Pro Search setup 1.1.0  |  2026-12-29 03:48
 Local enablement toolkit for Polydex 1.1.1 (Windows x64)
==============================================================
log: %TEMP%\PolydexProSetup.log

[1/5] locating the Polydex install
  install: C:\Program Files\Polydex\Polydex  (Polydex 1.1.1)
[2/5] preparing
  [dry-run] a running Polydex would be closed here
[3/5] checking patch sites and backing up
  entitlement.dll verify(): enabled
  EntitlementClient.hasProPlan -> true: enabled
  EntitlementClient.isTrial -> false: enabled
  semantic/__init__.py shim: enabled
[4/5] installing the search model (SigLIP 2, ONNX)
  [dry-run] would ensure the model bundle under %APPDATA%\Polydex\models
[5/5] verifying
--------------------------------------------------------------
Dry-run complete - nothing was changed.
```

## Quick start

You need a Windows x64 PC and **Polydex 1.1.1** installed - the build the current patch sites are made for.

1. Download **`PolydexProSetup.exe`** from the [latest release](../../releases), or clone this
   repository and run **`Setup-PolydexPPS.cmd`** (needs [Python 3](https://www.python.org/downloads/) on PATH).
2. Double-click it and accept the UAC prompt.
3. Watch the console: it must end with every check `[PASS]`. The first run downloads the model
   (~940 MB) with live progress; `--no-model` skips that, and `--model-dir` installs it from a
   local folder on offline machines.
4. Start Polydex. The Pro Search card routes straight to search, and the app log shows
   `Semantic search enabled`.

Everything stays on your PC. Changed your mind? **`--restore`** returns the application to the stock
build; add **`--purge-model`** to remove the model folder with it.

**Tip — keep it enabled: turn off automatic updates in Polydex's settings.** A self-downloaded
update installs fresh binaries and silently overwrites the local improvements, so Pro Search drops
out until you re-run the setup. The model is unaffected (it lives in app data), and if an update
slips through anyway, just run the setup again — it is idempotent and re-applies everything.

## Options

| flag | meaning |
|------|---------|
| *(none)* | full install: patches + model download |
| `--no-model` | patch-only pass |
| `--model-dir <dir>` | copy `text_model.onnx`, `vision_model.onnx`, `tokenizer.model` from a folder instead of downloading |
| `--restore [--purge-model]` | roll back to the stock build |
| `--dry-run` | show the plan, change nothing |
| `--install-dir <dir>` | override the detected install directory |
| `--appdata <dir>` | override `%APPDATA%` - use when the elevation account differs from the account that runs Polydex |
| `--force-version` | proceed even if the installed Polydex is not 1.1.1 (patch sites are build-specific - inspect first) |
| `--launch` | start Polydex (de-elevated, as your desktop account) when finished |
| `--log <file>` | log path (default `%TEMP%\PolydexProSetup.log`) |
| `--no-pause` | skip the "press a key" hold when launched by double-click (`PPS_NO_PAUSE=1` works too) |

## How it works

Polydex consults the plan in three places before Pro Search may run. The setup addresses each,
verifying every patched byte by reading it back:

| layer | site | what the setup writes |
|---|---|---|
| entitlement flags | `entitlement.dll` `polydex::entitlement::verify` (offset `0x2F80`) | a 10-byte stub returning local Pro flags |
| UI getters | `Polydex.exe` `EntitlementClient.hasProPlan` / `.isTrial` | 3-byte getters returning `true` / `false` |
| Python tier | `server/src/semantic/__init__.py` | a one-line shim pinning `polydex.has_pro_plan()` |
| search model | `%APPDATA%\Polydex\models\siglip2-b16-384\` | the SigLIP 2 ONNX bundle + `manifest.json` |

Nothing is written until every patch site has been read and classified as *stock* or *already
enabled* - any unknown build aborts before the first write, so a partial pass cannot happen. Both
binaries are backed up as `.bak` (only from stock files; a stale backup from another build is
archived, not overwritten), writes are atomic with full rollback on failure, and re-running on an
enabled install touches nothing. That is what makes it safe to re-run after a Polydex self-update.
The model bundle is the public
[SigLIP 2 base/16@384 ONNX export](https://huggingface.co/onnx-community/siglip2-base-patch16-384-ONNX),
downloaded from a pinned, immutable revision and verified against pinned SHA-256 hashes and exact
sizes before it is ever used; the setup also places the flat copies (as hard links where the
filesystem allows) and `manifest.json` that the app's Python side checks.

The full patch-site walkthrough - locating chains, flag layout, crash forensics - is in the
[technical notes](docs/TECHNICAL_NOTES.md).

## Validation

Every mode was tested end to end on a clean Windows 11 VM against the **official signed
`polydex-windows-setup.exe`** (Polydex 1.1.1):

| run | mode | result |
|-----|------|--------|
| A | `--no-model` | all three layers applied, all `[PASS]`, exit 0 |
| B | full | idempotent re-detect + 940 MB download at exact reference sizes, all `[PASS]` |
| C | `--restore` | binaries byte-stock, shim removed, all `[PASS]` |
| D | offline `--model-dir` | full recovery from stock binaries + local cache, zero network, all `[PASS]` |

Each result was also confirmed by an independent byte read outside the setup. The raw logs are in
the [validation record](docs/VALIDATION.md). Since 1.1.0 the setup also ships a 49-case
regression suite ([`tests/`](tests)) covering every layer, the download integrity checks, quoting,
backups and full end-to-end runs against synthetic installs - CI runs it on every push.

## What's inside

| File / folder | Contents |
|---|---|
| [`PolydexProSetup.py`](PolydexProSetup.py) | The setup - one file, standard library only |
| [`Setup-PolydexPPS.cmd`](Setup-PolydexPPS.cmd) | Run it from a clone without building |
| [`tests/`](tests) | 49-case regression suite (synthetic PE fixtures, mocked downloads) |
| [`docs/`](docs) | Technical notes and the validation record |
| [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | Compile + tests + smoke checks on every push |

## Building from source

The release `.exe` is the same file packaged with
[PyInstaller](https://pyinstaller.org):

```
python -m PyInstaller --onefile --uac-admin --noconfirm --clean ^
  --name PolydexProSetup --distpath dist --workpath build PolydexProSetup.py
```

One-file executables occasionally trip heuristic antivirus scanners; running the `.py` directly with
any Python 3.8+ behaves identically.

## Learn more

- [Technical notes](docs/TECHNICAL_NOTES.md) and the [validation record](docs/VALIDATION.md)
- [Changelog](CHANGELOG.md) and [how to contribute](CONTRIBUTING.md)

## Fair use

This is an independent hobby project, not affiliated with or endorsed by Poliigon. It works only on
the copy of Polydex installed on your own machine, runs entirely locally, and never touches
Poliigon's servers or accounts. It contains none of Poliigon's binaries or model files: the patches
are applied to your install by the setup, and the model comes from the public ONNX export.

The code and documentation are under the [MIT License](LICENSE). Polydex, and its Pro tier, belong
to their owners.
