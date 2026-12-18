#!/usr/bin/env python3
"""Audit per-QP verification decisions and summarize matched study runs."""
import argparse
from collections import defaultdict
import csv
from itertools import product
import json
from pathlib import Path
import re
import runpy
from statistics import mean, stdev

from rdma_metrics import TRIAL_MODES, VERIFICATION_MODES as MODES

LAB = Path(__file__).resolve().parent
study = runpy.run_path(str(LAB / "summarize-temporal-study.py"))
require, write = study["require"], study["write"]
SCENARIOS = (*study["SCENARIOS"], "tight")
COUNTERS = ("started", "delayed", "accepted", "enough")


def audit(text, row):
    mode, sc = row["mode"], row["scenario"]
    raw = re.findall(r"\[ecn-trials\] started=(\d+) delayed=(\d+) accepted=(\d+) enough=(\d+)", text)
    require(len(raw) == 1, "Missing trial counters")
    row.update(dict(zip(COUNTERS, map(int, raw[0]))))
    starts, upgrades, events = {}, set(), []
    for line in re.findall(r"\[ecn-verify\] ([^\n]+)", text):
        fields = line.split(",")
        (now, src, dst, sport, path, generation, sent, marked, start, accepted, strong,
         samples, marks) = map(int, fields[:13])
        before = float(fields[13])
        old, new = map(int, fields[14:])
        key = src, dst, sport, path, generation
        if start:
            require(key not in starts and old > new > 1 and not (accepted or strong or samples or marks)
                    and generation > sent and .2 <= before <= 1, "Invalid initial step")
            starts[key] = now, before, new
        elif strong:
            require(key in starts and key not in upgrades, "No matching initial step")
            t0, rate, initial = starts[key]
            require(mode in ("ecn-verify", "ecn-arrival") and marked and accepted and
                    (sent >= generation or mode == "ecn-arrival") and
                    64000 <= now - t0 <= 256000 and old == initial and new == 1 and
                    samples >= marks >= 2 and before == rate and marks / samples + 1e-12 >= before,
                    "Invalid escalation")
            upgrades.add(key)
            events.append(dict(scenario=sc, seed=row["seed"], mode=mode, src=src, dst=dst,
                               sport=sport, path=path, generation=generation, sent_generation=sent,
                               start_ns=t0, upgrade_ns=now, old_weight=old, samples=samples,
                               marks=marks, prior_rate=before))
    require(len(starts) == row["started"] and
            (mode not in TRIAL_MODES or len(upgrades) == row["run_strong_cuts"]), "Action totals differ")
    row["old_trigger"] = sum(e["sent_generation"] < e["generation"] for e in events)
    row["after_restore"] = (sum(e["upgrade_ns"] >= (32 + int(sc[5:])) * 1000 for e in events)
                            if sc.startswith("pulse") and mode in TRIAL_MODES else "")
    return events


def aggregate(rows):
    groups = defaultdict(dict)
    seeds = {int(r["seed"]) for r in rows}
    require(seeds and len({r["sha256"] for r in rows}) == 1, "Missing data or mixed binaries")
    inputs = {}
    for r in rows:
        sc, size, mode, seed = r["scenario"], int(r["size_mib"]), r["mode"], int(r["seed"])
        require(sc in SCENARIOS and size in ((4, 16) if sc == "ring" else (16,)) and
                mode in MODES and int(r["stride"]) == 1, "Unknown case")
        key = "clean" if sc.startswith("pulse") else sc
        require(inputs.setdefault(key, r["input_sha256"]) == r["input_sha256"], "Unequal inputs")
        group = groups[sc, size, mode]
        require(seed not in group, "Duplicate case")
        group[seed] = r
        starts, late, accepted, enough = (int(r[x]) for x in COUNTERS)
        strong, stale = int(r["run_strong_cuts"]), int(r["old_trigger"])
        require(0 <= strong <= int(r["run_weights"]) and 0 <= stale <= strong and
                (mode == "ecn-arrival" or not stale), "Invalid strong-cut counts")
        if mode in TRIAL_MODES:
            require(0 <= strong <= enough <= starts <= int(r["opportunities"]) and
                    accepted >= 2 * enough and late >= 0 and (mode != "ecn-hold" or not strong),
                    "Invalid trial counts")
            if sc.startswith("pulse"):
                require(0 <= int(r["after_restore"]) <= strong, "Invalid restore count")
        else:
            require(not (starts or late or accepted or enough) and
                    strong == {"ecn-duration": int(r["both"]), "ecn-span": int(r["spaced"]),
                               "ecn-gated-25": 0}[mode], "Control mismatch")
        if sc in study["shared"]["HOT"]:
            require(int(r["bg_qps"]) == 128 and int(r["bg_payload_bytes"]) ==
                    (256000000 if sc == "fixed" else 128000000), "Background incomplete")
    for sc in SCENARIOS:
        if not any(r["scenario"] == sc for r in rows):
            continue
        for size, mode in product((4, 16) if sc == "ring" else (16,), MODES):
            group = groups[sc, size, mode]
            require(set(group) == seeds, f"Missing {sc} {size} {mode}")
            times = [float(group[i]["primary_us"]) for i in sorted(seeds)]
            out = dict(scenario=sc, size_mib=size, mode=mode, seeds=len(seeds),
                       mean_us=round(mean(times), 3), sd_us=round(stdev(times), 3) if len(times) > 1 else "")
            for key in ("rank0_us", "cross_p99_us", "run_extra_pct", "run_gap_nacks",
                        "bg_p99_fct_us", "bg_sample_goodput_gbps", "run_strong_cuts", *COUNTERS,
                        "old_trigger", "after_restore"):
                if group[min(seeds)].get(key) not in (None, ""):
                    out[key] = round(mean(float(r[key]) for r in group.values()), 3)
            for label, base in zip(("gated", "duration", "span", "hold", "arrival"), MODES):
                ref = groups[sc, size, base]
                require(set(ref) == seeds, "Unmatched baseline")
                series = [float(ref[i]["primary_us"]) for i in sorted(seeds)]
                out[f"gain_vs_{label}_pct"] = round(100 * (1 - mean(times) / mean(series)), 3)
                out[f"wins_vs_{label}"] = sum(a < b for a, b in zip(times, series))
            yield out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--logs", type=Path)
    source.add_argument("--runs", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    if args.logs:
        plan = json.loads((args.logs / "plan.json").read_text())
        require(plan.get("verification") and plan["strides"] == [1], "Expected verification plan")
        rows, events = [], []
        for r in study["read_plan"](args.logs, MODES):
            actions = audit((LAB / r["run_dir"] / "run.log").read_text(), r)
            if r["size_mib"] == 16:
                events.extend(actions)
            rows.append(r)
    else:
        with args.runs.open(newline="") as f:
            rows = list(csv.DictReader(f))
    means = list(aggregate(rows))
    args.out.mkdir(exist_ok=True, parents=True)
    if args.logs:
        write(args.out / "verification-runs.csv", rows)
        write(args.out / "verification-upgrades.csv", events)
    write(args.out / "verification-means.csv", means)


if __name__ == "__main__":
    main()
