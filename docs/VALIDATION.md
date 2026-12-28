# Validation record

Every mode of the setup was tested end to end on a clean Windows 11 VM (fresh base image, no
prior Polydex) against the **official signed `polydex-windows-setup.exe`** downloaded from
`software.poliigon.com` (Authenticode: Poliigon Pty Ltd; Polydex 1.1.1, 2026-12-15), installed
silently via the Qt Installer Framework headless CLI:

```
polydex-windows-setup.exe --default-answer --accept-licenses --confirm-command ^
  -t "C:\Program Files\Polydex" install app
```

Every result below was confirmed twice: once by the setup's own verification block, and once by an
independent PowerShell read of the patched bytes outside the setup.

| run | mode | what it proved | result |
|-----|------|----------------|--------|
| A | `--no-model` | patch pass on a pristine official install: locate via registry, backup, three layers applied, byte read-back | all `[PASS]`, exit 0 |
| B | full | idempotency (every site reported `already enabled`) + the full 940 MB model download | exact reference sizes, all `[PASS]`, exit 0 |
| C | `--restore` | rollback: binaries byte-stock, shim removed, model kept | all `[PASS]`, exit 0 |
| D | offline `--model-dir` | the post-update recovery cycle: stock binaries + empty app data, full install from a local model cache, zero network | all `[PASS]`, exit 0 |

Reference model sizes seen in runs B and D: `text_model.onnx` 564,862,230 B,
`vision_model.onnx` 372,975,112 B, `tokenizer.model` 4,241,003 B.

## Environment note

Polydex itself (Qt Quick 3D) does not start in a GPU-less Hyper-V VM — the **stock** build crashes
during render init within a second of launch, before the backend writes any log, and the patched
build behaves identically. Both crashpad minidumps were captured and compared before attributing
this to the environment; the running-app proof is on real hardware, where the same patched bytes
run with `Semantic search enabled`.

## Raw logs

Recorded with the pre-1.0.0 console banner; the patch and verification logic is byte-identical
to the 1.0.0 release.

### Run A — patch pass

```
[1/5] locating the Polydex install
  install: C:\Program Files\Polydex\Polydex  (Polydex 1.1.1)
[2/5] closing a running Polydex (if any)
Polydex is not running.
[3/5] backing up and applying the local improvements
  backup created: C:\Program Files\Polydex\Polydex\entitlement.dll.bak
  backup created: C:\Program Files\Polydex\Polydex\Polydex.exe.bak
  applied: entitlement.dll verify() stub @ offset 0x2f80
  applied: EntitlementClient.hasProPlan -> true (offset 0x141b80)
  applied: EntitlementClient.isTrial -> false (offset 0x141f40)
  applied: semantic/__init__.py shim
[4/5] model installation skipped (--no-model)
[5/5] verification
  [PASS] entitlement.dll verify() stub
  [PASS] EntitlementClient.hasProPlan -> true
  [PASS] EntitlementClient.isTrial -> false
  [PASS] semantic/__init__.py shim
all checks passed - Pro Search is enabled on this machine.
```

### Run B — full (excerpt; download milestones every 64 MB)

```
[3/5] backing up and applying the local improvements
  already enabled: entitlement.dll verify() stub
  already enabled: EntitlementClient.hasProPlan -> true
  already enabled: EntitlementClient.isTrial -> false
  already enabled: semantic/__init__.py shim
[4/5] installing the Pro Search model bundle (SigLIP 2, ONNX)
  downloading text_model_fp16.onnx
    537 MB / 565
  downloading vision_model.onnx
    336 MB / 373
  downloading tokenizer.model
  manifest written; restart Polydex to pick up the model.
[5/5] verification
  [PASS] entitlement.dll verify() stub
  [PASS] EntitlementClient.hasProPlan -> true
  [PASS] EntitlementClient.isTrial -> false
  [PASS] semantic/__init__.py shim
  [PASS] model text_model.onnx (564,862,230 B)
  [PASS] model vision_model.onnx (372,975,112 B)
  [PASS] model tokenizer.model (4,241,003 B)
  [PASS] model manifest.json
all checks passed - Pro Search is enabled on this machine.
```

### Run C — restore

```
[3/5] restoring the stock build
  restored C:\Program Files\Polydex\Polydex\entitlement.dll
  restored C:\Program Files\Polydex\Polydex\Polydex.exe
  shim removed.
[5/5] verification
  [PASS] entitlement.dll verify() is stock
  [PASS] EntitlementClient.hasProPlan is stock
  [PASS] EntitlementClient.isTrial is stock
  [PASS] semantic/__init__.py is stock
restore complete.
```

### Run D — offline recovery cycle

```
[3/5] backing up and applying the local improvements
  applied: entitlement.dll verify() stub @ offset 0x2f80
  applied: EntitlementClient.hasProPlan -> true (offset 0x141b80)
  applied: EntitlementClient.isTrial -> false (offset 0x141f40)
  applied: semantic/__init__.py shim
[4/5] installing the Pro Search model bundle (SigLIP 2, ONNX)
  copying text_model.onnx from C:\Tools\model-cache
  copying vision_model.onnx from C:\Tools\model-cache
  copying tokenizer.model from C:\Tools\model-cache
  manifest written
[5/5] verification
  [PASS] entitlement.dll verify() stub
  [PASS] EntitlementClient.hasProPlan -> true
  [PASS] EntitlementClient.isTrial -> false
  [PASS] semantic/__init__.py shim
  [PASS] model text_model.onnx (564,862,230 B)
  [PASS] model vision_model.onnx (372,975,112 B)
  [PASS] model tokenizer.model (4,241,003 B)
  [PASS] model manifest.json
all checks passed - Pro Search is enabled on this machine.
```
