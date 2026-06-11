# organ-deploy-info

A pure decision organ that decides what to do about a **deploy-identity
snapshot**: whether the current build is a genuinely *new* deploy worth
recording (stamping) and announcing to the operator, and what the
operator-facing announcement should say.

## Overview

This organ implements the **pure organ contract** from the Data-Flow-Advisory
orchestrator. It is the extracted decision core of discovery-engine's
[`app/services/deploy_info.py`](https://github.com/Data-Flow-Advisory/discovery-engine).

That module mixes the decision with heavy I/O:

- resolving the commit SHA from a build-stamp file → Railway env vars → local git,
- reading `PlatformEvent` deploy history,
- parsing `git log` for PR numbers merged since the last deploy,
- writing `PlatformEvent` + `PendingWidgetAction` rows and firing a WhatsApp/PWA alert.

None of that belongs in a composable decision. **The organ consumes the
*already-resolved* snapshot** (the result of those reads) and returns the
decision; the caller performs the writes the decision authorises. It is:

- **Pure** — no env reads, no git/subprocess, no DB, no file I/O, no globals.
- **Deterministic** — same input → same output.
- **Stdlib-only** — no external dependencies (Python 3.7+).
- **Fail-safe** — empty / unknown state returns a valid `skip` decision.

## Signature

```python
def decide(state: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
    ...
```

### `state` — the resolved deploy snapshot

The output of `deploy_info.resolve_deploy_info()` (all keys optional; `{}` is valid):

```json
{
  "commit_sha":       "dc21c37c2ff0...aabbccdd",
  "commit_sha_short": "dc21c37",
  "branch":           "main",
  "deployment_id":    "dep-0042",
  "environment":      "production",
  "build_time":       "2026-06-10T13:25:00",
  "deployed_at":      "2026-06-10T13:30:00",
  "source":           "build_stamp"
}
```

`source` is one of `build_stamp | railway_env | git | none` and drives the
confidence metric (a build stamp baked into the image is the most trustworthy
identity; a local-git checkout the least).

### `context` — prior-deploy state the caller has already read

```json
{
  "previous_sha":   "fd4893fa9...",
  "announced_shas": ["fd4893fa9..."],
  "prs":            [2116, 2107, 2113, 2114]
}
```

- `previous_sha` — full SHA of the most recently recorded deploy (or `null`).
- `announced_shas` — SHAs already announced to the operator (dedup guard).
- `prs` — PR numbers merged since `previous_sha` (the caller computes these
  from `git log`; the organ never shells out).

## Return value

```json
{
  "output": {
    "action":          "announce | stamp_only | skip",
    "should_stamp":    true,
    "should_announce": true,
    "is_new_sha":      true,
    "commit_sha":      "dc21c37c2ff0...",
    "commit_sha_short":"dc21c37",
    "previous_sha":    "fd4893fa9...",
    "prs":             [2107, 2113, 2114, 2116],
    "message":         "Deployed dc21c37 at 2026-06-10T13:30:00; includes #2107, #2113, #2114, #2116"
  },
  "rationale": "New build dc21c37 is live carrying 4 merged PR(s) ...",
  "self_metric": { "confidence": 0.95 }
}
```

### Decision table

| Condition | `action` | stamp | announce |
|-----------|----------|:-----:|:--------:|
| `state == {}` or `commit_sha` unknown | `skip` | ✗ | ✗ |
| `previous_sha == commit_sha` (reboot / sibling worker) | `skip` | ✗ | ✗ |
| No `previous_sha` (first-ever recorded deploy) | `stamp_only` | ✓ | ✗ |
| New SHA, already in `announced_shas` | `stamp_only` | ✓ | ✗ |
| New SHA, not yet announced | `announce` | ✓ | ✓ |

This mirrors `deploy_info.stamp_and_announce_deploy()`: stamp every new SHA,
announce only a *genuine redeploy* (a prior SHA existed and differed) that
hasn't already been announced. The message format matches
`deploy_info.compose_deploy_message()`.

## Usage

```python
from organ import decide

state = {
    "commit_sha": "dc21c37c2ff0...",
    "commit_sha_short": "dc21c37",
    "deployed_at": "2026-06-10T13:30:00",
    "source": "build_stamp",
}
context = {"previous_sha": "fd4893fa9...", "prs": [2116, 2107]}

result = decide(state, context)

if result["output"]["should_announce"]:
    notify_operator(result["output"]["message"])   # caller does the I/O
if result["output"]["should_stamp"]:
    record_deploy_event(result["output"])
```

### Empty state (fail-safe)

```python
result = decide({}, {})
assert result["output"]["action"] == "skip"
assert result["self_metric"]["confidence"] <= 0.5
```

## Confidence

`self_metric.confidence` reflects trust in the deploy identity plus the
clarity of the call:

- Driven by `source`: `build_stamp` 0.95 · `railway_env` 0.85 · `git` 0.70 · `none` 0.40.
- Unknown SHA → 0.2 (cannot identify the build).
- First-ever deploy → trimmed ×0.9 (the new-vs-not judgement has no anchor).
- Floor 0.1, ceiling 1.0.

## Examples

See `samples/`:

- `first_deploy.json` — first recorded build → `stamp_only`
- `new_deploy_announce.json` — genuine redeploy → `announce`
- `reboot_same_sha.json` — reboot of the live build → `skip`

```bash
python samples/usage_example.py
```

## CLI (orchestrator shell-out)

The organ ships a thin CLI adapter so the orchestrator can shell out to it like
any other organ. It reads `{state, context}` JSON from stdin (or `$ORGAN_INPUT`)
and writes `{output, rationale, self_metric}` to stdout:

```bash
python organ.py < samples/new_deploy_announce.json
```

## Tests

```bash
python -m pytest test_organ.py -v
```

Coverage: return shape, empty/unknown state, reboot detection, first-deploy
stamping, redeploy announcement, dedup, PR formatting + truncation, source-driven
confidence, determinism, input non-mutation, and the CLI adapter round-trip.

## Ports (connection standard)

`ports.json` is the machine-readable wiring manifest the orchestrator uses to
connect this organ to others. It declares the `state` keys `decide()` reads
(`inputs`) and the keys it writes under `output` (`outputs`), each mapped to a
type from the `types.json` vocabulary:

| Direction | Name | Type | Required |
|-----------|------|------|----------|
| input | `commit_sha` | string | no |
| input | `commit_sha_short` | string | no |
| input | `source` | string | no |
| input | `deployed_at` | string | no |
| output | `action` | string | — |
| output | `should_stamp` | boolean | — |
| output | `should_announce` | boolean | — |
| output | `is_new_sha` | boolean | — |
| output | `commit_sha` | string | — |
| output | `commit_sha_short` | string | — |
| output | `previous_sha` | string (nullable) | — |
| output | `prs` | array | — |
| output | `message` | string | — |

All inputs are `required: false` because `decide()` fail-safes on empty
`state` (`{}` → `skip`). `context.*` keys (`previous_sha`, `announced_shas`,
`prs`) are caller-side prior-state, **not** ports. `previous_sha` is emitted
as a string or `null`; it is typed `string` in the vocabulary.

`types.json` is vendored from the orchestrator's canonical vocabulary
(unreachable from CI at authoring time); reconcile when that publishes a
fetchable `types.json`. `check_ports.py` (run in the conformance workflow)
asserts `ports.json` parses, every type exists in the vocabulary, and the
declared names exactly match what `decide()` reads from `state` / writes
under `output`.

## Integration with the orchestrator

1. The orchestrator (or a deploy hook) resolves the deploy snapshot and reads
   prior-deploy state from `PlatformEvent` history.
2. It feeds `state` + `context` to this organ.
3. The organ returns whether to stamp / announce + the message.
4. The caller performs the DB writes and operator alert the decision authorises.

Keeping the decision pure lets it run in CI, be unit-tested without a database,
and compose with other organs (e.g. fan-out across multiple environments).

## License

Part of the Data-Flow-Advisory platform. See parent repo for license.

---

**Organ format**: Pure orchestrator contract · **Python**: 3.7+
