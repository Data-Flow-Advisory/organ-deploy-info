"""Deploy Info Decision Organ — pure organ per orchestrator CONTRACT.

This organ decides what to do about a deploy-identity snapshot: whether the
current build is a genuinely NEW deploy worth recording (stamping) and
announcing to the operator, and what the operator-facing announcement should
say. Pure: no side effects, deterministic, stdlib-only.

It is the extracted decision core of discovery-engine's
``app/services/deploy_info.py``. That module mixes the decision with heavy
I/O — resolving the SHA from a build-stamp file / Railway env vars / local
git, reading ``PlatformEvent`` deploy history, parsing ``git log`` for merged
PRs, writing ``PlatformEvent`` + ``PendingWidgetAction`` rows. None of that
belongs in a composable decision. The organ consumes the *already-resolved*
snapshot (the result of those reads) and returns the decision; the caller
performs the writes the decision authorises.

Signature: decide(state: dict, context: dict) -> dict
Returns: {output, rationale, self_metric} with self_metric.confidence required.

A thin CLI adapter (``python organ.py < input.json``) reads ``{state, context}``
from stdin (or ``$ORGAN_INPUT``) and writes ``{output, rationale, self_metric}``
to stdout, so the orchestrator can shell out to this organ like any other.
"""
import json
import os
import sys
from typing import Any, Dict, List, Optional

UNKNOWN = "unknown"
_SHORT_LEN = 7

# Reliability of each resolution source, used to weight confidence. A build
# stamp is baked into the image and survives runtime env-var flakiness, so it
# is the most trustworthy; local git the least (a fleet box may be on a stale
# checkout).
_SOURCE_CONFIDENCE = {
    "build_stamp": 0.95,
    "railway_env": 0.85,
    "git": 0.70,
    "none": 0.40,
}


