"""Aggregate shared fixture setups and compare two recorded pytest runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def key_of(group):
    return tuple(
        group[k] for k in ("name", "definition", "scope", "owner", "param_index")
    )


def build_report(
    workers,
    *,
    incomplete=(),
    distribution="no",
    exitstatus=0,
    collected=0,
    session_ns=None,
):
    groups = {}
    for worker, entries in sorted(workers.items()):
        for entry in entries:
            key = tuple(entry["key"])
            name, definition, scope, owner, param = key
            if key not in groups:
                groups[key] = {
                    "name": name,
                    "definition": definition,
                    "scope": scope,
                    "owner": owner,
                    "param_index": param,
                    "workers": {},
                }
            groups[key]["workers"][worker] = {
                field: entry[field]
                for field in ("calls", "setup_ns", "failed", "skipped")
            }
    for group in groups.values():
        instances = group["workers"]
        group["worker_count"] = len(instances)
        group["extra_workers"] = len(instances) - 1
        for field in ("calls", "setup_ns", "failed", "skipped"):
            group[field] = sum(v[field] for v in instances.values())
        group["local_repeats"] = group["calls"] - len(instances)
    ordered = sorted(
        groups.values(),
        key=lambda g: (not g["extra_workers"], -g["setup_ns"], str(key_of(g))),
    )
    return {
        "schema": 1,
        "distribution": distribution,
        "workers": sorted(workers),
        "incomplete_workers": sorted(incomplete),
        "pytest_exit": exitstatus,
        "collected": collected,
        "session_ns": session_ns,
        "groups": ordered,
        "totals": {
            field: sum(row[field] for row in ordered)
            for field in (
                "extra_workers",
                "local_repeats",
                "calls",
                "setup_ns",
                "failed",
                "skipped",
            )
        },
    }


def clean(s):
    return json.dumps(s, ensure_ascii=True)[1:-1]


def label(g):
    param = "" if g["param_index"] is None else f"[{g['param_index']}]"
    return clean(f"{g['name']}{param} @ {g['owner']} ({g['definition']})")


def ms(ns):
    return f"{ns / 1e6:.1f}"


def lines(r, limit=10):
    counts = r["totals"]
    if r["incomplete_workers"]:
        yield "PARTIAL REPORT. Missing or interrupted workers: " + clean(
            ", ".join(r["incomplete_workers"])
        )
    yield (
        f"Reporting workers: {len(r['workers'])} | Shared setups: {counts['calls']} | "
        f"Extra worker starts: {counts['extra_workers']} | Same-worker repeats: {counts['local_repeats']}"
    )
    if r["session_ns"] is not None:
        yield f"Session elapsed: {ms(r['session_ns'])} ms | Shared setup work: {ms(counts['setup_ns'])} ms"
    if not r["groups"]:
        yield "No shared fixture setups recorded."
        return
    yield "  setup ms   scope     calls by worker     fixture @ scope owner (definition)"
    for g in r["groups"][:limit]:
        workers = " ".join(f"{clean(w)}:{v['calls']}" for w, v in g["workers"].items())
        status = ""
        if g["failed"] or g["skipped"]:
            status = f" [{g['failed']} failed, {g['skipped']} skipped]"
        yield f"{ms(g['setup_ns']):>10}   {clean(g['scope']):<9} {workers:<19} {label(g)}{status}"
    if len(r["groups"]) > limit:
        yield f"Showing {limit} of {len(r['groups'])} groups. Use --fanout-json for all groups."
    if any(
        g["scope"] in ("module", "class") and g["extra_workers"] for g in r["groups"]
    ):
        yield (
            "Try a second run with --dist=loadfile and compare reports."
            if r["distribution"] != "loadfile"
            else "Check whether fixture owners span files or worker restarts."
        )
    yield "Setup ms is summed worker work. Extra starts can be intentional."


def read(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("expected fixture-fanout schema 1")
    if data["incomplete_workers"] or data["pytest_exit"]:
        raise ValueError("compare successful runs with all workers reporting")
    if not isinstance(data["groups"], list):
        raise TypeError("invalid groups")
    seen = set()
    for row in data["groups"]:
        key = key_of(row)
        if key in seen or not all(isinstance(s, str) for s in key[:4]):
            raise ValueError("duplicate or invalid fixture identity")
        seen.add(key)
        numbers = [
            row[field]
            for field in ("calls", "extra_workers", "worker_count", "setup_ns")
        ]
        if not all(type(v) is int and v >= 0 for v in numbers):
            raise ValueError("invalid setup metrics")
        if (
            row["worker_count"] != row["extra_workers"] + 1
            or row["calls"] < row["worker_count"]
        ):
            raise ValueError("inconsistent worker counts")
    return data


def comparison(a, b):
    left = {key_of(g): g for g in a["groups"]}
    right = {key_of(g): g for g in b["groups"]}
    common = left.keys() & right.keys()
    if not common:
        raise ValueError("the two reports have no shared fixture groups")
    yield (
        f"{clean(a['distribution'])} ({len(a['workers'])} workers) -> "
        f"{clean(b['distribution'])} ({len(b['workers'])} workers)"
    )
    yield f"{len(common)} matched groups | {len(left) - len(common)} only before | {len(right) - len(common)} only after"
    if a["collected"] != b["collected"]:
        yield "WARNING: different collected test counts. Check the test selection."
    if a.get("session_ns") is not None and b.get("session_ns") is not None:
        yield f"Session elapsed (ms): {ms(a['session_ns'])} -> {ms(b['session_ns'])}"
    yield "  workers   calls       setup ms (sum)   fixture @ scope owner (definition)"
    totals = [0, 0]
    for k in sorted(
        common,
        key=lambda k: (
            -abs(left[k]["extra_workers"] - right[k]["extra_workers"]),
            -left[k]["setup_ns"],
            str(k),
        ),
    ):
        x, y = left[k], right[k]
        totals[0] += x["extra_workers"]
        totals[1] += y["extra_workers"]
        workers = f"{x['worker_count']}->{y['worker_count']}"
        calls = f"{x['calls']}->{y['calls']}"
        timing = f"{ms(x['setup_ns'])}->{ms(y['setup_ns'])}"
        yield f"  {workers:<9} {calls:<11} {timing:<16} {label(x)}"
    yield f"Extra worker starts across matched groups: {totals[0]} -> {totals[1]}"
    yield "Setup work can overlap. Check session elapsed time across multiple runs."


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args(argv)
    try:
        output = "\n".join(comparison(read(args.before), read(args.after)))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
    ) as exc:
        print("fixture-fanout: " + ascii(str(exc)), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
