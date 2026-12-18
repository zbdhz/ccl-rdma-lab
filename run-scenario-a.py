#!/usr/bin/env python3
"""Scenario A: symmetric fabric, cross-tenant background flows pinned to hot uplinks.

The fabric is fully symmetric (every Leaf->Spine uplink is 200G). Long-lived
background QPs (other tenants' traffic) start before the collective and, like
any legacy ECMP tenant, are pinned by their 5-tuple hash onto a chosen uplink.
Every Leaf gets two such flows saturating the same uplink (the "hot" uplink).

The foreground is a 4 MiB AllToAll over all 16 ranks:
  * ecmp         : the collective's own flows hash unevenly.
  * random-rr    : ~1/4 of every flow's packets land on the hot uplink.
  * eecn-window  : sees CE marks on the hot uplink and shifts weight away.

Usage: run-scenario-a.py [--seed N] [--eecn] [--bg-packets N] [--warmup-us N]
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

from rdma_metrics import (FIXED_MODES, TEMPORAL_MODES, background_metrics,
                          configure_fixed_ablation, configure_signal_ablation)

LAB = Path(__file__).resolve().parent
SIMULATOR = LAB / "SimAI/bin/SimAI_simulator"
SERVERS, GPUS_PER_SERVER, SPINES, LEAVES = 4, 4, 4, 4
BG_DPORT_BASE = 65000
BG_SPORT_BASE = 40000  # keep background source ports away from the foreground range (10000..)

_spec = importlib.util.spec_from_file_location("a2a_exp", LAB / "run-a2a-rail-experiment.py")
a2a_exp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(a2a_exp)
analyze, write_csv = a2a_exp.analyze, a2a_exp.write_csv


def node_ip(n):
    """Mirror of node_id_to_ip() in common.h: 11.n.0.1 with n = node id."""
    return (11 << 24) | (n << 8) | 1


def ecmp_hash(words, seed):
    """Mirror of SwitchNode::EcmpHash for a 12-byte key (sip, dip, sport|dport<<16).

    SwitchNode fills a uint32 union with host-order values and hashes its raw
    bytes, so on a little-endian host each word is mixed in little-endian.
    """
    mask = 0xffffffff
    h = seed
    for k in words:
        k = (k * 0xcc9e2d51) & mask
        k = ((k << 15) | (k >> 17)) & mask
        k = (k * 0x1b873593) & mask
        h ^= k
        h = ((h << 13) | (h >> 19)) & mask
        h = (h + (h << 2) + 0xe6546b64) & mask
    h ^= 12
    h ^= h >> 16
    h = (h * 0x85ebca6b) & mask
    h ^= h >> 13
    h = (h * 0xc2b2ae35) & mask
    h ^= h >> 16
    return h


def pick_sport(src, dst, dport, leaf, want_index, nexthops, used=()):
    """Smallest sport >= BG_SPORT_BASE whose 5-tuple hash selects want_index at `leaf`
    and that is not already used by another background flow with the same (src, dst)."""
    for sport in range(BG_SPORT_BASE, 65536 - 1024):
        if (src, dst, sport) in used:
            continue
        if ecmp_hash([node_ip(src), node_ip(dst), sport | (dport << 16)], leaf) % nexthops == want_index:
            return sport
    raise RuntimeError("no sport found")


def background_flows(bg_packets, start_us, hot_index=1, per_leaf=8, prior=()):
    """Cross-rail flows whose source-port hashes onto uplink `hot_index` of their Leaf.

    sport is written as a 5th column: `src dst packets start_us sport`. The sender
    identifies a QP by (dip, sport, pg), so sports must be unique per (src, dst).
    """
    flows = []
    used = {(src, dst, sport) for src, dst, _, _, sport in prior}
    n = len(prior)
    for leaf in range(LEAVES):
        srcs = [leaf * GPUS_PER_SERVER + g for g in range(GPUS_PER_SERVER)]
        dsts = [d for d in range(16) if d // GPUS_PER_SERVER != leaf]
        for k in range(per_leaf):
            src = srcs[k % GPUS_PER_SERVER]
            dst = dsts[(leaf * 3 + k * 5) % len(dsts)]
            dport = BG_DPORT_BASE + n
            sport = pick_sport(src, dst, dport, 20 + leaf, hot_index, SPINES, used)
            flows.append((src, dst, bg_packets, start_us, sport))
            used.add((src, dst, sport))
            n += 1
    return flows


def run_mode(workdir, mode, seed, background, warmup_us, hot_index, window_us, collective, diagnostics,
             sample_us=0):
    workdir.mkdir()
    shutil.copyfile(LAB / "inputs/SimAI.conf", workdir / "SimAI.conf")
    with (workdir / "SimAI.conf").open("a") as f:
        f.write("BACKGROUND_FILE background.txt\n")
        if sample_us:
            f.write(f"BACKGROUND_SAMPLE_US {sample_us}\n")
    (workdir / "background.txt").write_text("".join(f"{s} {d} {p} {t} {sp}\n" for s, d, p, t, sp in background))
    (workdir / "flow.txt").write_text("0\n")
    (workdir / "trace.txt").write_text("0\n")
    for name in ("topology.txt", "alltoall.txt"):
        shutil.copyfile(workdir.parent / name, workdir / name)
    env = dict(os.environ, SIMAI_RDMA_LB=mode, SIMAI_RDMA_RR_SEED=str(seed), AS_NVLS_ENABLE="0",
               AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0", SIMAI_PROTO_AWARE="1",
               SIMAI_DUMP_DETAILED_FLOWS="1", AS_SEND_LAT=str(warmup_us * 1000),
               SIMAI_EECN_WINDOW_US=str(window_us))
    env.pop("SIMAI_FORCE_PROTO", None)
    if diagnostics:
        env["SIMAI_EECN_TRACE"] = "1"
    else:
        env.pop("SIMAI_EECN_TRACE", None)
    with (workdir / "run.log").open("w") as log:
        subprocess.run([str(SIMULATOR), "-t", "1", "-w", "alltoall.txt", "-n", "topology.txt",
                        "-c", "SimAI.conf"], cwd=workdir, env=env, stdout=log,
                       stderr=subprocess.STDOUT, timeout=1800, check=True)
    if diagnostics:
        export_diagnostics(workdir)
    r = analyze(workdir, mode, seed, 16, SERVERS, GPUS_PER_SERVER, SPINES, collective=collective,
                expected_pairs=16 * 15)
    r.update(background_metrics(workdir, background, sample_us))
    # Load actually carried by the hot uplink of each Leaf during the run (Gbps).
    # The original scenario uses the calibrated uplink index 1.
    if hot_index == 1 and len({flow[3] for flow in background}) == 1:
        r["hot_uplink_Gbps"] = hot_uplink_gbps(workdir / "rdma-egress.csv", 7, r["sim_end_us"])
    return r


def export_diagnostics(workdir):
    headers = {
        "ack": "time_ns,src,dst,sport,path,path_count,marked,valid_path",
        "window": ("epoch,src,dst,sport,path,samples,marks,valid,cold_alternative,"
                   "previous_valid,previous_rate,old_weight,new_weight,consecutive"),
        "route": "time_ns,src,dst,sport,seq,path,switch_id,port_id",
    }
    if workdir.name.startswith("eecn-joint") or workdir.name in FIXED_MODES + TEMPORAL_MODES:
        headers["joint"] = "time_ns,src,dst,sport,path,valid_paths,hot_paths,old_weight,new_weight,decrease_scale"
    for kind, header in headers.items():
        fields = [r"[0-9]+(?:\.[0-9]+)?" for _ in header.split(",")]
        pattern = re.compile(rf"\[eecn-{kind}\] (" + ",".join(fields) + r")(?=\r?$)")
        with (workdir / "run.log").open() as log, (workdir / f"eecn-{kind}.csv").open("w") as output:
            output.write(header + "\n")
            for line in log:
                match = pattern.search(line)
                if match:
                    output.write(match[1] + "\n")


def hot_uplink_gbps(csv, hot_port, sim_end_us):
    per_leaf = {}
    for line in csv.read_text().splitlines()[1:]:
        switch, port, packets, bytes_, marked = (int(x) for x in line.split(","))
        if 20 <= switch <= 23 and port == hot_port:
            per_leaf[switch] = per_leaf.get(switch, 0) + bytes_
    return [round(per_leaf.get(leaf, 0) * 8 / (sim_end_us * 1e-6) / 1e9, 1) for leaf in range(20, 24)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--eecn", action="store_true")
    ap.add_argument("--ablation", action="store_true", help="Compare packet RR, spatial ECN and spatiotemporal ECN")
    ap.add_argument("--ewma", action="store_true", help="Include the independent ECN EWMA policy")
    ap.add_argument("--joint", action="store_true", help="Include spatial routing alone and with DCQCN scaling")
    ap.add_argument("--bg-packets", type=int, default=2000, help="background flow size in units of 1000 payload bytes")
    ap.add_argument("--warmup-us", type=int, default=300, help="delay of the collective after background start")
    ap.add_argument("--hot-index", type=int, default=1, help="Leaf uplink index (0..3) to saturate")
    ap.add_argument("--bg-per-leaf", type=int, default=8, help="background flows pinned to the hot uplink, per Leaf")
    ap.add_argument("--window-us", type=int, default=16, help="Shared ACK observation window for EECN ablation")
    ap.add_argument("--second-hot-start-us", type=int,
                    help="Start a second batch pinned to the next uplink at this simulation time")
    ap.add_argument("--same-uplink", action="store_true",
                    help="Pin the second batch to the original uplink for a matched control")
    ap.add_argument("--size-mib", type=int, default=4)
    ap.add_argument("--diagnostics", action="store_true")
    experiment = ap.add_mutually_exclusive_group()
    experiment.add_argument("--fixed-ablation", action="store_true", help="Run the fixed and gated DCQCN sweep with shared baselines")
    experiment.add_argument("--persistence", action="store_true", help="Compare temporal persistence and migration strength")
    experiment.add_argument("--temporal-stride", type=int, choices=(1, 2, 4),
                            help="Compare four temporal rules on ACKs i, i-k and i-2k")
    experiment.add_argument("--verification", action="store_true",
                            help="Compare post-migration verification with gate, time, hold and arrival controls")
    ap.add_argument("--bg-sample-us", type=int, default=0, help="Sample cumulative background ACKs at this absolute time")
    args = ap.parse_args()
    if args.same_uplink and args.second_hot_start_us is None:
        ap.error("--same-uplink requires --second-hot-start-us")
    if not 0 <= args.bg_sample_us <= 0xffffffff or args.warmup_us < 0 or (
            args.second_hot_start_us is not None and args.second_hot_start_us < 1):
        ap.error("Invalid sample time, foreground delay or second batch start")
    if args.size_mib <= 0:
        ap.error("--size-mib must be positive")
    collective = f"alltoall_{args.size_mib}MiB"
    if not (0 <= args.hot_index < SPINES and args.bg_packets > 0 and args.bg_per_leaf > 0 and 0 < args.window_us <= 4294967):
        ap.error("Require a valid hot uplink and positive background flow counts, sizes, and valid window size")
    batches = 2 if args.second_hot_start_us is not None else 1
    if args.bg_per_leaf * LEAVES * batches > 65536 - BG_DPORT_BASE:
        ap.error("Too many background flows for the reserved destination ports")

    (LAB / "results").mkdir(exist_ok=True)
    batch = Path(tempfile.mkdtemp(prefix="scenario-a-", dir=LAB / "results"))
    print(f"Results: {batch}", flush=True)
    topo = importlib.util.spec_from_file_location("gen_rail_topo", LAB / "gen-rail-topo.py")
    gen = importlib.util.module_from_spec(topo)
    topo.loader.exec_module(gen)
    (batch / "topology.txt").write_text(gen.generate(SERVERS, GPUS_PER_SERVER, SPINES, 200, 200))
    (batch / "alltoall.txt").write_text(
        "HYBRID_TRANSFORMER_FWD_IN_BCKWD model_parallel_NPU_group: 16 ep: 1 pp: 1 vpp: 1 ga: 1 "
        "all_gpus: 16 checkpoints: 0 checkpoint_initiates: 0\n1\n"
        f"{collective} -1 0 ALLTOALL {args.size_mib * 1024**2} 0 NONE 0 0 NONE 0 0\n")
    background = background_flows(args.bg_packets, 1, args.hot_index, args.bg_per_leaf)
    if args.second_hot_start_us is not None:
        second_index = args.hot_index if args.same_uplink else (args.hot_index + 1) % SPINES
        background += background_flows(args.bg_packets, args.second_hot_start_us,
                                       second_index, args.bg_per_leaf, prior=background)
    for index, (s, d, p, t, sp) in enumerate(background):
        print(f"background {s:2d}->{d:2d}  dport={BG_DPORT_BASE + index}  "
              f"sport={sp}  leaf={20 + s // GPUS_PER_SERVER}  start_us={t}", flush=True)
    modes = ("random-rr",) if args.ablation else ("ecmp", "random-rr")
    if args.eecn:
        modes += ("eecn-window",)
    if args.ablation:
        modes += ("eecn-spatial", "eecn-spatiotemporal")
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
        print(f"Running DCQCN + {mode}", flush=True)
        r = run_mode(batch / mode, mode, args.seed, background, args.warmup_us, args.hot_index,
                     args.window_us, collective, args.diagnostics, args.bg_sample_us)
        results.append(r)
        print(f"  {mode}: alltoall={r['alltoall_us']:.1f}us span={r['foreground_qp_span_us']:.1f}us "
              f"p99={r['cross_p99_fct_us']:.1f}us "
              f"bg_qps={r['bg_qps']} bg_p99={r['bg_p99_fct_us']:.1f}us "
              f"max/min={r['uplink_max_over_min']:.3f} marked={r['uplink_marked']} "
              f"weight_updates={r['weight_updates']} hot_uplink_Gbps={r.get('hot_uplink_Gbps')}", flush=True)
    write_csv(batch / "comparison.csv", [{k: v for k, v in r.items() if not isinstance(v, list)}
                                          for r in results])
    summary = {"status": "PASS", "simulator_sha256": hashlib.sha256(SIMULATOR.read_bytes()).hexdigest(),
               "scenario": "A", "ranks": 16, "size_mib": args.size_mib, "background_packets": args.bg_packets,
               "warmup_us": args.warmup_us, "hot_index": args.hot_index, "bg_per_leaf": args.bg_per_leaf,
               "second_hot_start_us": args.second_hot_start_us, "window_us": args.window_us,
               "same_uplink": args.same_uplink,
               "bg_sample_us": args.bg_sample_us,
               "background": [list(f) for f in background],
               "cases": results}
    (batch / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Comparison: {batch / 'comparison.csv'}")


if __name__ == "__main__":
    main()
