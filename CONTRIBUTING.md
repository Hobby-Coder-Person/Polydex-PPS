# Contributing

Set the project up as in the [README](README.md), then run `python PolydexProSetup.py --dry-run`
before you send a change: on a machine with Polydex installed it must end with
`Dry-run complete - nothing was changed.` and exit 0. CI runs the same script on a machine *without*
Polydex and expects the graceful not-found exit (1) instead.

## Never commit

- Anything taken from a Polydex installation: binaries, `.bak` backups, logs, crash dumps, settings
  files. The patches are described in the [technical notes](docs/TECHNICAL_NOTES.md); the setup
  applies them to the reader's own install.
- Personal details: user names, home folders, host names, machine-specific paths.
- Model weights: the setup downloads or copies them; the repository carries none.

## Rules for changes

- **One layer at a time.** The three enablement layers are independent. Keep each patch guarded so
  that an unknown build aborts instead of guessing.
- **Patch sites are build-specific.** A change targeting a new Polydex version needs freshly located
  offsets and stock signatures in `PolydexProSetup.py`, and a fresh validation run.
- **Keep every step idempotent.** Re-running the setup after a Polydex self-update is the supported
  recovery path; a second run must detect `already enabled` everywhere and change nothing.
- **Verify by independent read.** The setup reads back every patched byte and every model file
  before reporting success; keep the verification list in sync with what the steps change.
