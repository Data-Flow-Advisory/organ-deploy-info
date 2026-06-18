"""Test suite for the deploy-info decision organ.

Verifies the pure-function contract: deterministic, no side effects,
handles empty state, returns the required {output, rationale, self_metric}
shape with a confidence in [0, 1].
"""
import os
import unittest

from organ import decide


def _build(sha="a" * 40, short="aaaaaaa", source="build_stamp",
           deployed_at="2026-06-10T12:00:00", branch="main"):
    return {
        "commit_sha": sha,
        "commit_sha_short": short,
        "branch": branch,
        "deployment_id": "dep-123",
        "environment": "production",
        "build_time": "2026-06-10T11:30:00",
        "deployed_at": deployed_at,
        "source": source,
    }


class TestSignatureAndShape(unittest.TestCase):
    def test_returns_three_top_level_keys(self):
        result = decide(_build(), {})
        self.assertIn("output", result)
        self.assertIn("rationale", result)
        self.assertIn("self_metric", result)
        self.assertIsInstance(result["output"], dict)
        self.assertIsInstance(result["rationale"], str)
        self.assertIsInstance(result["self_metric"], dict)

    def test_self_metric_confidence_in_range(self):
        result = decide(_build(), {})
        conf = result["self_metric"]["confidence"]
        self.assertIsInstance(conf, (int, float))
        self.assertGreaterEqual(conf, 0.0)
        self.assertLessEqual(conf, 1.0)

    def test_output_required_fields(self):
        out = decide(_build(), {})["output"]
        for field in ("action", "should_stamp", "should_announce",
                      "is_new_sha", "commit_sha", "commit_sha_short",
                      "previous_sha", "prs", "message"):
            self.assertIn(field, out, "missing output field: %s" % field)
        self.assertIn(out["action"], ("announce", "stamp_only", "skip"))


class TestEmptyState(unittest.TestCase):
    def test_empty_state_skips(self):
        result = decide({}, {})
        self.assertEqual(result["output"]["action"], "skip")
        self.assertFalse(result["output"]["should_stamp"])
        self.assertFalse(result["output"]["should_announce"])
        self.assertGreaterEqual(result["self_metric"]["confidence"], 0.1)
        self.assertLessEqual(result["self_metric"]["confidence"], 0.5)

    def test_empty_state_does_not_crash(self):
        try:
            self.assertIsInstance(decide({}, {}), dict)
            self.assertIsInstance(decide({}, {"previous_sha": None}), dict)
        except Exception:
            self.fail("decide() raised on empty / sparse input")


class TestUnknownSha(unittest.TestCase):
    def test_unknown_sha_skips(self):
        for bad in ("unknown", "UNKNOWN", "", "   ", None):
            result = decide(_build(sha=bad, short=bad), {})
            self.assertEqual(result["output"]["action"], "skip", repr(bad))
            self.assertFalse(result["output"]["should_stamp"])
            self.assertFalse(result["output"]["should_announce"])

    def test_unknown_sha_low_confidence(self):
        result = decide(_build(sha="unknown", short="unknown"), {})
        self.assertLessEqual(result["self_metric"]["confidence"], 0.3)


class TestSameShaReboot(unittest.TestCase):
    def test_same_sha_as_previous_skips(self):
        sha = "b" * 40
        result = decide(_build(sha=sha, short="bbbbbbb"),
                        {"previous_sha": sha})
        self.assertEqual(result["output"]["action"], "skip")
        self.assertFalse(result["output"]["should_stamp"])
        self.assertFalse(result["output"]["should_announce"])

    def test_same_sha_keeps_short(self):
        sha = "b" * 40
        result = decide(_build(sha=sha, short="bbbbbbb"),
                        {"previous_sha": sha})
        self.assertEqual(result["output"]["commit_sha_short"], "bbbbbbb")


class TestFirstEverDeploy(unittest.TestCase):
    def test_no_previous_sha_stamps_only(self):
        result = decide(_build(), {})  # no previous_sha
        out = result["output"]
        self.assertEqual(out["action"], "stamp_only")
        self.assertTrue(out["should_stamp"])
        self.assertFalse(out["should_announce"])
        self.assertFalse(out["is_new_sha"])

    def test_first_deploy_confidence_trimmed(self):
        first = decide(_build(), {})
        redeploy = decide(_build(), {"previous_sha": "c" * 40})
        self.assertLess(first["self_metric"]["confidence"],
                        redeploy["self_metric"]["confidence"])


