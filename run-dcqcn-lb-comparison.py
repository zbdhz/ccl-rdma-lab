#!/usr/bin/env python3
"""Compare DCQCN + ECMP with DCQCN + random-start packet round robin."""

import argparse
from collections import Counter
import csv
import hashlib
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
INPUTS = LAB / "inputs/dcqcn-lb-8gpu"
SIMULATOR = LAB / "SimAI/bin/SimAI_simulator"
RANKS = 8
GPUS_PER_SERVER = 4
SIZES = (4, 16)
MIB = 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write_csv(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def cross_server(src, dst):
    return src // GPUS_PER_SERVER != dst // GPUS_PER_SERVER


def analyze(run, mode, seed):
    log = (run / "run.log").read_text()
    expected_mode = f"[rdma-lb] mode={mode} seed={seed}"
    require(expected_mode in log, f"Missing {expected_mode} in run.log")
    require(f"Total streams finished: {len(SIZES)}" in log, "Unexpected number of completed streams")
    require("Percentage of finished streams: 100 %" in log, "Incomplete SimAI streams")
    bytes_per_rank = 2 * (RANKS - 1) * sum(SIZES) * MIB // RANKS
    for rank in range(RANKS):
        require(f"All data sent from node {rank} is {bytes_per_rank}" in log, f"Rank {rank} send count mismatch")
        require(f"All data received by node {rank} is {bytes_per_rank}" in log, f"Rank {rank} receive count mismatch")
    reorder = re.search(r"\[rdma-lb\] reordered_packets=(\d+) gap_nacks=(\d+)", log)
    eecn = re.search(r"\[eecn\] weight_updates=(\d+) window_cc=(\d+)$", log, re.MULTILINE)
    require(not mode.startswith("eecn-") or eecn is not None, "Missing EECN policy counters")
    require(reorder is not None, "Missing RDMA receive reordering counters in run.log")

    flows = read_csv(run / "ncclFlowModel_detailed_flows.csv")
    require({int(flow["algorithm"]) for flow in flows} == {1}, "Expected Ring AllReduce")
    planned = Counter((int(row["src"]), int(row["dest"]), int(row["flow_size"])) for row in flows)
    require({src for src, _, _ in planned} == set(range(RANKS)), "Unexpected sender ranks")
    require({dst for _, dst, _ in planned} == set(range(RANKS)), "Unexpected receiver ranks")

    fct_rows = [line.split() for line in (run / "fct.txt").read_text().splitlines() if line.strip()]
    require(all(len(row) == 8 and int(row[6]) > 0 for row in fct_rows), "Invalid FCT records")
    require(len({tuple(row[:4]) for row in fct_rows}) == len(fct_rows), "Duplicate QP completions")
    completed = Counter()
    fcts = {size: [] for size in SIZES}
    cross_intervals = []
    cross_bytes = 0
    for sip, dip, _, _, size, start, duration, _ in fct_rows:
        src = (int(sip, 16) >> 8) & 0xffff
        dst = (int(dip, 16) >> 8) & 0xffff
        completed[src, dst, int(size)] += 1
        if cross_server(src, dst):
            cross_bytes += int(size)
            msg_mib = int(size) * RANKS * GPUS_PER_SERVER // MIB
            require(msg_mib in fcts, "Unexpected cross-server QP payload")
            fcts[msg_mib].append(int(duration))
            cross_intervals.append((int(start), int(start) + int(duration)))
    require(completed == planned, "QP completions differ from the Ring plan by endpoint or payload")

    with (run / "ncclFlowModel_EndToEnd.csv").open(newline="") as stream:
        by_layer = {row[0]: float(row[8]) for row in csv.reader(stream) if row and row[0].startswith("allreduce_")}

    pfc_events = len((run / "pfc.txt").read_text().splitlines())
    counters = foreground_metrics(log, mode, cross_bytes)
    results = []
    for size in SIZES:
        workload_bytes = size * MIB
        subset = [flow for flow in flows if int(flow["data_size"]) == workload_bytes]
        expected_flows = 2 * (RANKS - 1) * RANKS * GPUS_PER_SERVER
        expected_bytes = 2 * (RANKS - 1) * workload_bytes
        require(len(subset) == expected_flows, f"Unexpected {size} MiB Ring flow count")
        require(sum(int(flow["flow_size"]) for flow in subset) == expected_bytes,
                f"Unexpected {size} MiB Ring payload total")
        samples = sorted(fcts[size])
        require(len(samples) == 4 * (RANKS - 1) * GPUS_PER_SERVER,
                f"Unexpected {size} MiB cross-server flow count")
        allreduce_us = by_layer[f"allreduce_{size}MiB"]
        require(math.isfinite(allreduce_us) and allreduce_us > 0, "Invalid AllReduce duration")
        results.append(dict(mode=mode, seed=seed, message_mib=size, allreduce_us=allreduce_us,
                            completed_qps=len(subset), payload_bytes=expected_bytes,
                            inter_server_qps=len(samples),
                            inter_server_p99_fct_us=samples[math.ceil(0.99 * len(samples)) - 1] / 1000,
                            run_pfc_events=pfc_events,
                            run_reordered_packets=int(reorder[1]), run_gap_nacks=int(reorder[2]),
                            run_eecn_weight_updates=int(eecn[1]) if eecn else 0,
                            run_eecn_window_cc=int(eecn[2]) if eecn else 0, **counters))

    # NetDevice index 0 is loopback. Each input link consumes one index at each end.
    device_count = Counter()
    stats = {(int(row["switch_id"]), int(row["port_id"])): row
             for row in read_csv(run / "rdma-egress.csv")}
    start = min(start for start, _ in cross_intervals)
    end = max(end for _, end in cross_intervals)
    paths = []
    for line in (run / "topology.txt").read_text().splitlines()[2:]:
        src, dst, capacity, _, _ = line.split()
        leaf, spine = int(src), int(dst)
        device_count[leaf] += 1
        device_count[spine] += 1
        if leaf in (10, 11) and spine in range(12, 16):
            port = device_count[leaf]
            row = stats[leaf, port]
            byte_count = int(row["bytes"])
            paths.append(dict(mode=mode, seed=seed, leaf=leaf, port=port, spine=spine,
                              link_gbps=int(capacity.removesuffix("Gbps")),
                              packets=int(row["packets"]), bytes=byte_count,
                              ecn_marked_packets=row.get("ecn_marked_packets", ""),
                              average_wire_gbps=round(8 * byte_count / (end - start), 3)))
    require(len(paths) == 8, "Expected four uplinks on each ToR")
    if mode == "random-rr":
        require(all(path["packets"] > 0 for path in paths), "Round robin did not use every uplink")
    return results, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=1, help="Round-robin starting-path seed")
    parser.add_argument("--eecn", action="store_true", help="Include the windowed EECN policy")
    parser.add_argument("--ewma", action="store_true", help="Include the independent ECN EWMA policy")
    parser.add_argument("--joint", action="store_true", help="Include spatial routing alone and with DCQCN scaling")
    experiment = parser.add_mutually_exclusive_group()
    experiment.add_argument("--fixed-ablation", action="store_true", help="Run the fixed and gated DCQCN sweep with shared baselines")
    experiment.add_argument("--persistence", action="store_true", help="Compare temporal persistence and migration strength")
    experiment.add_argument("--temporal-stride", type=int, choices=(1, 2, 4),
                            help="Compare four temporal rules on ACKs i, i-k and i-2k")
    experiment.add_argument("--verification", action="store_true",
                            help="Compare post-migration verification with gate, time, hold and arrival controls")
    parser.add_argument("--hot-path", action="store_true",
                        help="Use 20/40 kB ECN thresholds on 100 Gbps ports")
    args = parser.parse_args()
    if not 0 <= args.seed <= 0xffffffff:
        parser.error("--seed must fit in an unsigned 32-bit integer")
    if not os.access(SIMULATOR, os.X_OK):
        parser.error("Build SimAI/bin/SimAI_simulator with ./build.sh first")

    output_root = LAB / "results"
    output_root.mkdir(exist_ok=True)
    batch = Path(tempfile.mkdtemp(prefix="dcqcn-lb-8gpu-", dir=output_root))
    print(f"Results: {batch}", flush=True)
    config = LAB / "inputs/SimAI.conf"
    expected_config = {"CC_MODE": "1", "FLOW_FILE": "flow.txt", "TRACE_FILE": "trace.txt",
                       "FCT_OUTPUT_FILE": "fct.txt", "PFC_OUTPUT_FILE": "pfc.txt"}
    config_text = config.read_text()
    for key, value in expected_config.items():
        actual = re.findall(rf"(?m)^{key}[ \t]+(\S+)[ \t]*$", config_text)
        require(actual == [value], f"Expected {key} {value} in inputs/SimAI.conf")
    if args.hot_path:
        for key, threshold in (("KMIN_MAP", 20), ("KMAX_MAP", 40)):
            config_text, changes = re.subn(
                rf"(?m)^({key} .*?\b100000000000 )\d+", rf"\g<1>{threshold}", config_text
            )
            require(changes == 1, f"Missing 100 Gbps threshold for {key}")
    command = [str(SIMULATOR), "-t", "1", "-w", "allreduce.txt", "-n", "topology.txt", "-c", "SimAI.conf"]
    environment = dict(AS_NVLS_ENABLE="0", AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0",
                       SIMAI_PROTO_AWARE="1", SIMAI_DUMP_DETAILED_FLOWS="1",
                       SIMAI_RDMA_RR_SEED=str(args.seed))
    results, paths = [], []
    modes = ("ecmp", "random-rr", "eecn-window") if args.eecn else ("ecmp", "random-rr")
    if args.ewma:
        modes += ("eecn-ewma",)
    if args.joint:
        modes += ("eecn-joint-lb", "eecn-joint")
    if args.fixed_ablation or args.persistence:
        modes = configure_fixed_ablation(modes, args.persistence)
    if args.temporal_stride or args.verification:
        modes = configure_signal_ablation(args.temporal_stride or 1, args.verification)
    for mode in modes:
        run = batch / mode
        run.mkdir()
        for source in (INPUTS / "allreduce.txt", INPUTS / "topology.txt"):
            shutil.copyfile(source, run / source.name)
        (run / config.name).write_text(config_text)
        for name in ("flow.txt", "trace.txt"):
            (run / name).write_text("0\n")
        case_env = dict(environment, SIMAI_RDMA_LB=mode)
        (run / "invocation.json").write_text(json.dumps({"argv": command, "env": case_env}, indent=2) + "\n")
        env = dict(os.environ, **case_env)
        for key in ("AS_SEND_LAT", "SIMAI_FORCE_PROTO"):
            env.pop(key, None)
        print(f"Running DCQCN + {mode}", flush=True)
        with (run / "run.log").open("w") as log:
            subprocess.run(command, cwd=run, env=env, stdout=log, stderr=subprocess.STDOUT,
                           timeout=180, check=True)
        timings, links = analyze(run, mode, args.seed)
        results.extend(timings)
        paths.extend(links)

    write_csv(batch / "comparison.csv", results)
    write_csv(batch / "paths.csv", paths)
    summary = {"status": "PASS", "simulator": str(SIMULATOR.resolve()),
               "simulator_sha256": hashlib.sha256(SIMULATOR.read_bytes()).hexdigest(),
               "ranks": RANKS, "gpus_per_server": GPUS_PER_SERVER, "cc_mode": 1,
               "cases": results, "uplinks": paths}
    (batch / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Comparison: {batch / 'comparison.csv'}")


if __name__ == "__main__":
    main()
