"""Paired tests. Recovery schedules are frozen from a fault-free reference."""

import csv
from .routes import resolve

MAIN = "S0 S4 M0 M2 M3".split()
MECH = (
    "S0 S1 S2 S3 S4 M0 M1 M2 M3 no_sort no_shift unlimited FIFO pair_rr chunk_hash strict".split()
)


def suite(name, seed):
    if name == "fault64":
        # Short, paired control experiments separate from the 5 ms delay sweep.
        base = dict(world_size=64, profile="H2", seed=seed)
        yield resolve(**base, policy="M3")
        for f in ("F0", "Fnear", "Fremote", "Fplane", "Fall", "Fall_timeout"):
            yield resolve(
                **base, policy="MF", fault_profile=f, notify_ns=10_000 if f == "Fremote" else 0
            )
    elif name == "golden":
        for profile, n, k, b, p, r in [
            ("G1", 8, 4, 1, "S0", 1),
            ("GM", 12, 4, 1, "S4", 1),
            ("G2", 8, 8, 7, "M2", 4),
            ("G2", 8, 8, 7, "M3", 4),
            ("G3", 64, 3, 1, "S4", 1),
        ]:
            yield resolve(
                profile=profile,
                world_size=n,
                top_k=k,
                tokens_per_rank=b,
                rounds=r,
                policy=p,
                transport="mixed" if profile == "GM" else "receiver_pxn",
                seed=seed,
            )
    elif name == "mechanism64":
        for profile in ["U1", "H1", "L1", "F1"]:
            for p in MECH:
                yield resolve(profile=profile, policy=p, seed=seed)
    elif name == "capacity":
        for b in (4, 16, 64):
            for n, p in [(256, "M0"), (1024, "S0"), (1024, "M0")]:
                yield resolve(world_size=n, tokens_per_rank=b, rounds=1, policy=p, seed=seed)
    elif name in ("preview1024", "main1024"):
        for f in ["H2"] if name == "preview1024" else ["H2", "U1"]:
            for p in MAIN:
                yield resolve(world_size=1024, profile=f, policy=p, seed=seed)
    elif name == "coverage":
        for p in ("S0", "M3"):
            if seed == 11:
                yield resolve(
                    world_size=1024,
                    profile="U0",
                    top_k=1,
                    tokens_per_rank=1023,
                    transport="direct",
                    policy=p,
                    rounds=1,
                    seed=seed,
                )
        for n in (64, 1024):
            for p in ["S3", "S4"]:
                yield resolve(world_size=n, profile="L1", policy=p, seed=seed)
            for p in ["M0", "M3"]:
                yield resolve(world_size=n, profile="LM", transport="mixed", policy=p, seed=seed)
                if n == 64:
                    yield resolve(profile="LM", transport="direct", policy=p, seed=seed)
    elif name == "fault":
        for n in (64, 1024):
            base = dict(world_size=n, profile="H2", seed=seed)
            yield resolve(**base, policy="M3")
            if n == 64:
                yield resolve(**base, policy="M3", rounds=26, trace_level="aggregate")
            if n == 64:
                for f in ("F0", "Fnear", "Fplane", "Fall", "Fall_timeout"):
                    yield resolve(**base, policy="MF", fault_profile=f, notify_ns=0)
            for delay in [0, 10000, 100000, 1000000, 5000000] if n == 64 else [10000]:
                yield resolve(
                    **base,
                    policy="MF",
                    fault_profile="Fremote",
                    notify_ns=delay,
                    rounds=26 if n == 64 else 4,
                    trace_level="aggregate",
                )
    elif name == "sensitivity":
        for p in ("S0", "S4", "M0", "M3"):
            for params in (
                [{"tokens_per_rank": b} for b in [16, 64, 128]]
                + [{"chunk_cap_tokens": b} for b in [1, 4, 8]]
                + [{"window_per_rank": w} for w in [1, 4, 16]]
                + [dict(reduce_start_ns=ns, reduce_input_ns=ns // 2) for ns in (50, 200)]
                + [
                    dict(oversubscription=2),
                    dict(reorder_ns=0, gather_ns=0),
                    dict(combine_bytes=14344),
                    dict(bin_ns=500),
                    dict(bin_ns=2000),
                    dict(buffer_mib=8 if p.startswith("M") else 32),
                ]
            ):
                yield resolve(profile="H1", policy=p, seed=seed, **params)
    else:
        raise ValueError("unknown suite " + name)


def timeline(c, ref):
    fault = c["fault_profile"]
    if fault in ("none", "F0"):
        return []
    with (ref / "stages.csv").open() as f:
        stage = next(x for x in csv.DictReader(f) if x["round"] == "1" and x["stage"] == "D")
    start = int(stage["start_ns"])
    t = start + (int(stage["done_ns"]) - start) * 3 // 10
    # Remote destination is fixed by the reference demand before the experiment.
    demand = [0] * c["world_size"]
    with (ref / "matrix.csv").open() as f:
        for row in csv.reader(f):
            if row[0] == "1" and row[1] == "D":
                demand[int(row[3])] += int(row[5])
    dst = demand.index(max(demand)) if fault == "Fremote" else -1
    src = 0 if fault == "Fnear" else -1
    p = -1 if fault.startswith("Fall") else 3
    notification = t + c["notify_ns"]
    # The outage interval is shared across all Fremote notification policies.
    repair = t + (5200000 if fault == "Fremote" and c["rounds"] == 26 else 100000)
    if repair < notification:
        raise ValueError("notification after repair")
    changes = [(t, "failure", 0), (notification, "isolate", 1)]
    if fault != "Fall_timeout":
        changes.extend(
            [
                (repair, "repair", 2),
                (repair, "probe", 2),
                (repair + c["probe_ns"], "rebuild", 3),
                (repair + c["probe_ns"] + c["rebuild_ns"], "healthy", 4),
            ]
        )
    return [(at, fault, src, dst, p, what, epoch) for at, what, epoch in changes]
