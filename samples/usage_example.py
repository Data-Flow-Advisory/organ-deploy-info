#!/usr/bin/env python3
"""Example usage of the deploy-info decision organ.

Loads each sample (a {state, context} pair) and prints the decision the organ
returns. Each sample exercises a different branch of the decision:

  - first_deploy.json        first-ever recorded build  → stamp_only
  - new_deploy_announce.json a genuine redeploy          → announce
  - reboot_same_sha.json     reboot of the current build → skip
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from organ import decide  # noqa: E402

SAMPLES = ["first_deploy.json", "new_deploy_announce.json", "reboot_same_sha.json"]


def print_decision(name: str, result: dict) -> None:
    out = result["output"]
    print("=" * 60)
    print(name)
    print("=" * 60)
    print("Action:          %s" % out["action"])
    print("should_stamp:    %s" % out["should_stamp"])
    print("should_announce: %s" % out["should_announce"])
    print("is_new_sha:      %s" % out["is_new_sha"])
    print("Confidence:      %.0f%%" % (result["self_metric"]["confidence"] * 100))
    if out["message"]:
        print("Message:         %s" % out["message"])
    print("Rationale:       %s" % result["rationale"])
    print()


def main() -> None:
    here = Path(__file__).parent
    for name in SAMPLES:
        with open(here / name) as f:
            sample = json.load(f)
        result = decide(sample.get("state", {}), sample.get("context", {}))
        print_decision(name, result)

    print("=" * 60)
    print("EXTRA: empty state (fail-safe)")
    print("=" * 60)
    print_decision("empty_state", decide({}, {}))


if __name__ == "__main__":
    main()
