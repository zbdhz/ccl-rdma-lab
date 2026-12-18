#!/usr/bin/env python3
"""Validate run-fixed-ablation.py batches, or recompute means from their saved rows."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
import re
from pathlib import Path
from statistics import mean, stdev

from rdma_metrics import (ABLATION_MODES, ABLATION_SCHEDULER, PERSISTENCE_MODES, TEMPORAL_MODES,
                          background_metrics, foreground_metrics)

LAB = Path(__file__).resolve().parent
SCENARIOS = ("fixed", "overlap", "repeat", "ring", "clean", "broad", "tight")
HOT = ("fixed", "overlap", "repeat")


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def read_batches(logs, modes):
    require((logs / "scheduler.txt").read_text().strip() == ABLATION_SCHEDULER,
            "Expected a paired run using scheduling by event count")
    for log in sorted(logs.glob("*.log")):
        scenario, seed = log.stem.rsplit("-", 1)
        lines = log.read_text().splitlines()
        require(lines and lines[0].startswith("Results: ") and lines[-1].startswith("Comparison: "),
                f"Incomplete log {log}")
        root = Path(lines[0].removeprefix("Results: "))
        summary = json.loads((root / "summary.json").read_text())
        require(summary["status"] == "PASS", root)
        files = ["SimAI.conf", "topology.txt", "allreduce.txt" if scenario == "ring" else "alltoall.txt"]
        if scenario in HOT:
            files.append("background.txt")
            require(bool(summary.get("same_uplink")) == (scenario == "repeat"), f"Wrong second uplink in {root}")
        for filename in files:
            contents = {(root / mode / filename).read_bytes() for mode in modes}
            require(len(contents) == 1, f"{filename} differs across modes in {root}")
        # Both 100% controls must follow precisely the unmodified DCQCN trajectory.
        fct_sha = {mode: hashlib.sha256((root / mode / "fct.txt").read_bytes()).hexdigest()
                   for mode in modes}
        for control in {"ecn-fixed-100", "ecn-gated-100"}.intersection(modes):
            require(fct_sha[control] == fct_sha["eecn-joint-lb"], f"Null control mismatch in {root}/{control}")
        for r in summary["cases"]:
            mode = r["mode"]
            run = root / mode
            require(r["seed"] == int(seed), f"Wrong seed in {run}")
            if scenario in HOT:
                bg = background_metrics(run, summary["background"], summary["bg_sample_us"])
                require(all(r[k] == v for k, v in bg.items()), f"Background mismatch in {run}")
            payload = (70 if scenario == "ring" else 192) * 1024**2
            log_text = (run / "run.log").read_text()
            fg = foreground_metrics(log_text, mode, payload)
            require(fg and all(r[k] == v for k, v in fg.items()), f"Foreground mismatch in {run}")
            if "ecn-persist" in modes or "ecn-verify" in modes:
                cuts = re.search(r"\[ecn-routing\] strong_cuts=(\d+)", log_text)
                require(cuts and (mode in TEMPORAL_MODES or int(cuts[1]) == 0),
                        f"Unexpected strong-cut counter in {run}")
                fg["run_strong_cuts"] = int(cuts[1])
            yield dict(scenario=scenario, size_mib=r.get("message_mib", 16), mode=mode, seed=r["seed"],
                       primary_us=r["allreduce_us" if scenario == "ring" else "foreground_qp_span_us"],
                       rank0_us=r["allreduce_us" if scenario == "ring" else "alltoall_us"],
                       cross_p99_us=r["inter_server_p99_fct_us" if scenario == "ring" else "cross_p99_fct_us"],
                       run_extra_pct=100 * r["run_cross_extra_bytes"] / payload,
                       run_reordered=r.get("run_reordered_packets", r.get("reordered_packets")),
                       run_gap_nacks=r.get("run_gap_nacks", r.get("gap_nacks")),
                       run_weights=r.get("run_eecn_weight_updates", r.get("weight_updates")),
                       **fg, **(bg if scenario in HOT else {}),
                       run_dir=str(run.relative_to(LAB)), sha256=summary["simulator_sha256"],
                       fct_sha256=fct_sha[mode])


def aggregate(rows, modes):
    groups = defaultdict(dict)
    seeds = {int(r["seed"]) for r in rows}
    require(seeds and len({r["sha256"] for r in rows}) == 1, "Missing runs or mixed simulator binaries")
    for r in rows:
        sc, size, mode, seed = r["scenario"], int(r["size_mib"]), r["mode"], int(r["seed"])
        require(sc in SCENARIOS and size in ((4, 16) if sc == "ring" else (16,)), (sc, size))
        require(mode in modes and seed not in groups[sc, size, mode], "Duplicate/unknown case")
        if "ecn-persist" in modes:
            require(0 <= int(r["run_strong_cuts"]) <= int(r["run_weights"]), "Bad cut count")
        if sc in HOT:
            require(int(r["bg_qps"]) == 128 and int(r["bg_payload_bytes"]) ==
                    (256000000 if sc == "fixed" else 128000000), "Unexpected background plan")
            require(int(r["bg_sample_us"]) == (3200 if sc == "fixed" else 1000), "Wrong sample time")
        groups[sc, size, mode][seed] = r
    for sc in SCENARIOS:
        if not any(k[0] == sc for k in groups):
            continue
        for size in ((4, 16) if sc == "ring" else (16,)):
            for mode in modes:
                group = groups[sc, size, mode]
                require(set(group) == seeds, f"Missing seeds for {sc} {size} {mode}")
                if mode in ("ecn-fixed-100", "ecn-gated-100"):
                    for seed, r in group.items():
                        lb = groups[sc, size, "eecn-joint-lb"][seed]
                        require(all(r[k] == lb[k] for k in r if k not in ("mode", "run_dir")),
                                f"100% control differs from routing-only for {sc} {size} {seed}")
                times = [float(r["primary_us"]) for r in group.values()]
                row = dict(scenario=sc, size_mib=size, mode=mode, seeds=len(seeds),
                           mean_us=round(mean(times), 3),
                           sd_us=round(stdev(times), 3) if len(times) > 1 else "",
                           scaled=sum(int(r["run_scaled_decreases"]) for r in group.values()),
                           checks=sum(int(r["run_decrease_checks"]) for r in group.values()))
                for field in ("rank0_us", "cross_p99_us", "run_extra_pct", "run_reordered",
                              "run_gap_nacks", "run_weights", "run_strong_cuts", "bg_mean_fct_us", "bg_p99_fct_us",
                              "bg_sample_goodput_gbps", "bg_sample_qps", "bg_span_us",
                              "bg_extra_bytes", "experiment_end_us"):
                    if group[min(seeds)].get(field) not in ("", None):
                        row[field] = round(mean(float(r[field]) for r in group.values()), 3)
                baselines = [("rr", "random-rr"), ("lb", "eecn-joint-lb"), ("joint", "eecn-joint")]
                if "ecn-persist" in modes:
                    baselines.extend([("gated", "ecn-gated-25"), ("hard", "ecn-hard"), ("fixed", "ecn-fixed-25")])
                for label, base in baselines:
                    other = groups[sc, size, base]
                    require(set(other) == seeds, f"Missing baseline {base}")
                    row[f"gain_vs_{label}_pct"] = round(100 * (
                        1 - sum(times) / sum(float(r["primary_us"]) for r in other.values())), 3)
                    row[f"wins_vs_{label}"] = sum(
                        float(group[s]["primary_us"]) < float(other[s]["primary_us"]) for s in seeds)
                yield row


def write(path, rows):
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(dict.fromkeys(k for r in rows for k in r)),
                                lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{path} {len(rows)} rows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--logs", type=Path, nargs="+")
    source.add_argument("--runs", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--persistence", action="store_true", help="Validate the persistence study")
    parser.add_argument("--pilot", action="store_true", help="Read the earlier pilot without the duration check")
    args = parser.parse_args()
    modes = PERSISTENCE_MODES if args.persistence else ABLATION_MODES
    if args.pilot:
        if not args.persistence:
            parser.error("--pilot requires --persistence")
        modes = tuple(m for m in modes if m != "ecn-duration")
    prefix = "persistence" if args.persistence else "phase1"
    if args.logs:
        rows = [r for directory in args.logs for r in read_batches(directory, modes)]
        by_key = {(r["scenario"], r["seed"]): LAB / r["run_dir"] for r in rows if r["mode"] == "random-rr"}
        for (sc, seed), same in by_key.items():
            if sc == "repeat" and ("overlap", seed) in by_key:
                other = by_key["overlap", seed]
                for name in ("topology.txt", "SimAI.conf", "alltoall.txt"):
                    require((same / name).read_bytes() == (other / name).read_bytes(), name)
                # Only source ports used to steer the second batch may differ.
                left = (same / "background.txt").read_text().splitlines()
                right = (other / "background.txt").read_text().splitlines()
                require(left[:64] == right[:64] and len(left) == len(right) == 128 and
                        all(a.split()[:4] == b.split()[:4] and a != b for a, b in zip(left[64:], right[64:])),
                        f"Unmatched second batch for seed {seed}")
    else:
        with args.runs.open(newline="") as src:
            rows = list(csv.DictReader(src))
    means = list(aggregate(rows, modes))
    args.out.mkdir(parents=True, exist_ok=True)
    if args.logs:
        write(args.out / f"{prefix}-runs.csv", rows)
    write(args.out / f"{prefix}-means.csv", means)


if __name__ == "__main__":
    main()
