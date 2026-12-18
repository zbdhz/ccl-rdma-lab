"""Postprocessing of recorded events only. All intervals are half open."""

import csv
import json
import random
from collections import defaultdict
from statistics import median


def union(intervals):
    result = []
    for a, b in sorted(intervals):
        if b < a:
            raise ValueError("negative duration")
        if result and a <= result[-1][1]:
            result[-1][1] = max(result[-1][1], b)
        else:
            result.append([a, b])
    return result


def intersection(a, b):
    i = j = total = 0
    while i < len(a) and j < len(b):
        total += max(0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def overlap(d):
    if not (d / "service.csv").exists():
        return []
    local = defaultdict(list)
    nic = defaultdict(list)
    work = defaultdict(int)
    last = {}
    with (d / "service.csv").open() as f:
        for x in csv.DictReader(f):
            key = int(x["round"]), int(x["rank"])
            a, b = int(x["start_ns"]), int(x["end_ns"])
            core = key, x["resource"], x["peer_or_core"] if x["resource"] == "AIV" else None
            if a < last.get(core, 0):
                raise ValueError("resource overlap " + str(core))
            last[core] = b
            if x["resource"] == "AIV":
                work[key] += b - a
                if x["kind"] == "local":
                    local[key].append((a, b))
    with (d / "injection.csv").open() as f:
        for x in csv.DictReader(f):
            if x["stage"] == "C":
                start = int(x["t_ns"])
                nic[int(x["round"]), int(x["src"])].append((start, start + int(x["duration_ns"])))
    for key in sorted(work):
        a, b = union(local[key]), union(nic[key])
        total = sum(end - start for start, end in b)
        both = intersection(a, b)
        yield dict(
            run_id=d.name,
            round=key[0],
            rank=key[1],
            core_ns=work[key],
            local_busy_ns=sum(end - start for start, end in a),
            nic_busy_ns=total,
            overlap_ns=both,
            overlap_ratio=both / total if total and a else None,
            last_independent_local_ns=a[-1][1] if a else None,
        )


def distributions(diffs):
    """One independent sample per paired seed. Never pool packets or rounds."""
    groups = defaultdict(dict)
    fields = [
        "world_size",
        "profile",
        "transport",
        "tokens_per_rank",
        "top_k",
        "base",
        "opt",
        "rounds",
        "settings",
    ]
    for pair in diffs:
        seeds = groups[tuple(pair[k] for k in fields)]
        if pair["seed"] in seeds:
            raise ValueError("duplicate paired seed")
        seeds[pair["seed"]] = pair
    for group, seeds in groups.items():
        row = dict(zip(fields, group))
        row["seeds"] = len(seeds)
        for metric in ["D_us", "C_us", "round_us"]:
            values = [pair[metric + "_drop_pct"] for pair in seeds.values()]
            for stat, fn in [("median", median), ("min", min), ("max", max)]:
                row[metric + "_" + stat + "_pct"] = fn(values)
            low = high = None
            if len(values) >= 5:
                rng = random.Random(2026)
                boot = sorted(median(rng.choices(values, k=len(values))) for _ in range(10000))
                low, high = boot[250], boot[9749]
            row[metric + "_lo95_pct"] = low
            row[metric + "_hi95_pct"] = high
        yield row


def settings(config):
    ignore = {
        "name",
        "profile",
        "seed",
        "network_seed",
        "jitter_seed",
        "policy",
        "dispatch",
        "routing",
        "combine",
    }
    return json.dumps(
        {k: v for k, v in config.items() if k not in ignore}, sort_keys=True, separators=(",", ":")
    )
