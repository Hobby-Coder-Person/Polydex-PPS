# Changelog

## Unreleased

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
