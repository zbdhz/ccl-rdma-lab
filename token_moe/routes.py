"""Freeze the expert choices independently of transport and scheduling."""

import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path

from .topology import topology

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results/token-a2av"
POLICIES = "S0 S1 S2 S3 S4 M0 M1 M2 M3 MF no_sort no_shift unlimited FIFO pair_rr chunk_hash strict".split()


def resolve(**given):
    n = given.get("world_size", 64)
    g = 4 if n <= 12 else 8
    p = given.get("policy", "S0")
    planes = 4 if p.startswith("M") or p in ("pair_rr", "chunk_hash") else 1
    k = given.get("top_k", 4 if g == 4 else 8)
    c = dict(
        schema=1,
        name="token",
        world_size=n,
        ep_size=n,
        experts=n,
        ranks_per_server=g,
        top_k=k,
        tokens_per_rank=64,
        rounds=4,
        warmup_rounds=0,
        profile="U1",
        transport="receiver_pxn",
        policy=p,
        planes=planes,
        seed=11,
        servers_per_leaf={256: 4, 1024: 8}.get(n, 1),
        spines_per_plane=2 if g == 4 else 8,
        total_nic_gbps=200,
        chunk_cap_tokens=2,
        window_per_rank=8,
        visibility="token",
        dispatch_bytes=7176 + 8 * k,
        combine_bytes=7176,
        fault_profile="none",
        trace_level="aggregate" if n >= 256 else "full",
        bin_ns=1000,
        scan_channels=8,
        scan_ns=1,
        reorder_ns=10,
        gather_ns=10,
        post_ns=40,
        local_gbps=2400,
        local_delay_ns=50,
        ffn_start_ns=200,
        ffn_slot_ns=100,
        reduce_cores=32,
        local_cores=4,
        reduce_start_ns=100,
        reduce_input_ns=50,
        initial_ns=1000,
        jitter_ns=0,
        delayed_rank=-1,
        delay_ns=0,
        hot_sources=4,
        buffer_mib=32,
        oversubscription=1,
        notify_ns=10000,
        probe_ns=50000,
        rebuild_ns=50000,
        watchdog_ns=1000000000,
    )
    for key, v in given.items():
        if key in c and (
            not isinstance(v, type(c[key]))
            or isinstance(v, bool)
            or isinstance(v, str)
            and ("\n" in v or "\r" in v)
        ):
            raise ValueError("invalid " + key)
    if given.keys() - c.keys():
        raise ValueError(given.keys() - c.keys())
    c.update(given)
    if (
        n not in (8, 12, 64, 256, 1024)
        or n != c["ep_size"]
        or n != c["experts"]
        or c["ranks_per_server"] != g
        or not 1 <= k <= min(n, 60)
        or c["dispatch_bytes"] != 7176 + 8 * k
        or not 0 <= c["seed"] < 2**30
        or c["fault_profile"]
        not in ("none", "F0", "Fnear", "Fremote", "Fplane", "Fall", "Fall_timeout")
        or (c["fault_profile"] != "none" and p != "MF")
        or p not in POLICIES
        or planes != c["planes"]
        or c["total_nic_gbps"] != 200
        or c["schema"] != 1
        or c["warmup_rounds"]
        or c["transport"] not in ("receiver_pxn", "direct", "mixed")
        or c["visibility"] not in ("token", "chunk")
        or c["trace_level"] not in ("aggregate", "full")
        or c["profile"] not in "G1 GM GL G2 G3 U0 U1 H1 H2 L1 LM F1".split()
        or c["local_cores"] not in range(1, c["reduce_cores"])
        or c["profile"] == "G2"
        and (n != 8 or k != 8)
        or c["profile"] == "G3"
        and (n != 64 or k != 3 or c["tokens_per_rank"] != 1)
        or c["profile"] == "H2"
        and c["rounds"] < 4
        or c["profile"] in ("L1", "LM", "F1")
        and (k != 8 or n < 64)
        or c["profile"] == "U0"
        and (k != 1 or c["tokens_per_rank"] != n - 1 or c["transport"] != "direct")
        or c["profile"] in ("G1", "GL", "GM")
        and (k != 4 or n != (12 if c["profile"] == "GM" else 8) or c["tokens_per_rank"] != 1)
        or any(
            type(v) != int or v < 0
            for key, v in c.items()
            if not isinstance(v, str) and key != "delayed_rank"
        )
        or any(
            c[key] <= 0
            for key in "rounds bin_ns tokens_per_rank scan_channels window_per_rank chunk_cap_tokens post_ns servers_per_leaf spines_per_plane local_gbps combine_bytes oversubscription".split()
        )
    ):
        raise ValueError(f"invalid configuration {c}")
    c.update(
        dispatch="D0" if p in ("S0", "S2", "M0") else "D1",
        combine=(
            "FIFO"
            if p == "FIFO"
            else (
                "strict"
                if p == "strict"
                else (
                    "C0"
                    if p in ("S0", "S1", "S2", "S3", "M0", "no_sort", "no_shift", "unlimited")
                    else "C1"
                )
            )
        ),
        routing="ecmp" if p in ("S0", "S1", "M0") else "dip",
        network_seed=c["seed"] + 100003,
        jitter_seed=c["seed"] + 200003,
    )
    return c