class TestRedeployAnnounces(unittest.TestCase):
    def test_new_sha_announces(self):
        result = decide(_build(sha="d" * 40, short="ddddddd"),
                        {"previous_sha": "e" * 40})
        out = result["output"]
        self.assertEqual(out["action"], "announce")
        self.assertTrue(out["should_stamp"])
        self.assertTrue(out["should_announce"])
        self.assertTrue(out["is_new_sha"])

    def test_already_announced_stamps_only(self):
        sha = "d" * 40
        result = decide(_build(sha=sha, short="ddddddd"),
                        {"previous_sha": "e" * 40, "announced_shas": [sha]})
        out = result["output"]
        self.assertEqual(out["action"], "stamp_only")
        self.assertTrue(out["should_stamp"])
        self.assertFalse(out["should_announce"])
        self.assertTrue(out["is_new_sha"])

    def test_message_includes_prs(self):
        result = decide(_build(sha="d" * 40, short="ddddddd"),
                        {"previous_sha": "e" * 40, "prs": [101, 99, 99, 250]})
        msg = result["output"]["message"]
        self.assertIn("Deployed ddddddd", msg)
        self.assertIn("#99", msg)
        self.assertIn("#101", msg)
        self.assertIn("#250", msg)
        # dedup + sorted
        self.assertEqual(result["output"]["prs"], [99, 101, 250])

    def test_message_changes_since_when_no_prs(self):
        result = decide(_build(sha="d" * 40, short="ddddddd"),
                        {"previous_sha": "e" * 40})
        msg = result["output"]["message"]
        self.assertIn("changes since", msg)
        self.assertIn("eeeeeee", msg)

    def test_many_prs_truncated_to_20(self):
        prs = list(range(1, 31))
        result = decide(_build(sha="d" * 40, short="ddddddd"),
                        {"previous_sha": "e" * 40, "prs": prs})
        self.assertIn("(+10 more)", result["output"]["message"])


class TestSourceConfidence(unittest.TestCase):
    def test_build_stamp_beats_git(self):
        ctx = {"previous_sha": "f" * 40}
        bs = decide(_build(source="build_stamp"), ctx)
        gt = decide(_build(source="git"), ctx)
        self.assertGreater(bs["self_metric"]["confidence"],
                           gt["self_metric"]["confidence"])

    def test_railway_between_stamp_and_git(self):
        ctx = {"previous_sha": "f" * 40}
        bs = decide(_build(source="build_stamp"), ctx)["self_metric"]["confidence"]
        rw = decide(_build(source="railway_env"), ctx)["self_metric"]["confidence"]
        gt = decide(_build(source="git"), ctx)["self_metric"]["confidence"]
        self.assertGreaterEqual(bs, rw)
        self.assertGreaterEqual(rw, gt)

    def test_unknown_source_floors(self):
        result = decide(_build(source="bogus"), {"previous_sha": "f" * 40})
        self.assertGreaterEqual(result["self_metric"]["confidence"], 0.1)


class TestDeterminism(unittest.TestCase):
    def test_same_input_same_output(self):
        state = _build(sha="d" * 40, short="ddddddd")
        ctx = {"previous_sha": "e" * 40, "prs": [5, 2, 9]}
        r1 = decide(state, ctx)
        r2 = decide(state, ctx)
        self.assertEqual(r1, r2)

    def test_input_not_mutated(self):
        state = _build()
        ctx = {"previous_sha": "e" * 40, "prs": [3, 1, 2], "announced_shas": ["x"]}
        before_state = dict(state)
        before_prs = list(ctx["prs"])
        decide(state, ctx)
        self.assertEqual(state, before_state)
        self.assertEqual(ctx["prs"], before_prs)


