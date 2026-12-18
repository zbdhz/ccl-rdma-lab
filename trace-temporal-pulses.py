#!/usr/bin/env python3
"""Replay stride-one capacity pulses with traces, checking every flow against the study."""
import argparse
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

from rdma_metrics import ABLATION_SCHEDULER

LAB = Path(__file__).resolve().parent
rail = runpy.run_path(str(LAB / "run-a2a-rail-experiment.py"))
shared = runpy.run_path(str(LAB / "summarize-fixed-ablation.py"))
require, write = shared["require"], shared["write"]


def trace_events(text, duration, seed):
    histories = defaultdict(lambda: deque(maxlen=3))
    events, routes = [], {}
    for line in text.splitlines():
        if "[eecn-route] " in line:
            _, src, dst, sport, _, path, leaf, port = map(int, line.split("[eecn-route] ")[1].split(","))
            key = (src, dst, sport, path)
            require(routes.setdefault(key, (leaf, port)) == (leaf, port), "Path mapping changed")
        elif "[eecn-ack] " in line:
            now, src, dst, sport, path, _, ce, valid = map(int, line.split("[eecn-ack] ")[1].split(","))
            if valid:
                histories[src, dst, sport, path].append((now, ce))
        elif "[eecn-joint] " in line:
            fields = line.split("[eecn-joint] ")[1].split(",")
            now, src, dst, sport, path, _, _, old, new = map(int, fields[:9])
            if new >= old:
                continue
            key = (src, dst, sport, path)
            history = histories[key]
            require(len(history) == 3 and history[-1][0] == now, "Unmatched temporal sample")
            span = now - history[0][0]
            strong = 64000 <= span <= 256000 and all(ce for _, ce in history)
            require(not strong or new == 1, "Unexpected weight")
            leaf, port = routes[key]
            # The generated topology installs 4 host ports, then spines 24..27.
            require(leaf == 20 + src // 4 and 5 <= port <= 8, "Unexpected Leaf port")
            events.append(dict(duration_us=duration, seed=seed, time_ns=now, src=src, dst=dst, sport=sport,
                               path=path, leaf=leaf, spine=24 + port - 5, old=old, new=new, span_ns=span,
                               strong=int(strong), after_restore=int(now >= (32 + duration) * 1000)))
    return events


def replay(r):
    duration, seed = int(r["scenario"][5:]), int(r["seed"])
    with tempfile.TemporaryDirectory(dir=LAB / "results") as directory:
        run = Path(directory)
        (run / "SimAI.conf").write_bytes((LAB / "inputs/SimAI.conf").read_bytes())
        (run / "topology.txt").write_text(rail["generate"](4, 4, 4, 200, 200))
        (run / "alltoall.txt").write_text(rail["build_workload"](16))
        for name in ("flow.txt", "trace.txt"):
            (run / name).write_text("0\n")
        digest = hashlib.sha256()
        for name in ("SimAI.conf", "topology.txt", "alltoall.txt"):
            digest.update((run / name).read_bytes())
        require(digest.hexdigest() == r["input_sha256"], "Replay inputs changed")
        env = dict(os.environ, NS_GLOBAL_VALUE=ABLATION_SCHEDULER, SIMAI_ECN_ACK_STRIDE="1",
                   SIMAI_RDMA_LB="ecn-duration", SIMAI_RDMA_RR_SEED=str(seed), SIMAI_EECN_TRACE="1",
                   AS_NVLS_ENABLE="0", AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0", SIMAI_PROTO_AWARE="1",
                   SIMAI_DUMP_DETAILED_FLOWS="1", SIMAI_ECN_PULSE=f"25 32 {duration} 25")
        for key in ("AS_SEND_LAT", "SIMAI_FORCE_PROTO", "LD_LIBRARY_PATH", "SIMAI_EECN_WINDOW_US"):
            env.pop(key, None)
        cmd = [str(rail["SIMULATOR"]), "-t", "1", "-w", "alltoall.txt", "-n", "topology.txt", "-c", "SimAI.conf"]
        log = subprocess.run(cmd, cwd=run, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             check=True, timeout=600, text=True).stdout
        require(hashlib.sha256((run / "fct.txt").read_bytes()).hexdigest() == r["fct_sha256"],
                f"Replay changed FCT for {duration}/{seed}")
        events = trace_events(log, duration, seed)
        require(len(events) == int(r["opportunities"]) and
                sum(e["strong"] for e in events) == int(r["run_strong_cuts"]), "Unmatched cuts")
        return events


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--jobs", type=int, default=4)
    args = ap.parse_args()
    with args.runs.open(newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["scenario"].startswith("pulse")
                and r["stride"] == "1" and r["mode"] == "ecn-duration"]
    require(rows and len({(r["scenario"], r["seed"]) for r in rows}) == len(rows), "Missing or duplicate trials")
    (LAB / "results").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        events = [e for group in pool.map(replay, rows) for e in group]
    args.out.mkdir(exist_ok=True, parents=True)
    write(args.out / "temporal-cuts.csv", events)


if __name__ == "__main__":
    main()
