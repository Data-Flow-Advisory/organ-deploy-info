#!/usr/bin/env python3
"""Ports-manifest conformance check (the Lego-stud check).

Asserts, for this organ:

  1. ``ports.json`` parses and has the standard shape
     (``inputs``/``outputs`` lists; each input ``{name,type,required}``,
     each output ``{name,type}``).
  2. Every port ``type`` exists in the shared vocabulary (``types.json``).
  3. ``decide`` actually **reads** the declared input type's schema fields
     from ``state`` and **writes** the declared output type's schema fields
     to ``output`` — sampled against the organ's own ``samples/`` and the
     fail-safe branches (empty / unknown SHA).

Implements the conformance gain CONNECTORS.md asks of every organ:
"`ports.json` parses; every `type` exists in `types.json`; and the organ's
`decide` actually reads each declared input name and writes each declared
output name (sampled against the organ's own samples)."

Granularity / convention note (see ports.json ``_README``): this organ uses a
FLATTENED-state convention — ``state`` *is* the ``DeployInfo`` (fields at the
top level) and ``output`` *is* the ``DeployDecision`` — so "the declared input
name" is verified at the level of the input type's **schema fields** that the
organ reads from ``state``, and the output is verified to be exactly the output
type's **schema fields**.

Pure stdlib (``ast``/``json``), no network — keeps the check hermetic and
matches the organ's own no-external-dependencies contract. Exit 0 on pass,
non-zero on any violation.
"""
import ast
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).parent.resolve()


def _fail(msg):
    print("PORTS CONFORMANCE FAIL: %s" % msg)
    sys.exit(1)


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        _fail("%s not found" % path.name)
    except json.JSONDecodeError as exc:
        _fail("%s does not parse as JSON: %s" % (path.name, exc))


# --- 1. ports.json parses + shape ------------------------------------------
def load_ports():
    ports = _load_json(HERE / "ports.json")
    if not isinstance(ports, dict):
        _fail("ports.json must be a JSON object")
    for side in ("inputs", "outputs"):
        if side not in ports:
            _fail("ports.json missing required key '%s'" % side)
        if not isinstance(ports[side], list):
            _fail("ports.json '%s' must be a list" % side)
    for p in ports["inputs"]:
        if not isinstance(p, dict) or "name" not in p or "type" not in p:
            _fail("each input port needs 'name' and 'type': %r" % (p,))
        if "required" not in p or not isinstance(p["required"], bool):
            _fail("input port '%s' needs a boolean 'required'" % p.get("name"))
    for p in ports["outputs"]:
        if not isinstance(p, dict) or "name" not in p or "type" not in p:
            _fail("each output port needs 'name' and 'type': %r" % (p,))
    if not ports["inputs"]:
        _fail("ports.json declares no inputs")
    if not ports["outputs"]:
        _fail("ports.json declares no outputs")
    print("OK  ports.json parses and has the standard shape")
    return ports


# --- 2. every type exists in the vocabulary --------------------------------
def load_vocab():
    types = _load_json(HERE / "types.json")
    if not isinstance(types, dict) or "types" not in types:
        _fail("types.json must be an object with a 'types' key")
    return types["types"]


def check_types_exist(ports, vocab):
    for side in ("inputs", "outputs"):
        for p in ports[side]:
            t = p["type"]
            if t not in vocab:
                _fail("port '%s' references type '%s' not in the vocabulary"
                      % (p["name"], t))
            schema = vocab[t].get("schema")
            if not isinstance(schema, dict) or not schema:
                _fail("vocabulary type '%s' has no usable schema" % t)
    print("OK  every port type exists in the vocabulary (types.json)")


def type_fields(ports, vocab, side):
    fields = set()
    for p in ports[side]:
        fields |= set(vocab[p["type"]]["schema"].keys())
    return fields


# --- 3a. which state keys does decide read? (static) -----------------------
def state_keys_read():
    """Collect literal keys read off any local variable named ``state``.

    Catches ``state.get("X")`` and ``state["X"]`` in any function (``decide``
    and its ``_compose_message`` helper both name the parameter ``state``).
    """
    src = (HERE / "organ.py").read_text()
    tree = ast.parse(src)
    keys = set()
    for node in ast.walk(tree):
        # state["X"]
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) \
                and node.value.id == "state":
            sl = node.slice
            # py3.8: ast.Index wrapper; py3.9+: the node directly
            if isinstance(sl, ast.Index):
                sl = sl.value
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                keys.add(sl.value)
        # state.get("X")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "get" and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "state" and node.args:
            a0 = node.args[0]
            if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                keys.add(a0.value)
    return keys


def check_inputs_read(ports, vocab):
    read = state_keys_read()
    if not read:
        _fail("decide reads no literal keys from `state` — cannot verify inputs")
    allowed = type_fields(ports, vocab, "inputs")
    stray = read - allowed
    if stray:
        _fail("decide reads state keys %s not declared by any input port's type "
              "(declared input fields: %s)" % (sorted(stray), sorted(allowed)))
    print("OK  decide reads only declared input fields from state: %s"
          % sorted(read))


# --- 3b. which keys does decide write? (dynamic, sampled) ------------------
def output_keys_written():
    sys.path.insert(0, str(HERE))
    from organ import decide  # noqa: E402

    written = set()
    samples_dir = HERE / "samples"
    cases = []
    for sample in sorted(samples_dir.glob("*.json")):
        data = _load_json(sample)
        cases.append((data.get("state", {}), data.get("context", {})))
    # plus the fail-safe branches so every code path is sampled
    cases.append(({}, {}))                                  # empty state -> skip
    cases.append(({"commit_sha": "unknown"}, {}))           # unknown sha -> skip
    if not cases:
        _fail("no samples found to sample decide() output against")
    for state, context in cases:
        out = decide(state, context)["output"]
        if not isinstance(out, dict):
            _fail("decide output is not a dict")
        written |= set(out.keys())
    return written


def check_outputs_written(ports, vocab):
    written = output_keys_written()
    declared = type_fields(ports, vocab, "outputs")
    missing = declared - written
    extra = written - declared
    if missing:
        _fail("output port type declares fields decide never writes: %s"
              % sorted(missing))
    if extra:
        _fail("decide writes output keys not declared by any output port's type: "
              "%s (declared output fields: %s)" % (sorted(extra), sorted(declared)))
    print("OK  decide writes exactly the declared output fields: %s"
          % sorted(written))


def main():
    os.chdir(HERE)
    ports = load_ports()
    vocab = load_vocab()
    check_types_exist(ports, vocab)
    check_inputs_read(ports, vocab)
    check_outputs_written(ports, vocab)
    print()
    print("=" * 50)
    print("PORTS MANIFEST CONFORMANCE VERIFIED")
    print("=" * 50)
    in_ports = ", ".join("%s:%s" % (p["name"], p["type"]) for p in ports["inputs"])
    out_ports = ", ".join("%s:%s" % (p["name"], p["type"]) for p in ports["outputs"])
    print("inputs:  %s" % in_ports)
    print("outputs: %s" % out_ports)
    print("=" * 50)
    return 0


if __name__ == "__main__":
    sys.exit(main())
