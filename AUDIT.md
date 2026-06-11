# Corpus + OSS audit — organ-deploy-info

**Date:** 2026-06-11 · **Verdict:** KEEP (no duplicate, no OSS adopt-candidate)

## (A) Corpus check — duplicate?

**Result: not a duplicate.** Faithful, current extraction of the decision core
of discovery-engine `app/services/deploy_info.py`
(`stamp_and_announce_deploy` / `stamp_deploy_event` / `compose_deploy_message`).
The `decide()` contract, ports, decision table, and message format still mirror
the source; no drift. `test_organ.py` (26 tests) + conformance pass.

Scanned all 177 `Data-Flow-Advisory/organ-*` repos for overlapping capability.
The only adjacent organ is **organ-railway-deploys**, which is distinct: it
classifies Railway `NEEDS_APPROVAL` deployments + queued-behind cascade
warnings (sourced from `railway_deploys.py`) — a deploy-*approval-gating*
decision, not the deploy-*identity stamp/announce* decision this organ owns.
No other organ resolves "is this a genuinely new build worth recording +
announcing, dedup'd on SHA".

## (B) OSS check — adopt instead?

**Result: keep — no permissive OSS drop-in.** This is ~50 lines of bespoke,
deterministic glue tightly bound to the platform's own conventions: SHA-dedup
against prior `PlatformEvent` deploy history, `announced_shas` dedup, the
operator one-liner format, and a source-driven (`build_stamp` > `railway_env` >
`git`) confidence metric. Generic release/deploy tooling in the OSS market
(e.g. release-please, Sentry release tracking, deploy-webhook notifiers) are
full I/O-owning services — exactly the I/O this organ deliberately excludes so
the decision stays pure and composable. Adopting one would re-introduce the
side effects the extraction removed without replacing the platform-specific
decision. No adopt-candidate.

## Freshness stamp

`ports.json` `_checked` block: `corpus_checked=2026-06-11`,
`oss_checked=2026-06-11`.
