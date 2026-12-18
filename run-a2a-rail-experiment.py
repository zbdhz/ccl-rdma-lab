#!/usr/bin/env python3
"""Compare DCQCN + ECMP / random-start round robin / windowed ECN LB on an
AllToAll workload over a two-tier Leaf-Spine fabric (one ToR per server).

Each rank sends data_size/n to every other rank (MoE expert-parallel pattern).
The per-flow QP count is n*(n-1), so ECMP hash polarization shows up as
uneven uplink load even without any slow link.
"""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from rdma_metrics import configure_fixed_ablation, configure_signal_ablation, foreground_metrics

LAB = Path(__file__).resolve().parent
SIMULATOR = LAB / "SimAI/bin/SimAI_simulator"
MIB = 1024 * 1024

_spec = importlib.util.spec_from_file_location("gen_rail_topo", LAB / "gen-rail-topo.py")
gen_rail_topo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen_rail_topo)
generate = gen_rail_topo.generate
leaf_spine_ids = gen_rail_topo.leaf_spine_ids


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def read_csv(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def build_workload(gpus):
    return ("HYBRID_TRANSFORMER_FWD_IN_BCKWD "
            f"model_parallel_NPU_group: {gpus} ep: 1 pp: 1 vpp: 1 ga: 1 "
            f"all_gpus: {gpus} checkpoints: 0 checkpoint_initiates: 0\n"
            "1\n"
            "alltoall_16MiB -1 0 ALLTOALL 16777216 0 NONE 0 0 NONE 0 0\n")


def analyze(run, mode, seed, gpus, servers, gpus_per_server, spines,
            collective="alltoall_16MiB", expected_pairs=None):
    """Summarize one run. `expected_pairs` defaults to a full pairwise AllToAll;
    pass the number of (src, dst) pairs an EP-grouped collective produces."""
    if expected_pairs is None:
        expected_pairs = gpus * (gpus - 1)
    log = (run / "run.log").read_text()
    require(f"[rdma-lb] mode={mode} seed={seed}" in log, "Missing LB mode banner")
    require("Percentage of finished streams: 100 %" in log, "Incomplete SimAI streams")
    flows = read_csv(run / "ncclFlowModel_detailed_flows.csv")
    planned = Counter((int(f["src"]), int(f["dest"])) for f in flows)
    require(len(planned) == expected_pairs, f"Expected {expected_pairs} flows, saw {len(planned)}")
    require(all(0 <= s < gpus and 0 <= d < gpus for s, d in planned), "Rank out of range")

    fct_rows = [l.split() for l in (run / "fct.txt").read_text().splitlines()
                if l.strip() and int(l.split()[3]) < 65000]  # drop background QPs
    require(len({tuple(r[:4]) for r in fct_rows}) == len(fct_rows), "Duplicate QP completions")
    cross = []
    cross_bytes = 0
    completed = Counter()
    expected = Counter((int(f["src"]), int(f["dest"]), int(f["flow_size"])) for f in flows)
    starts, ends = [], []
    for sip, dip, _, _, size, start, dur, _ in fct_rows:
        src = (int(sip, 16) >> 8) & 0xffff
        dst = (int(dip, 16) >> 8) & 0xffff
        require(int(dur) > 0, "Nonpositive foreground FCT")
        completed[src, dst, int(size)] += 1
        starts.append(int(start))
        ends.append(int(start) + int(dur))
        if src // gpus_per_server != dst // gpus_per_server:
            cross.append(int(dur))
            cross_bytes += int(size)
    require(completed == expected, "Foreground completion endpoints or bytes differ from the plan")
    cross.sort()
    require(cross, "No cross-server QPs")
    reorder = re.search(r"\[rdma-lb\] reordered_packets=(\d+) gap_nacks=(\d+)", log)
    eecn = re.search(r"\[eecn\] weight_updates=(\d+) window_cc=(\d+)$", log, re.MULTILINE)
    require(not mode.startswith("eecn-") or eecn is not None, "Missing policy counters")
    with (run / "ncclFlowModel_EndToEnd.csv").open(newline="") as f:
        e2e = {r[0]: float(r[8]) for r in csv.reader(f) if r and r[0] == collective}
    require(collective in e2e, f"No end-to-end row for {collective}")
    alltoall_us = e2e[collective]

    # Uplink usage per Leaf -> Spine port, over the collective's span.
    span = max(ends) - min(starts)
    first_leaf, first_spine = leaf_spine_ids(servers, gpus_per_server, spines)
    # Leaf port layout: 1..gpus_per_server face GPUs, the next spines face Spines.
    uplink_port_lo = 1 + gpus_per_server
    egress = [r for r in read_csv(run / "rdma-egress.csv")
              if int(r["switch_id"]) in range(first_leaf, first_leaf + servers)
              and int(r["port_id"]) >= uplink_port_lo]
    require(len(egress) == servers * spines, "Uplink port count mismatch")
    per_leaf = defaultdict(list)
    for r in egress:
        per_leaf[int(r["switch_id"])].append(r)
    up_bytes = [int(r["bytes"]) for r in egress]
    up_marked = sum(int(r["ecn_marked_packets"] or 0) for r in egress)
    leaf_spread = {leaf: round(int(max(rows, key=lambda r: int(r["bytes"]))["bytes"]) /
                               max(1, int(min(rows, key=lambda r: int(r["bytes"]))["bytes"])), 3)
                   for leaf, rows in per_leaf.items()}
    return dict(mode=mode, seed=seed, alltoall_us=alltoall_us,
                sim_end_us=max(ends) / 1000,
                foreground_qp_span_us=span / 1000,
                foreground_qps=len(fct_rows),
                foreground_goodput_gbps=round(8 * sum(k[2] * count for k, count in completed.items()) / span, 3),
                cross_qps=len(cross),
                cross_p50_fct_us=round(cross[len(cross) // 2] / 1000, 1),
                cross_p99_fct_us=round(cross[math.ceil(0.99 * len(cross)) - 1] / 1000, 1),
                cross_max_fct_us=cross[-1] / 1000,
                uplink_max_over_min=round(max(up_bytes) / max(1, min(up_bytes)), 3),
                worst_leaf_spread=max(leaf_spread.values()),
                uplink_marked=up_marked,
                reordered_packets=int(reorder[1]), gap_nacks=int(reorder[2]),
                weight_updates=int(eecn[1]) if eecn else 0,
                window_cc=int(eecn[2]) if eecn else 0,
                **foreground_metrics(log, mode, cross_bytes))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--eecn", action="store_true")
    ap.add_argument("--ewma", action="store_true", help="Include EWMA routing")
    ap.add_argument("--joint", action="store_true", help="Include spatial routing alone and with DCQCN scaling")
    experiment = ap.add_mutually_exclusive_group()
    experiment.add_argument("--fixed-ablation", action="store_true", help="Run the fixed and gated DCQCN sweep with shared baselines")
    experiment.add_argument("--persistence", action="store_true", help="Compare temporal persistence and migration strength")
    experiment.add_argument("--temporal-stride", type=int, choices=(1, 2, 4),
                            help="Compare four temporal rules on ACKs i, i-k and i-2k")
    experiment.add_argument("--verification", action="store_true",
                            help="Compare post-migration verification with gate, time, hold and arrival controls")
    ap.add_argument("--uplink-gbps", type=int, choices=(50, 100, 200), default=200,
                    help="Rate of every Leaf-Spine link before any single hot-link override")
    ap.add_argument("--servers", type=int, default=4)
    ap.add_argument("--gpus-per-server", type=int, default=4)
    ap.add_argument("--spines", type=int, default=4)
    ap.add_argument("--hot-uplink", action="store_true",
                    help="Leaf 0 -> Spine 0 uplink runs at 50 Gbps with tighter ECN")
    args = ap.parse_args()
    gpus = args.servers * args.gpus_per_server
    if not os.access(SIMULATOR, os.X_OK):
        ap.error("Build SimAI/bin/SimAI_simulator with ./build.sh first")

    results_root = LAB / "results"
    results_root.mkdir(exist_ok=True)
    batch = Path(tempfile.mkdtemp(prefix=f"a2a-rail-{gpus}gpu-", dir=results_root))
    print(f"Results: {batch}", flush=True)

    config_text = (LAB / "inputs/SimAI.conf").read_text()
    slow = {}
    if args.hot_uplink:
        # Leaf 0 -> Spine 0 at 50 Gbps. DCQCN marks at Kmax; a slower link needs
        # a proportionally smaller queue target, so scale both thresholds down.
        first_leaf, first_spine = leaf_spine_ids(args.servers, args.gpus_per_server, args.spines)
        slow[(first_leaf, first_spine)] = 50
        for key, threshold in (("KMIN_MAP", 20), ("KMAX_MAP", 40)):
            config_text, n = re.subn(rf"(?m)^({key} .*?\b50000000000 )\d+", rf"\g<1>{threshold}", config_text)
            require(n == 1, f"No 50 Gbps {key} entry")
    topo = generate(args.servers, args.gpus_per_server, args.spines, args.uplink_gbps, 200, slow)
    (batch / "topology.txt").write_text(topo)
    (batch / "alltoall.txt").write_text(build_workload(gpus))
    (batch / "SimAI.conf").write_text(config_text)

    command = [str(SIMULATOR), "-t", "1", "-w", "alltoall.txt", "-n", "topology.txt", "-c", "SimAI.conf"]
    base_env = dict(AS_NVLS_ENABLE="0", AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0",
                    SIMAI_PROTO_AWARE="1", SIMAI_DUMP_DETAILED_FLOWS="1",
                    SIMAI_RDMA_RR_SEED=str(args.seed))
    modes = ("ecmp", "random-rr", "eecn-window") if args.eecn else ("ecmp", "random-rr")
    if args.ewma:
        modes += ("eecn-ewma",)
    if args.joint:
        modes += ("eecn-joint-lb", "eecn-joint")
    if args.fixed_ablation or args.persistence:
        modes = configure_fixed_ablation(modes, args.persistence)
    if args.temporal_stride or args.verification:
        modes = configure_signal_ablation(args.temporal_stride or 1, args.verification)
    results = []
    for mode in modes:
        run = batch / mode
        run.mkdir()
        for name in ("topology.txt", "alltoall.txt", "SimAI.conf"):
            shutil.copyfile(batch / name, run / name)
        for name in ("flow.txt", "trace.txt"):
            (run / name).write_text("0\n")
        case_env = dict(base_env, SIMAI_RDMA_LB=mode)
        (run / "invocation.json").write_text(json.dumps({"argv": command, "env": case_env}, indent=2) + "\n")
        env = dict(os.environ, **case_env)
        for key in ("AS_SEND_LAT", "SIMAI_FORCE_PROTO"):
            env.pop(key, None)
        print(f"Running DCQCN + {mode}", flush=True)
        with (run / "run.log").open("w") as log:
            subprocess.run(command, cwd=run, env=env, stdout=log, stderr=subprocess.STDOUT,
                           timeout=600, check=True)
        results.append(analyze(run, mode, args.seed, gpus, args.servers, args.gpus_per_server, args.spines))

    write_csv(batch / "comparison.csv", results)
    summary = {"status": "PASS", "simulator_sha256": hashlib.sha256(SIMULATOR.read_bytes()).hexdigest(),
               "ranks": gpus, "gpus_per_server": args.gpus_per_server, "spines": args.spines,
               "workload": "alltoall_16MiB", "hot_uplink": args.hot_uplink,
               "uplink_gbps": args.uplink_gbps, "cases": results}
    (batch / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Comparison: {batch / 'comparison.csv'}")


if __name__ == "__main__":
    main()
