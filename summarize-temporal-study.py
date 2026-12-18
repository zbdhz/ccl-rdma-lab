#!/usr/bin/env python3
"""Validate the time-signal experiment and compute matched effects."""
import argparse
import csv
from collections import defaultdict
import hashlib
from itertools import product
import json
from pathlib import Path
import re
import runpy
from statistics import mean, stdev

from rdma_metrics import SIGNAL_MODES

LAB = Path(__file__).resolve().parent
shared = runpy.run_path(str(LAB / "summarize-fixed-ablation.py"))
read_batches, require, write = (shared[k] for k in ("read_batches", "require", "write"))
SCENARIOS = runpy.run_path(str(LAB / "run-temporal-study.py"))["SCENARIOS"]
COUNTERS = ("opportunities", "triples", "three_ce", "spaced", "both")


def read_plan(logs, modes=SIGNAL_MODES):
    plan = json.loads((logs / "plan.json").read_text())
    inputs = {}
    expected = set(product(plan["strides"], plan["scenarios"], plan["seeds"]))
    for k in plan["strides"]:
        for r in read_batches(logs / str(k), modes):
            sc, seed = r["scenario"], r["seed"]
            if r["size_mib"] == 16 and r["mode"] == modes[0]:
                expected.remove((k, sc, seed))
            run = LAB / r["run_dir"]
            text = (run / "run.log").read_text()
            require(re.findall(r"\[ecn-sampling\] stride=(\d+)", text) == [str(k)], run)
            rows = re.findall(r"\[ecn-temporal\] opportunities=(\d+) triples=(\d+) "
                              r"three_ce=(\d+) spaced=(\d+) both=(\d+)", text)
            require(len(rows) == 1, f"Missing temporal diagnostics in {run}")
            r.update(stride=k, **dict(zip(COUNTERS, map(int, rows[0]))))
            pulse = re.findall(r"\[ecn-pulse\] ns=(\d+) src=(\d+) dst=(\d+) bps=(\d+)", text)
            events = []
            if sc.startswith("pulse"):
                for leaf in range(20, 24):
                    events.append((32000, leaf, 25, 25_000_000_000))
                    events.append(((32 + int(sc[5:])) * 1000, leaf, 25, 200_000_000_000))
            require(sorted(tuple(map(int, p)) for p in pulse) == sorted(events), f"Pulse mismatch in {run}")
            files = ["SimAI.conf", "topology.txt", "allreduce.txt" if sc == "ring" else "alltoall.txt"]
            if sc in shared["HOT"]:
                files.append("background.txt")
            digest = hashlib.sha256()
            for filename in files:
                digest.update((run / filename).read_bytes())
            key = "clean" if sc.startswith("pulse") else sc
            r["input_sha256"] = digest.hexdigest()
            require(inputs.setdefault(key, r["input_sha256"]) == r["input_sha256"], f"Input mismatch {run}")
            yield r
    require(not expected, f"Missing runs {expected}")


def validate(r):
    sc, size, mode, k = r["scenario"], int(r["size_mib"]), r["mode"], int(r["stride"])
    require(sc in SCENARIOS and mode in SIGNAL_MODES and k in (1, 2, 4), "Invalid experiment key")
    require(size == 16 or (sc == "ring" and size == 4), "Invalid message size")
    a, t, c, s, b = (int(r[f]) for f in COUNTERS)
    require(0 <= b <= min(c, s) and c + s - b <= t <= a and (k > 1 or t == a),
            "Inconsistent temporal observations")
    expected = dict(zip(SIGNAL_MODES, (0, c, s, b)))
    require(int(r["run_strong_cuts"]) == expected[mode] and a <= int(r["run_weights"]),
            "Wrong strong-cut count")
    if sc in shared["HOT"]:
        require(int(r["bg_qps"]) == 128 and int(r["bg_payload_bytes"]) ==
                (256000000 if sc == "fixed" else 128000000), "Incomplete background")
    return sc, size, k, mode, int(r["seed"])


def aggregate(rows):
    require(rows and len({r["sha256"] for r in rows}) == 1, "Missing runs or mixed binaries")
    groups = defaultdict(dict)
    controls, inputs = {}, {}
    for r in rows:
        sc, size, k, mode, seed = validate(r)
        key = "clean" if sc.startswith("pulse") else sc
        require(inputs.setdefault(key, r["input_sha256"]) == r["input_sha256"], "Unmatched inputs")
        group = groups[sc, size, k, mode]
        require(seed not in group, "Duplicate run")
        group[seed] = r
        if mode == "ecn-gated-25":
            # Stride must not change the trajectory of the spatial control.
            signature = (r["fct_sha256"], float(r["primary_us"]), int(r["opportunities"]))
            require(controls.setdefault((sc, size, seed), signature) == signature,
                    f"Spatial control changed with stride for {sc}/{seed}")
    seeds = {int(r["seed"]) for r in rows}
    for sc in SCENARIOS:
        if not any(r["scenario"] == sc for r in rows):
            continue
        for size, k, mode in product((4, 16) if sc == "ring" else (16,),
                                     sorted({int(r["stride"]) for r in rows}), SIGNAL_MODES):
            group = groups[sc, size, k, mode]
            require(set(group) == seeds, f"Missing paired runs {sc}/{k}/{mode}/{size}")
            times = [float(group[i]["primary_us"]) for i in sorted(seeds)]
            out = dict(scenario=sc, size_mib=size, stride=k, mode=mode, seeds=len(seeds),
                       mean_us=round(mean(times), 3), sd_us=round(stdev(times), 3) if len(times) > 1 else "")
            for key in ("rank0_us", "run_extra_pct", "cross_p99_us", "run_weights", "run_strong_cuts",
                        "bg_p99_fct_us", "bg_sample_goodput_gbps", *COUNTERS):
                if group[min(seeds)].get(key) not in ("", None):
                    out[key] = round(mean(float(r[key]) for r in group.values()), 3)
            for label, baseline in zip(("gated", "persist", "span"), SIGNAL_MODES):
                base = groups[sc, size, k, baseline]
                require(set(base) == seeds, "Unmatched control")
                ref = [float(base[i]["primary_us"]) for i in sorted(seeds)]
                out[f"gain_vs_{label}_pct"] = round(100 * (1 - mean(times) / mean(ref)), 3)
                out[f"wins_vs_{label}"] = sum(v < b for v, b in zip(times, ref))
            yield out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--logs", type=Path)
    source.add_argument("--runs", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    if args.logs:
        rows = list(read_plan(args.logs))
    else:
        with args.runs.open(newline="") as f:
            rows = list(csv.DictReader(f))
    means = list(aggregate(rows))
    args.out.mkdir(exist_ok=True, parents=True)
    if args.logs:
        write(args.out / "temporal-runs.csv", rows)
    write(args.out / "temporal-means.csv", means)


if __name__ == "__main__":
    main()