class TestRobustInputs(unittest.TestCase):
    def test_prs_non_list_ignored(self):
        result = decide(_build(sha="d" * 40, short="ddddddd"),
                        {"previous_sha": "e" * 40, "prs": "not-a-list"})
        self.assertEqual(result["output"]["prs"], [])

    def test_announced_shas_non_list_ignored(self):
        sha = "d" * 40
        result = decide(_build(sha=sha, short="ddddddd"),
                        {"previous_sha": "e" * 40, "announced_shas": 42})
        # Treated as no dedup list → still announces.
        self.assertTrue(result["output"]["should_announce"])

    def test_short_derived_when_absent(self):
        sha = "0123456789abcdef" * 2 + "01234567"
        result = decide({"commit_sha": sha, "source": "git"}, {})
        self.assertEqual(result["output"]["commit_sha_short"], sha[:7])


class TestCliAdapter(unittest.TestCase):
    """The stdin→stdout CLI adapter for orchestrator shell-out."""

    def _run_cli(self, payload):
        import json
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "organ.py"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )
        return proc.returncode, json.loads(proc.stdout)

    def test_cli_round_trips_a_sample_shape(self):
        rc, result = self._run_cli({
            "state": _build(sha="d" * 40, short="ddddddd"),
            "context": {"previous_sha": "e" * 40, "prs": [2116, 2107]},
        })
        self.assertEqual(rc, 0)
        self.assertEqual(set(result), {"output", "rationale", "self_metric"})
        self.assertEqual(result["output"]["action"], "announce")
        self.assertEqual(result["output"]["prs"], [2107, 2116])

    def test_cli_empty_stdin_is_fail_safe(self):
        rc, result = self._run_cli({})
        self.assertEqual(rc, 0)
        self.assertIn("output", result)
        self.assertLessEqual(result["self_metric"]["confidence"], 1.0)


class TestPortsManifest(unittest.TestCase):
    """The typed-ports manifest (the Lego stud) and its vocabulary binding.

    Mirrors check_ports.py so the contract is also enforced under pytest.
    """

    @classmethod
    def setUpClass(cls):
        import json
        from pathlib import Path

        here = Path(__file__).parent
        with open(here / "ports.json") as f:
            cls.ports = json.load(f)
        with open(here / "types.json") as f:
            cls.vocab = json.load(f)["types"]

    def test_ports_json_shape(self):
        for side in ("inputs", "outputs"):
            self.assertIn(side, self.ports)
            self.assertIsInstance(self.ports[side], list)
            self.assertTrue(self.ports[side], "%s is empty" % side)
        for p in self.ports["inputs"]:
            self.assertIn("name", p)
            self.assertIn("type", p)
            self.assertIsInstance(p["required"], bool)
        for p in self.ports["outputs"]:
            self.assertIn("name", p)
            self.assertIn("type", p)

    def test_every_port_type_in_vocabulary(self):
        for side in ("inputs", "outputs"):
            for p in self.ports[side]:
                self.assertIn(p["type"], self.vocab,
                              "type %s not in vocabulary" % p["type"])
                self.assertIsInstance(self.vocab[p["type"]].get("schema"), dict)

    def _type_fields(self, side):
        fields = set()
        for p in self.ports[side]:
            fields |= set(self.vocab[p["type"]]["schema"].keys())
        return fields

    def test_decide_reads_only_declared_input_fields(self):
        import ast
        from pathlib import Path

        src = (Path(__file__).parent / "organ.py").read_text()
        tree = ast.parse(src)
        read = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) \
                    and node.value.id == "state":
                sl = node.slice
                if isinstance(sl, ast.Index):  # py3.8
                    sl = sl.value
                if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                    read.add(sl.value)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "get" \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id == "state" and node.args:
                a0 = node.args[0]
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                    read.add(a0.value)
        self.assertTrue(read, "decide reads no literal state keys")
        self.assertTrue(read.issubset(self._type_fields("inputs")),
                        "decide reads state keys not declared by an input type: %s"
                        % sorted(read - self._type_fields("inputs")))

    def test_decide_writes_exactly_declared_output_fields(self):
        import json
        from pathlib import Path

        here = Path(__file__).parent
        written = set()
        cases = []
        for sample in sorted((here / "samples").glob("*.json")):
            with open(sample) as f:
                data = json.load(f)
            cases.append((data.get("state", {}), data.get("context", {})))
        cases.append(({}, {}))
        cases.append(({"commit_sha": "unknown"}, {}))
        for state, context in cases:
            written |= set(decide(state, context)["output"].keys())
        self.assertEqual(written, self._type_fields("outputs"))


if __name__ == "__main__":
    unittest.main()
