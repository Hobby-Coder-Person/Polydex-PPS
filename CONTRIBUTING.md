# Contributing

Set the project up as in the [README](README.md), then check a change before you send it:

```
python -m unittest discover -s tests      # must be all green (no Polydex needed)
python PolydexProSetup.py --dry-run       # on a machine with Polydex installed it must end with
                                         # Dry-run complete - nothing was changed. and exit 0
```

CI runs both on every push, plus the same dry-run on a machine *without* Polydex, where the
graceful not-found exit (1) is expected.

The suite needs nothing but Python 3.8+ on Windows: the patch-layer tests build synthetic PE32+
fixtures, and the download tests run against mocked responses - no network, no Polydex install.
If you touch `PolydexProSetup.py`, add or extend a case in `tests/` that fails without your change.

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
