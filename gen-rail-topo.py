#!/usr/bin/env python3
"""Generate a two-tier Leaf-Spine topology for SimAI (one ToR per server).

Each server has its own NVSwitch; every GPU attaches to it (NVLink) and to
the server's Leaf/ToR. Every Leaf has one uplink to every Spine. Spines are
not interlinked. This matches the ns-3 backend's assumption that same-server
QP traffic is carried by an NVSwitch.
"""

import argparse
from pathlib import Path


def generate(servers, gpus_per_server, spines, uplink_gbps, gpu_nic_gbps,
             slow_links=None, nvlink_gbps=2400, gpu_type="A100"):
    slow_links = slow_links or {}
    gpus = servers * gpus_per_server
    leaves = servers
    # Node-ID layout (must match line 2's ordering: NVSwitch IDs first, then
    # switch IDs): GPUs | NVSwitches | Leaves | Spines.
    nvswitch_ids = range(gpus, gpus + servers)
    leaf_ids = range(gpus + servers, gpus + servers + leaves)
    spine_ids = range(gpus + servers + leaves, gpus + servers + leaves + spines)
    leaf_of = {gpu: gpus + servers + gpu // gpus_per_server for gpu in range(gpus)}
    nvswitch_of = {s: gpus + s for s in range(servers)}
    links = []
    for gpu in range(gpus):
        links.append((gpu, leaf_of[gpu], gpu_nic_gbps, 0.000025))
        links.append((gpu, nvswitch_of[gpu // gpus_per_server], nvlink_gbps, 0.000025))
    for leaf in leaf_ids:
        for spine in spine_ids:
            gbps = slow_links.get((leaf, spine), uplink_gbps)
            links.append((leaf, spine, gbps, 0.0005))
    switch_ids = list(nvswitch_ids) + list(leaf_ids) + list(spine_ids)
    lines = [f"{gpus + servers + leaves + spines} {gpus_per_server} {servers} {leaves + spines} "
             f"{len(links)} {gpu_type}",
             " ".join(map(str, switch_ids))]
    for src, dst, gbps, ms in links:
        lines.append(f"{src} {dst} {gbps}Gbps {ms:.6f}ms 0")
    return "\n".join(lines) + "\n"


def leaf_spine_ids(servers, gpus_per_server, spines):
    """Return (first_leaf_id, first_spine_id) for the generated topology."""
    gpus = servers * gpus_per_server
    return gpus + servers, gpus + servers + servers


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--servers", type=int, default=4)
    p.add_argument("--gpus-per-server", type=int, default=4)
    p.add_argument("--spines", type=int, default=4)
    p.add_argument("--uplink-gbps", type=int, default=200)
    p.add_argument("--gpu-nic-gbps", type=int, default=200)
    p.add_argument("--nvlink-gbps", type=int, default=2400)
    p.add_argument("--slow", nargs="*", default=[],
                   help="Leaf:Spine:Gbps triples, e.g. 16:20:50")
    p.add_argument("-o", "--output", type=Path, required=True)
    a = p.parse_args()
    slow = {}
    for item in a.slow:
        leaf, spine, gbps = item.split(":")
        slow[(int(leaf), int(spine))] = int(gbps)
    text = generate(a.servers, a.gpus_per_server, a.spines, a.uplink_gbps,
                    a.gpu_nic_gbps, slow, a.nvlink_gbps)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(text)
    print(f"{a.output}: {text.splitlines()[0]}")


if __name__ == "__main__":
    main()
