#!/usr/bin/env python3
"""Run the tutorial's fixed 16-rank AllReduce comparison on the existing binary."""

import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


LAB = Path(__file__).resolve().parents[3]
SIMULATOR = LAB / "SimAI/bin/SimAI_simulator"
CASES = [
    ("ll-dcqcn", "LL", 1, "100Gbps"),
    ("ll128-dcqcn", "LL128", 1, "100Gbps"),
    ("ll-dctcp", "LL", 8, "100Gbps"),
    ("ll128-dctcp", "LL128", 8, "100Gbps"),
    ("ll-dcqcn-50g", "LL", 1, "50Gbps"),
]
ENV_KEYS = [
    "AS_NVLS_ENABLE", "AS_NVLS_MIN_BYTES", "AS_NVLS_CHUNK_COUNT",
    "AS_PXN_ENABLE", "AS_SEND_LAT", "AS_PROTO_AWARE", "SIMAI_PROTO_AWARE",
    "SIMAI_FORCE_PROTO", "SIMAI_PAT_ENABLE", "SIMAI_PAT_MIN_BYTES",
    "SIMAI_PAT_MAX_BYTES", "SIMAI_DUMP_DETAILED_FLOWS", "AS_DUMP_DETAILED_FLOWS",
]


def main():
    if not SIMULATOR.is_file() or not os.access(SIMULATOR, os.X_OK):
        raise SystemExit(f"Build the simulator first: {SIMULATOR}")
    results = LAB / "results"
    results.mkdir(exist_ok=True)
    batch = Path(tempfile.mkdtemp(prefix="joint-tutorial-", dir=results))
    print(f"Results: {batch}", flush=True)

    versions = {}
    for repo in (".", "SimAI", "SimAI/SimCCL", "SimAI/ns-3-alibabacloud", "SimAI/aicb"):
        versions[repo] = {
            "commit": subprocess.check_output(
                ["git", "-C", str(LAB / repo), "rev-parse", "HEAD"], text=True
            ).strip(),
            "status": subprocess.check_output(
                ["git", "-C", str(LAB / repo), "status", "--short"], text=True
            ),
        }
    manifest = {
        "versions": versions,
        "simulator": str(SIMULATOR.resolve()),
        "simulator_sha256": hashlib.sha256(SIMULATOR.read_bytes()).hexdigest(),
        "cases": CASES,
        "completion_timeout_seconds": 180,
    }
    (batch / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    env = os.environ.copy()
    for key in ENV_KEYS:
        env.pop(key, None)
    env.pop("PYTHONOPTIMIZE", None)
    env.update(AS_NVLS_ENABLE="0", AS_PXN_ENABLE="0", SIMAI_PAT_ENABLE="0",
               SIMAI_PROTO_AWARE="1", SIMAI_DUMP_DETAILED_FLOWS="1")

    summaries = []
    for case, protocol, cc_mode, speed in CASES:
        run = batch / case
        run.mkdir()
        shutil.copy2(LAB / "inputs/allreduce.txt", run / "allreduce.txt")
        config = (LAB / "inputs/SimAI.conf").read_text()
        config, count = re.subn(r"(?m)^CC_MODE \d+$", f"CC_MODE {cc_mode}", config)
        if count != 1:
            raise RuntimeError("Expected one CC_MODE entry in the smoke configuration")
        (run / "SimAI.conf").write_text(config)
        topology = (LAB / "inputs/topology.txt").read_text()
        (run / "topology.txt").write_text(topology.replace("100Gbps", speed))
        for filename in ("flow.txt", "trace.txt"):
            (run / filename).write_text("0\n")
        case_env = dict(env, SIMAI_FORCE_PROTO=protocol)
        command = [str(SIMULATOR), "-t", "1", "-w", "allreduce.txt",
                   "-n", "topology.txt", "-c", "SimAI.conf"]
        (run / "invocation.json").write_text(json.dumps({
            "argv": command,
            "environment": {key: case_env.get(key) for key in ENV_KEYS},
        }, indent=2) + "\n")
        print(f"Running {case}", flush=True)
        with (run / "run.log").open("w") as log:
            subprocess.run(command, cwd=run, env=case_env, stdout=log,
                           stderr=subprocess.STDOUT, timeout=180, check=True)
        with (run / "verify.log").open("w") as log:
            subprocess.run([sys.executable, str(LAB / "verify-results.py"), str(run)],
                           env=case_env, stdout=log, stderr=subprocess.STDOUT, check=True)
        summary = json.loads((run / "summary.json").read_text())
        # The repository verifier has a fixed 100 Gbps metadata field.
        summary["nic_gbps"] = int(speed.removesuffix("Gbps"))
        (run / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        with (run / "ncclFlowModel_detailed_flows.csv").open() as stream:
            flows = list(csv.DictReader(stream))
        expected_protocol = {"LL": "0", "LL128": "1"}[protocol]
        if {row["protocol"] for row in flows} != {expected_protocol}:
            raise RuntimeError(f"Protocol selection did not take effect in {case}")
        fct_rows = [line.split() for line in (run / "fct.txt").read_text().splitlines()]
        durations = sorted(int(row[6]) for row in fct_rows)
        pfc_events = len((run / "pfc.txt").read_text().splitlines())
        result = dict(case=case, protocol=protocol, cc_mode=cc_mode, nic_gbps=summary["nic_gbps"],
                      allreduce_1MiB_us=summary["collective_time_us"]["allreduce_1MiB"],
                      allreduce_4MiB_us=summary["collective_time_us"]["allreduce_4MiB"],
                      completed_qps=len(fct_rows),
                      qp_fct_p99_ns=durations[math.ceil(len(durations) * 0.99) - 1],
                      pfc_events=pfc_events)
        summaries.append(result)
        with (batch / "comparison.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(result))
            writer.writeheader()
            writer.writerows(summaries)
        print(json.dumps(result), flush=True)
    print(f"Comparison: {batch / 'comparison.csv'}")


if __name__ == "__main__":
    main()
