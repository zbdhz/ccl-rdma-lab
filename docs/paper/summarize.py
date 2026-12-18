"""Recompute the paper tables from bundled CSVs or from 30 experiment logs."""
import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

DATA = Path(__file__).resolve().parent / "data"
SCENARIOS = ("fixed", "overlap", "ring", "clean", "broad", "tight")
SEEDS = range(6, 11)


def snapshot():
    for name in ("alltoall", "allreduce"):
        with (DATA / f"{name}.csv").open(newline="") as source:
            yield from csv.DictReader(source)


def batches(logs):
    digests = set()
    for scenario in SCENARIOS:
        for seed in SEEDS:
            log = logs / f"joint-v2-{scenario}-{seed}.log"
            lines = log.read_text().splitlines()
            if not lines[0].startswith("Results: ") or not lines[-1].startswith("Comparison: "):
                raise ValueError(f"Incomplete experiment log {log}")
            root = Path(lines[0].removeprefix("Results: "))
            batch = json.loads((root / "summary.json").read_text())
            if batch["status"] != "PASS":
                raise ValueError(f"Unsuccessful batch {root}")
            digests.add(batch["simulator_sha256"])
            modes = {r["mode"] for r in batch["cases"]}
            inputs = ["topology.txt", "SimAI.conf",
                      "allreduce.txt" if scenario == "ring" else "alltoall.txt"]
            if scenario in ("fixed", "overlap"):
                inputs.append("background.txt")
            for name in inputs:
                if len({(root / m / name).read_bytes() for m in modes}) != 1:
                    raise ValueError(f"Different {name} across modes in {root}")
            for case in batch["cases"]:
                if case["seed"] != seed:
                    raise ValueError(f"Unexpected seed in {root}")
                yield dict(case, scenario=scenario)
    if len(digests) != 1:
        raise ValueError("The experiment used different simulator binaries")
    print("Simulator SHA-256", digests.pop(), file=sys.stderr)


def summarize(rows):
    groups = defaultdict(dict)
    for r in rows:
        key = (r["scenario"], int(r.get("message_mib", 16)), r["mode"])
        seed = int(r["seed"])
        if seed in groups[key]:
            raise ValueError(f"Duplicate measurement {key} seed {seed}")
        groups[key][seed] = r

    with (DATA / "means.csv").open(newline="") as source:
        reference = list(csv.DictReader(source))
    expected = {(r["scenario"], int(r["size_mib"]), r["mode"]) for r in reference}
    if set(groups) != expected or any(set(g) != set(SEEDS) for g in groups.values()):
        raise ValueError("Expected all 44 scenario/size/mode groups and seeds 6 through 10")

    for ref in reference:
        scenario, size, mode = ref["scenario"], int(ref["size_mib"]), ref["mode"]
        group = groups[scenario, size, mode]
        ring = scenario == "ring"
        field = "allreduce_us" if ring else "foreground_qp_span_us"
        p99 = "inter_server_p99_fct_us" if ring else "cross_p99_fct_us"
        times = [float(r[field]) for r in group.values()]
        extra = []
        for r in group.values():
            tx = int(r["run_cross_tx_bytes"])
            additional = int(r["run_cross_extra_bytes"])
            extra.append(100 * additional / (tx - additional))
        row = dict(scenario=scenario, size_mib=size, mode=mode, seeds=len(group), metric=field,
                   mean_us=round(mean(times), 3), sd_us=round(stdev(times), 3),
                   mean_cross_p99_us=round(mean(float(r[p99]) for r in group.values()), 3),
                   mean_rank0_us=round(mean(float(r["allreduce_us" if ring else "alltoall_us"])
                                            for r in group.values()), 3),
                   mean_run_extra_pct=round(mean(extra), 3),
                   scaled=sum(int(r["run_scaled_decreases"]) for r in group.values()),
                   checks=sum(int(r["run_decrease_checks"]) for r in group.values()),
                   mean_foreground_goodput_gbps="" if ring else round(mean(
                       float(r["foreground_goodput_gbps"]) for r in group.values()), 3))
        yield ref, row
        if mode == "eecn-joint":
            for base in ("random-rr", "eecn-joint-lb"):
                baseline = groups[scenario, size, base]
                gain = 100 * (1 - sum(times) / sum(float(r[field]) for r in baseline.values()))
                wins = sum(float(group[s][field]) < float(baseline[s][field]) for s in SEEDS)
                print(f"{scenario} {size} MiB vs {base}  {gain:.2f}%  {wins}/5 wins",
                      file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, help="directory containing joint-v2-*.log")
    args = parser.parse_args()
    results = list(summarize(batches(args.logs) if args.logs else snapshot()))
    if not args.logs:
        for ref, row in results:
            if {k: str(v) for k, v in row.items()} != ref:
                raise ValueError(f"Snapshot mismatch for {row}")
    writer = csv.DictWriter(sys.stdout, fieldnames=list(results[0][1]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(row for _, row in results)


if __name__ == "__main__":
    main()
