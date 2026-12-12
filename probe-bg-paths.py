#!/usr/bin/env python3
"""Probe which Leaf->Spine uplink a set of background flows hash onto under ECMP.

Writes the candidate background.txt, runs a short foreground, and reports the
uplink (Leaf, Spine) each background flow's packets traversed using the
rdma-egress.csv counters compared against a run without background flows.
"""

import csv
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LAB = Path(__file__).resolve().parent
SIMULATOR = LAB / "SimAI/bin/SimAI_simulator"


def run_case(workdir, env_lb, conf_text, background_lines):
    for name in ("flow.txt", "trace.txt"):
        (workdir / name).write_text("0\n")
    (workdir / "background.txt").write_text("".join(background_lines))
    (workdir / "SimAI.conf").write_text(conf_text)
    env = dict(os.environ, SIMAI_RDMA_LB=env_lb, SIMAI_RDMA_RR_SEED="1", AS_NVLS_ENABLE="0",
               AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0", SIMAI_PROTO_AWARE="1")
    with (workdir / "run.log").open("w") as log:
        subprocess.run([str(SIMULATOR), "-t", "1", "-w", "alltoall.txt", "-n", "topology.txt",
                        "-c", "SimAI.conf"], cwd=workdir, env=env, stdout=log,
                       stderr=subprocess.STDOUT, timeout=300, check=True)
    with (workdir / "rdma-egress.csv").open(newline="") as f:
        return {(int(r["switch_id"]), int(r["port_id"])): int(r["packets"])
                for r in csv.DictReader(f)}


def main():
    src_dir = Path(sys.argv[1])
    workdir = Path(tempfile.mkdtemp(prefix="bg-probe-"))
    for name in ("topology.txt", "alltoall.txt"):
        shutil.copyfile(src_dir / name, workdir / name)
    conf = (src_dir / "SimAI.conf").read_text()
    conf = "\n".join(l for l in conf.splitlines() if not l.startswith("BACKGROUND_FILE")) + "\n"
    conf += "BACKGROUND_FILE background.txt\n"
    # Foreground only: which ports does AllToAll itself use?
    base = run_case(workdir, "ecmp", conf, [])
    # Candidate background flows: 4 cross-server pairs, one per source Leaf.
    cands = [(0, 8), (4, 12), (8, 4), (12, 0)]
    lines = [f"{s} {d} 20000 0\n" for s, d in cands]
    withbg = run_case(workdir, "ecmp", conf, lines)
    delta = {k: withbg.get(k, 0) - base.get(k, 0) for k in withbg}
    leaf_lo, leaf_hi = int(sys.argv[2]), int(sys.argv[3])
    print("Leaf uplink packet deltas (Leaf, port): packets")
    for (sw, port), n in sorted(delta.items()):
        if leaf_lo <= sw < leaf_hi and n > 0:
            print(f"  Leaf {sw} port {port}: +{n}")
    print(f"workdir={workdir}")


if __name__ == "__main__":
    main()