def choices(c, rng, r, src, i):
    n, g, k, f = (c[x] for x in ("world_size", "ranks_per_server", "top_k", "profile"))
    if f == "G2":
        return list(range(8))
    if f == "G3":
        return [8 * h for h in range(4) if h != src // 8] if src < 32 else [0, 8, 16]
    if f.startswith("G"):
        return dict(G1=[0, 1, 4, 5], GM=[0, 4, 5, 8], GL=[0, 1, 2, 3])[f]
    if f == "U0":
        return [i + (i >= src)]
    if f.startswith("H"):
        h = n // 8
        start = (c["seed"] + (r if f == "H2" else 0)) * h % n
        # Remaining mass per population, with rejection only within that population.
        a, b = h, n - h
        out = []
        for _ in range(k):
            hot = rng.randrange(a * (n - h) + b * h) < a * (n - h)
            while True:
                x = (start + (rng.randrange(h) if hot else rng.randrange(h, n))) % n
                if x not in out:
                    break
            out.append(x)
            a -= hot
            b -= not hot
        return out
    if f.startswith("L"):
        counts = [2, 3, 3] if f == "L1" else [2, 3, 2, 1]
        servers = [src // g] + rng.sample(
            [s for s in range(n // g) if s != src // g], len(counts) - 1
        )
        return [s * g + j for s, count in zip(servers, counts) for j in rng.sample(range(g), count)]
    if (
        f == "F1"
        and src % g == 0
        and 1 <= src // g <= c["hot_sources"]
        and i < c["tokens_per_rank"] // 4
    ):
        return [0] + rng.sample(range(1, n), k - 1)
    return rng.sample(range(n), k)


def routes(d, c):
    n = c["world_size"]
    (d / "placement.csv").write_text("expert,exec_rank\n" + "".join(f"{i},{i}\n" for i in range(n)))
    with (d / "routes.csv").open("w") as out:
        out.write(
            "round,layer,origin,token_idx,input_order,slot,expert,exec_rank,weight_q,ready_ns\n"
        )
        for r in range(c["rounds"]):
            rng = random.Random(f"{c['seed']}/{r}")
            jitter = random.Random(f"{c['jitter_seed']}/{r}")
            for src in range(1 if c["profile"] in ("G1", "GM", "GL", "G2") else n):
                t = c["initial_ns"] + jitter.randint(0, c["jitter_ns"])
                for i in range(c["tokens_per_rank"]):
                    for j, x in enumerate(choices(c, rng, r, src, i)):
                        out.write(f"{r},0,{src},{i},{i},{j},{x},{x},{1<<j},{t}\n")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def plan(d, c, events=()):
    d.mkdir(parents=True, exist_ok=False)
    topology(d, c, ROOT)
    routes(d, c)
    (d / "faults.csv").write_text(
        "t_ns,scope,source,dip,plane,event,epoch\n"
        + "".join(",".join(map(str, row)) + "\n" for row in events)
    )
    write(d / "resolved_config.json", c)
    (d / "plan.txt").write_text(
        "run_id=" + d.name + "\n" + "".join(f"{k}={v}\n" for k, v in c.items())
    )
    versions = {
        repo: subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT / repo, text=True
        ).strip()
        for repo in (".", "SimAI", "SimAI/SimCCL", "SimAI/ns-3-alibabacloud")
    }
    write(
        d / "manifest.json",
        dict(
            run_id=d.name,
            versions=versions,
            synthetic=True,
            pfc_extra_headroom_bytes=36256,
            python=sys.version,
            hashes={x.name: digest(x) for x in sorted(d.iterdir())},
            config=c,
        ),
    )
