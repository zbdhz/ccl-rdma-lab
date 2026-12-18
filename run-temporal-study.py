#!/usr/bin/env python3
"""Run the matched ECN ablation, including a timed capacity change and ACK strides."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from rdma_metrics import ABLATION_SCHEDULER

LAB = Path(__file__).resolve().parent
BASE = runpy.run_path(str(LAB / "run-fixed-ablation.py"))["SCENARIOS"]
SCENARIOS = {name: BASE[name] for name in ("fixed", "overlap", "ring", "clean")}
SCENARIOS["repeat"] = BASE["overlap"] + " --same-uplink"
DURATIONS = (32, 64, 128, 256, 512)
for duration in DURATIONS:
    SCENARIOS[f"pulse{duration}"] = BASE["clean"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--verification", action="store_true",
                        help="Run the send-generation study with all ACKs and fresh starting seeds")
    parser.add_argument("--seeds", type=int, nargs="+")
    parser.add_argument("--scenarios", choices=(*SCENARIOS, "tight"), nargs="+")
    parser.add_argument("--strides", type=int, choices=(1, 2, 4), nargs="+")
    args = parser.parse_args()
    scenarios = dict(SCENARIOS)
    if args.verification:
        scenarios["tight"] = BASE["tight"]
        if args.strides and args.strides != [1]:
            parser.error("Verification uses stride 1")
    args.strides = args.strides or ([1] if args.verification else [1, 2, 4])
    args.seeds = args.seeds or list(range(26, 31) if args.verification else range(21, 26))
    args.scenarios = args.scenarios or list(scenarios)
    if not set(args.scenarios) <= scenarios.keys():
        parser.error("The tight scenario requires --verification")
    if (args.jobs < 1 or any(not 0 <= s <= 0xffffffff for s in args.seeds)
            or any(len(x) != len(set(x)) for x in (args.seeds, args.scenarios, args.strides))):
        parser.error("Use positive jobs, distinct uint32 seeds and unique scenarios and strides")
    (LAB / "logs").mkdir(exist_ok=True)
    logs = Path(tempfile.mkdtemp(prefix="verification-" if args.verification else "temporal-", dir=LAB / "logs"))
    print(f"Logs: {logs}", flush=True)
    (logs / "plan.json").write_text(json.dumps(vars(args), indent=2) + "\n")
    for k in args.strides:
        path = logs / str(k)
        path.mkdir()
        (path / "scheduler.txt").write_text(ABLATION_SCHEDULER + "\n")

    def run(key):
        scenario, seed, k = key
        path = logs / str(k) / f"{scenario}-{seed}.log"
        env = dict(os.environ, NS_GLOBAL_VALUE=ABLATION_SCHEDULER)
        for name in ("LD_LIBRARY_PATH", "SIMAI_EECN_WINDOW_US", "SIMAI_EECN_TRACE",
                     "SIMAI_ECN_ACK_STRIDE", "SIMAI_ECN_PULSE"):
            env.pop(name, None)
        if scenario.startswith("pulse"):
            env["SIMAI_ECN_PULSE"] = f"25 32 {scenario[5:]} 25"
        flags = ["--verification"] if args.verification else ["--temporal-stride", str(k)]
        cmd = [sys.executable, *scenarios[scenario].split(), *flags, "--seed", str(seed)]
        with path.open("w") as log:
            rc = subprocess.run(cmd, cwd=LAB, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        print(f"{k}/{path.name} {'FAIL' if rc else 'PASS'}", flush=True)
        return rc

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        statuses = list(pool.map(run, product(args.scenarios, args.seeds, args.strides)))
    if any(statuses):
        raise SystemExit(f"Failed batches in {logs}")


if __name__ == "__main__":
    main()
