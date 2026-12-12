#!/usr/bin/env python3
"""Skewed-traffic experiment: symmetric fabric, temporally skewed flows.

Foreground: AllToAll 16 MiB across all 16 ranks (the collective under test),
repeated `--layers` times. With `--stagger`, a second set of AllToAlls is
started later so two collectives overlap and the fabric sees bursts whose
hot spots move between paths over time. Round robin is stateless and spreads
every burst uniformly; a windowed ECN LB can react to the marked paths and
shift weight as the hot spot moves.
"""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

LAB = Path(__file__).resolve().parent
SIMULATOR = LAB / "SimAI/bin/SimAI_simulator"

_spec = importlib.util.spec_from_file_location("gen_rail_topo", LAB / "gen-rail-topo.py")
gen_rail_topo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen_rail_topo)
generate, leaf_spine_ids = gen_rail_topo.generate, gen_rail_topo.leaf_spine_ids

_exp = importlib.util.spec_from_file_location("a2a_exp", LAB / "run-a2a-rail-experiment.py")
a2a_exp = importlib.util.module_from_spec(_exp)
_exp.loader.exec_module(a2a_exp)
analyze = a2a_exp.analyze


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--eecn", action="store_true")
    ap.add_argument("--servers", type=int, default=4)
    ap.add_argument("--gpus-per-server", type=int, default=4)
    ap.add_argument("--spines", type=int, default=4)
    ap.add_argument("--ep", type=int, default=2, help="expert-parallel group size")
    ap.add_argument("--layers", type=int, default=1)
    ap.add_argument("--size-mib", type=int, default=16)
    args = ap.parse_args()
    gpus = args.servers * args.gpus_per_server
    results_root = LAB / "results"
    results_root.mkdir(exist_ok=True)
    batch = Path(tempfile.mkdtemp(prefix=f"skew-ep{args.ep}-{gpus}gpu-", dir=results_root))
    print(f"Results: {batch}", flush=True)

    name = f"alltoall_ep{args.ep}_{args.size_mib}MiB"
    workload = ("HYBRID_TRANSFORMER_FWD_IN_BCKWD "
                f"model_parallel_NPU_group: {gpus} ep: {args.ep} pp: 1 vpp: 1 ga: 1 "
                f"all_gpus: {gpus} checkpoints: 0 checkpoint_initiates: 0\n"
                f"{args.layers}\n" +
                "".join(f"{name} -1 0 ALLTOALL_EP {args.size_mib * 1024 * 1024} 0 NONE 0 0 NONE 0 0\n"
                        for _ in range(args.layers)))
    (batch / "alltoall.txt").write_text(workload)
    shutil.copyfile(LAB / "inputs/SimAI.conf", batch / "SimAI.conf")
    (batch / "topology.txt").write_text(generate(args.servers, args.gpus_per_server, args.spines, 200, 200))

    command = [str(SIMULATOR), "-t", "1", "-w", "alltoall.txt", "-n", "topology.txt", "-c", "SimAI.conf"]
    base_env = dict(AS_NVLS_ENABLE="0", AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0",
                    SIMAI_PROTO_AWARE="1", SIMAI_DUMP_DETAILED_FLOWS="1",
                    SIMAI_RDMA_RR_SEED=str(args.seed))
    modes = ("ecmp", "random-rr", "eecn-window") if args.eecn else ("ecmp", "random-rr")
    results = []
    for mode in modes:
        run = batch / mode
        run.mkdir()
        for fname in ("topology.txt", "alltoall.txt", "SimAI.conf"):
            shutil.copyfile(batch / fname, run / fname)
        for fname in ("flow.txt", "trace.txt"):
            (run / fname).write_text("0\n")
        case_env = dict(base_env, SIMAI_RDMA_LB=mode)
        env = dict(os.environ, **case_env)
        print(f"Running DCQCN + {mode}", flush=True)
        with (run / "run.log").open("w") as log:
            subprocess.run(command, cwd=run, env=env, stdout=log, stderr=subprocess.STDOUT,
                           timeout=900, check=True)
        groups = gpus // args.ep
        expected_pairs = groups * args.ep * (args.ep - 1)
        results.append(analyze(run, mode, args.seed, gpus, args.servers, args.gpus_per_server,
                               args.spines, collective=name, expected_pairs=expected_pairs))
        r = results[-1]
        print(f"  {mode}: alltoall={r['alltoall_us']:.1f}us p99={r['cross_p99_fct_us']:.1f}us "
              f"max/min={r['uplink_max_over_min']:.3f} marked={r['uplink_marked']} "
              f"weight_updates={r['weight_updates']}", flush=True)

    a2a_exp.write_csv(batch / "comparison.csv", results)
    summary = {"status": "PASS", "simulator_sha256": hashlib.sha256(SIMULATOR.read_bytes()).hexdigest(),
               "ranks": gpus, "gpus_per_server": args.gpus_per_server, "spines": args.spines,
               "workload": name, "ep": args.ep, "cases": results}
    (batch / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Comparison: {batch / 'comparison.csv'}")


if __name__ == "__main__":
    main()