def decide(state: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
    """Decide whether/how to stamp + announce the current deploy.

    Args:
        state: A resolved deploy-identity snapshot, e.g. the output of
            discovery-engine ``deploy_info.resolve_deploy_info()``::

                {
                  "commit_sha":       "<full hex or 'unknown'>",
                  "commit_sha_short": "<7 hex or 'unknown'>",   # optional
                  "branch":           "<ref or 'unknown'>",
                  "deployment_id":    "<id or 'unknown'>",
                  "environment":      "<env or 'local'>",
                  "build_time":       "<ISO build timestamp or null>",
                  "deployed_at":      "<ISO process-boot timestamp>",
                  "source":           "build_stamp|railway_env|git|none",
                }

            Empty dict ``{}`` is valid (fail-safe → skip).
        context: Prior-deploy state the caller has already read::

                {
                  "previous_sha":   "<full hex of last recorded deploy>" | None,
                  "announced_shas": ["<sha>", ...],  # shas already announced (dedup)
                  "prs":            [123, 456],       # PR #s merged since previous_sha
                }

            All keys optional.

    Returns:
        {
            "output": {
                "action":          "announce" | "stamp_only" | "skip",
                "should_stamp":    bool,   # record a deploy event?
                "should_announce": bool,   # push the operator an alert?
                "is_new_sha":      bool,   # genuine redeploy (prior sha differed)?
                "commit_sha":      str,
                "commit_sha_short":str,
                "previous_sha":    str | None,
                "prs":             [int, ...],
                "message":         str,    # operator-facing one-liner ('' when skipped)
            },
            "rationale": str,
            "self_metric": {"confidence": 0.0-1.0},
        }
    """
    if not state:
        return {
            "output": _skip_output(None, None, []),
            "rationale": "No deploy snapshot provided; nothing to stamp or announce.",
            "self_metric": {"confidence": 0.3},
        }

    sha = _clean(state.get("commit_sha"))
    short = _clean(state.get("commit_sha_short")) or (sha[:_SHORT_LEN] if sha else None)
    source = (state.get("source") or "none")
    if not isinstance(source, str) or not source.strip():
        source = "none"

    previous_sha = _clean(context.get("previous_sha"))
    announced_shas = _str_list(context.get("announced_shas"))
    prs = _int_list(context.get("prs"))

    # --- Decision -----------------------------------------------------------
    # 1. Unknown sha → never pollute history with a placeholder row.
    if not sha:
        return {
            "output": _skip_output(None, previous_sha, prs),
            "rationale": "Commit SHA is unknown; refusing to stamp a placeholder "
                         "deploy event or announce an unidentifiable build.",
            "self_metric": {"confidence": 0.2},
        }

    # 2. Latest recorded deploy is already this sha → reboot / sibling worker
    #    of the same build. Nothing to do.
    if previous_sha is not None and previous_sha == sha:
        out = _skip_output(sha, previous_sha, prs)
        out["commit_sha_short"] = short or sha[:_SHORT_LEN]
        return {
            "output": out,
            "rationale": "Current SHA matches the most recently recorded deploy "
                         "(%s); reboot or sibling worker — no new event." % (short or sha[:_SHORT_LEN]),
            "self_metric": {"confidence": _source_confidence(source)},
        }

    # 3. A SHA we have not recorded as the latest → stamp it.
    is_new_sha = bool(previous_sha) and previous_sha != sha
    already_announced = sha in announced_shas
    should_announce = is_new_sha and not already_announced

    message = _compose_message(state, short, previous_sha, prs)

    output = {
        "action": "announce" if should_announce else "stamp_only",
        "should_stamp": True,
        "should_announce": should_announce,
        "is_new_sha": is_new_sha,
        "commit_sha": sha,
        "commit_sha_short": short or sha[:_SHORT_LEN],
        "previous_sha": previous_sha,
        "prs": prs,
        "message": message,
    }

    rationale = _build_rationale(is_new_sha, should_announce, already_announced,
                                 previous_sha, short or sha[:_SHORT_LEN], prs)

    confidence = _compute_confidence(source, is_new_sha, previous_sha)

    return {
        "output": output,
        "rationale": rationale,
        "self_metric": {"confidence": confidence},
    }


# ---------------------------------------------------------------------------
# Helpers (all pure)
# ---------------------------------------------------------------------------

def _skip_output(sha: Optional[str], previous_sha: Optional[str],
                 prs: List[int]) -> Dict[str, Any]:
    """The 'do nothing' output shape."""
    return {
        "action": "skip",
        "should_stamp": False,
        "should_announce": False,
        "is_new_sha": False,
        "commit_sha": sha or UNKNOWN,
        "commit_sha_short": (sha[:_SHORT_LEN] if sha else UNKNOWN),
        "previous_sha": previous_sha,
        "prs": prs,
        "message": "",
    }


def _clean(val: Any) -> Optional[str]:
    """Return a stripped non-'unknown' string, else None."""
    if isinstance(val, str):
        s = val.strip()
        if s and s.lower() != UNKNOWN:
            return s
    return None


def _str_list(val: Any) -> List[str]:
    if not isinstance(val, (list, tuple)):
        return []
    out: List[str] = []
    for v in val:
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    return out


def _int_list(val: Any) -> List[int]:
    if not isinstance(val, (list, tuple)):
        return []
    out: List[int] = []
    for v in val:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    # De-dup, preserve sorted order (matches deploy_info.prs_in_range).
    return sorted(set(out))


def _compose_message(state: Dict[str, Any], short: Optional[str],
                     previous_sha: Optional[str], prs: List[int]) -> str:
    """Operator-facing one-liner.

    Mirrors ``deploy_info.compose_deploy_message``:
        'Deployed <sha> at <time>; includes #A, #B'   (when PRs known)
        'Deployed <sha> at <time>; changes since <prev>'  (PRs unknown, prev known)
    """
    label = short or _clean(state.get("commit_sha")) or UNKNOWN
    when = state.get("deployed_at") or ""
    msg = "Deployed " + str(label)
    if when:
        msg += " at " + str(when)
    if prs:
        pr_str = ", ".join("#" + str(n) for n in prs[:20])
        more = "" if len(prs) <= 20 else (" (+%d more)" % (len(prs) - 20))
        msg += "; includes " + pr_str + more
    elif previous_sha:
        msg += "; changes since " + str(previous_sha)[:_SHORT_LEN]
    return msg


def _build_rationale(is_new_sha: bool, should_announce: bool,
                     already_announced: bool, previous_sha: Optional[str],
                     short: str, prs: List[int]) -> str:
    if should_announce:
        pr_clause = (" carrying %d merged PR(s)" % len(prs)) if prs else ""
        return ("New build %s is live%s and differs from the previously recorded "
                "deploy (%s); stamp the deploy event and announce it to the operator."
                % (short, pr_clause, str(previous_sha)[:_SHORT_LEN]))
    if is_new_sha and already_announced:
        return ("Build %s is new but has already been announced; stamp the deploy "
                "event only (dedup the operator alert)." % short)
    # No previous_sha → first-ever recorded deploy.
    return ("Build %s is the first recorded deploy (no prior history); stamp the "
            "deploy event without an operator announcement." % short)


def _source_confidence(source: str) -> float:
    return _SOURCE_CONFIDENCE.get(source, 0.40)


def _compute_confidence(source: str, is_new_sha: bool,
                        previous_sha: Optional[str]) -> float:
    """Confidence reflects trust in the deploy identity + clarity of the call.

    - Driven mostly by the resolution source (build_stamp > railway_env > git).
    - Slightly reduced for the first-ever deploy, where 'is this new?' is
      genuinely ambiguous (no prior history to compare against).
    """
    base = _source_confidence(source)
    if previous_sha is None:
        # First-ever deploy: the stamp decision is clear but the new-vs-not
        # judgement has no anchor. Trim a little.
        base *= 0.9
    return round(max(0.1, min(1.0, base)), 2)


# ---------------------------------------------------------------------------
# CLI adapter — stdin JSON in, stdout JSON out. Not part of the pure contract;
# a convenience so the orchestrator can shell out: `python organ.py < in.json`.
# ---------------------------------------------------------------------------

def _read_input() -> Dict[str, Any]:
    """Read ``{state, context}`` JSON from stdin, falling back to $ORGAN_INPUT."""
    text = sys.stdin.read()
    if not text.strip():
        text = os.getenv("ORGAN_INPUT", "{}")
    data = json.loads(text)
    return data if isinstance(data, dict) else {}


def main() -> int:
    try:
        data = _read_input()
        result = decide(data.get("state") or {}, data.get("context") or {})
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    except Exception as exc:  # fail-safe — the CLI must never crash silently.
        json.dump({
            "output": {"action": "skip", "should_stamp": False,
                       "should_announce": False},
            "rationale": "CLI fatal error: %s" % exc,
            "self_metric": {"confidence": 0.0, "error": str(exc)},
        }, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
