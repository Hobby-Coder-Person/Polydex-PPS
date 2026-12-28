# Changelog

## Unreleased

## 1.1.0 — hardened rewrite (29 December 2026)

Prompted by a full external audit, every reported issue was fixed and the setup gained a
regression suite. A re-run on 1.0.0's output is recognized and left untouched - no re-patching,
no re-download.

### Reliability

- **Two-phase apply.** All three layers are read and classified first; any site that is neither
  stock nor already-enabled aborts the run *before the first write*. A partial application is no
  longer possible. Writes are atomic (`os.replace`) and rolled back completely if any of them fails.
- **Downloads are pinned and verified.** The model comes from a fixed Hugging Face revision
  (`resolve/<sha>`), and every file must match its pinned size and SHA-256 after download;
  incomplete transfers are detected and discarded. A cold Windows certificate store now gets an
  actionable hint instead of a bare TLS error.
- **Backups.** Only stock binaries are backed up (an enabled binary is never "backed up" over the
  pristine copy), a stale `.bak` from another build is archived as `.bak-<timestamp>` exactly once,
  and the old tail-copy of the patch window is gone - only the stub bytes are written.
- **Restore** verifies each backup's build before using it, refuses mismatched ones, and (with
  `--purge-model`) confirms the model folder is actually gone.

### Correctness

- The DLL stub pins trial to `0` (`valid=1, pro=1, trial=0`); 1.0.0's stub is recognized in place
  and never rewritten.
- Command-line quoting goes through `subprocess.list2cmdline` - a trailing backslash in
  `--install-dir` can no longer corrupt the elevated re-invocation.
- The elevation re-launch forwards `%APPDATA%` explicitly, so the model lands in the right
  account's profile even when UAC switches accounts.
- `--install-dir` is authoritative: a wrong path fails instead of silently falling back to the
  registry location.
- The Python-tier patch anchors on a top-level `import polydex` line and preserves the file's
  existing newline style (CRLF files stay CRLF); stale `__pycache__` is cleared after applying.
- RVA-to-offset translation validates the PE headers it reads (MZ/PE32+/image base) and refuses
  impossible mappings.
- A running Polydex is closed with `taskkill /t` (whole tree) and awaited before patching;
  `--launch` starts the app de-elevated via the shell.
- Every failure path - including unexpected exceptions - reaches the log file, which is always
  closed cleanly.

### Experience

- Double-clicked runs hold the console open at the end (`--no-pause` or `PPS_NO_PAUSE=1` opts out;
  CI and piped runs are never held).
- `Setup-PolydexPPS.cmd` tries `py -3` then `python`, and explains itself (with the release-exe
  alternative) when neither exists.
- The model's flat copies are NTFS hard links where possible - one copy on disk, not two.

### Tests and CI

- **49-case regression suite** (`tests/`): synthetic PE32+ fixtures for every patch site, download
  completeness/hash checks against mocked responses, quoting and elevation arguments, backup edge
  cases, and full end-to-end runs (apply, idempotent re-run, restore, purge, partial-failure
  aborts). CI runs compile, the suite, and the no-Polydex smoke guard on every push.
- **Re-validated in a clean VM**: suite green (49/49), launcher paths checked, and a real download
  from the pinned revision verified byte-for-byte ([validation record](docs/VALIDATION.md)).

## 1.0.0 — first release (29 December 2026)

- **Single-file setup** (`PolydexProSetup.exe`, ~8 MB, no prerequisites) that enables the local
  Pro Search feature of Polydex 1.1.1 and installs its semantic search model.
- Three guarded, idempotent enablement layers - entitlement flags, UI getters, Python tier - each
  verified by reading the patched bytes back ([technical notes](docs/TECHNICAL_NOTES.md)).
- The model bundle installs from the public SigLIP 2 base/16@384 ONNX export: download with live
  progress, or copy from a local folder on offline machines (`--model-dir`).
- `--restore` (optionally `--purge-model`) returns the stock build; `--dry-run` shows the plan
  without changing anything.
- **Validated end to end** against the official signed setup on a clean Windows 11 VM: patch pass,
  940 MB download pass, rollback and offline recovery all green ([validation record](docs/VALIDATION.md)).
