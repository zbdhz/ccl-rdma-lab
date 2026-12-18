#!/usr/bin/env python3
"""Run paired DCQCN ablations. Each driver validates its own flow plan."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from rdma_metrics import ABLATION_SCHEDULER

LAB = Path(__file__).resolve().parent
HOT = "run-scenario-a.py --size-mib 16 --window-us 256"
RAIL = "run-a2a-rail-experiment.py"
SCENARIOS = {
    "fixed": HOT + " --bg-per-leaf 32 --warmup-us 1000 --bg-sample-us 3200",
    "overlap": HOT + " --bg-per-leaf 16 --bg-packets 1000 --warmup-us 300"
                     " --second-hot-start-us 650 --bg-sample-us 1000",
    "ring": "run-dcqcn-lb-comparison.py --hot-path",
    "clean": RAIL,
    "broad": RAIL + " --uplink-gbps 50",
    "tight": RAIL + " --uplink-gbps 50 --hot-uplink",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4, help="concurrent simulator processes")
    parser.add_argument("--persistence", action="store_true", help="Compare persistence with hard and moderate migration")
    parser.add_argument("--seeds", type=int, nargs="+", default=list(range(6, 11)))
    scenarios = dict(SCENARIOS, repeat=SCENARIOS["overlap"] + " --same-uplink")
    parser.add_argument("--scenarios", nargs="+", choices=scenarios, default=list(SCENARIOS))
    args = parser.parse_args()
    if args.jobs < 1 or len(set(args.seeds)) != len(args.seeds) or any(
            not 0 <= s <= 0xffffffff for s in args.seeds) or len(set(args.scenarios)) != len(args.scenarios):
        parser.error("Use positive jobs, distinct uint32 seeds and distinct scenarios")
    (LAB / "logs").mkdir(exist_ok=True)
    logs = Path(tempfile.mkdtemp(prefix="persistence-" if args.persistence else "fixed-ablation-", dir=LAB / "logs"))
    print(f"Logs: {logs}", flush=True)
    env = os.environ.copy()
    # Wall-clock cost must not determine partition order in paired experiments.
    env["NS_GLOBAL_VALUE"] = ABLATION_SCHEDULER
    (logs / "scheduler.txt").write_text(env["NS_GLOBAL_VALUE"] + "\n")
    for name in ("LD_LIBRARY_PATH", "SIMAI_EECN_WINDOW_US", "SIMAI_EECN_TRACE"):
        env.pop(name, None)

    def run(key):
        scenario, seed = key
        path = logs / f"{scenario}-{seed}.log"
        flag = "--persistence" if args.persistence else "--fixed-ablation"
        cmd = [sys.executable, *scenarios[scenario].split(), flag, "--seed", str(seed)]
        with path.open("w") as log:
            rc = subprocess.run(cmd, cwd=LAB, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        print(f"{path.name} {'FAIL' if rc else 'PASS'}", flush=True)
        return rc

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        statuses = list(pool.map(run, [(sc, s) for sc in args.scenarios for s in args.seeds]))
    if any(statuses):
        raise SystemExit(f"Some batches failed. Inspect {logs}")


if __name__ == "__main__":
    main()
