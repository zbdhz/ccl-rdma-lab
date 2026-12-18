"""Independent per-token reference. Never consult a scheduler or its output for grouping."""

import csv
from itertools import groupby


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def reference(d, c):
    g = c["ranks_per_server"]
    with (d / "placement.csv").open() as f:
        placement = {int(x["expert"]): int(x["exec_rank"]) for x in csv.DictReader(f)}
    require(placement == dict(enumerate(range(c["world_size"]))), "placement")
    k = c["top_k"]
    b = c["tokens_per_rank"]
    ranks = 1 if c["profile"] in ("G1", "GM", "GL", "G2") else c["world_size"]
    count = 0
    with (d / "routes.csv").open() as f:
        next(f)
        for (r, layer, src, i), rows in groupby(
            (tuple(map(int, line.split(","))) for line in f), lambda x: x[:4]
        ):
            require(
                (r, layer, src, i) == (count // (ranks * b), 0, count // b % ranks, count % b),
                "token order",
            )
            count += 1
            slotset = set()
            expertset = set()
            byhost = {}
            for *_, order, j, e, x, w, t in rows:
                require(
                    placement[e] == x
                    and j not in slotset
                    and e not in expertset
                    and 0 <= j < k
                    and w == 1 << j
                    and order == i,
                    "invalid slot, weight or placement",
                )
                slotset.add(j)
                expertset.add(e)
                value = w * (1 + (e + src + i + r) % 7 if not c["profile"].startswith("G") else 1)
                byhost.setdefault(x // g, {}).setdefault(x, []).append((1 << j, value))
            require(len(slotset) == k, "missing slot")
            groups = {}
            for h, rankslots in byhost.items():
                for x, items in rankslots.items():
                    if h == src // g:
                        key = ("local", src)
                    elif c["transport"] == "direct" or (
                        c["transport"] == "mixed" and len(rankslots) == 1
                    ):
                        key = ("direct", x)
                    else:
                        key = ("pxn", h * g + src % g)
                    mask, total = groups.get(key, (0, 0))
                    groups[key] = (
                        mask + sum(a for a, _ in items),
                        total + sum(v for _, v in items),
                    )
            yield r, src, i, groups
    require(count == ranks * b * c["rounds"], "missing tokens")


def verify_result(groups, mask, value, k):
    require(
        mask == (1 << k) - 1 and value == sum(x[1] for x in groups.values()),
        "incorrect final reduction",
    )


def validate(d):
    """Check every remote copy in both directions, consuming one round at a time."""
    import json
    from collections import Counter
    from contextlib import ExitStack
    from .routes import digest

    m = json.loads((d / "manifest.json").read_text())
    c = m["config"]
    for name, h in m["hashes"].items():
        require(digest(d / name) == h, "changed " + name)
    with (d / "run.log").open() as log:
        require(sum("[token-a2av] enabled" in line for line in log) == 1, "entry")
    counts = Counter()
    last = 0
    with ExitStack() as stack:

        def rows(name):
            f = stack.enter_context((d / (name + ".csv")).open())
            next(f)
            return csv.reader(f)

        stages, results, blocks, loads = map(rows, ["stages", "results", "chunks", "planes"])
        block = next(blocks, None)
        with (d / "matrix.csv").open("w") as matrix:
            matrix.write("round,stage,src,dst,mode,copies,bytes\n")
            for r, items in groupby(reference(d, c), lambda x: x[0]):
                expected = {}
                pairs = Counter()
                for _, a, i, groups in items:
                    expected[a, i] = groups
                    for mode, b in groups:
                        if mode != "local":
                            pairs[a, b, mode] += 1
                stage = {}
                for s in ("D", "C"):
                    row = next(stages)
                    start, first, tx, rx, ack, end, rank, logical, wire, num, control = map(
                        int, row[3:]
                    )
                    require(
                        row[1:3] == [str(r), s]
                        and num == len(expected)
                        and start >= last
                        and end >= start
                        and (not logical or start <= first <= tx <= rx <= end and rx <= ack),
                        "stage timing",
                    )
                    require(
                        logical
                        == sum(pairs.values())
                        * c["dispatch_bytes" if s == "D" else "combine_bytes"],
                        "volume",
                    )
                    stage[s] = (start, end, ack, logical, wire)
                    last = end
                last = max(last, stage["D"][2], stage["C"][2])
                need = [set(), set()]
                for (a, i), gs in expected.items():
                    for mode, b in gs:
                        if mode != "local":
                            for entries in need:
                                entries.add((a, i, b, mode))
                for (a, b, mode), num in pairs.items():
                    matrix.write(f"{r},D,{a},{b},{mode},{num},{num*c['dispatch_bytes']}\n")
                    matrix.write(f"{r},C,{b},{a},{mode},{num},{num*c['combine_bytes']}\n")
                totals = Counter()
                seen = set()
                while block and int(block[0]) == r:
                    s = block[1]
                    src, dst = map(int, block[2:4])
                    a, b = (src, dst) if s == "D" else (dst, src)
                    ids = list(map(int, block[8].split("|")))
                    size, slot, p, iface, ready, post, first, tx, rx, ack = map(int, block[9:19])
                    require(
                        0 <= p < c["planes"]
                        and iface == p + 1 == int(block[20])
                        and int(block[24]) > 0,
                        "port",
                    )
                    require(
                        stage[s][0] <= ready <= post <= first <= tx <= rx <= ack <= stage[s][2]
                        and rx <= stage[s][1],
                        "chunk timing",
                    )
                    require(
                        size == len(ids) * c["dispatch_bytes" if s == "D" else "combine_bytes"]
                        and block[19] == "OK"
                        and (c["policy"] == "unlimited" or len(ids) <= c["chunk_cap_tokens"]),
                        "chunk",
                    )
                    key = (s, src, dst, block[4], int(block[6]))
                    require(key not in seen, "duplicate block")
                    seen.add(key)
                    for i in ids:
                        need[s == "C"].remove((a, i, b, block[4]))
                    totals[s, src, p] += size
                    counts["delivered"] += len(ids)
                    counts["chunks"] += 1
                    block = next(blocks, None)
                require(not any(need), "missing copies")
                for s in ("D", "C"):
                    wire = 0
                    for src in range(c["world_size"]):
                        for p in range(c["planes"]):
                            row = next(loads)
                            require(
                                row[:4] == [str(r), s, str(src), str(p)]
                                and int(row[4]) == totals[s, src, p],
                                "NIC accounting",
                            )
                            wire += int(row[5])
                    require(wire == stage[s][4], "wire size")
                counts["planned"] += sum(pairs.values()) * 2
                counts["tokens"] += len(expected)
                for _ in range(len(expected)):
                    rr, a, i, mask, value, t = map(int, next(results))
                    require(rr == r and stage["C"][0] <= t <= stage["C"][1], "final timing")
                    verify_result(expected.pop((a, i)), mask, value, c["top_k"])
            require(
                block is None and all(next(it, None) is None for it in (stages, results, loads)),
                "extra records",
            )
    return dict(
        status="PASS",
        missing_slots=0,
        duplicates=0,
        logical_byte_delta=0,
        dependency_violations=0,
        plane_violations=0,
        pending=0,
        timeout=False,
        **counts,
    )


def recovery_checks(d):
    """Independent absolute-time filter for ALL posts, including unaffected pairs."""
    with (d / "faults.csv").open() as f:
        schedule = list(csv.DictReader(f))
    isolates = [x for x in schedule if x["event"] == "isolate"]
    if not isolates:
        return {}
    from json import loads

    c = loads((d / "resolved_config.json").read_text())
    with (d / "recovery.csv").open() as f:
        recovery = list(csv.DictReader(f))
    epoch = -1
    for x in recovery:
        if x["event"] in ("isolate", "probe", "rebuild", "healthy"):
            require(int(x["epoch"]) > epoch, "stale recovery")
            epoch = int(x["epoch"])
    down = isolates[0]
    start = int(down["t_ns"])
    end = next((int(x["t_ns"]) for x in schedule if x["event"] == "healthy"), 10**30)
    a, b, p = (int(down[k]) for k in ("source", "dip", "plane"))
    planes = list(range(c["planes"]))
    affected = 0
    reuse = None
    with (d / "chunks.csv").open() as f:
        for row in csv.reader(f):
            if row[0] == "round":
                continue
            t = int(row[14])
            match = a in (-1, int(row[2])) and b in (-1, int(row[3]))
            active = planes
            if match and start <= t < end:
                active = [i for i in planes if p not in (i, -1)]
                affected += 1
            require(
                active and int(row[11]) == active[(int(row[5]) + int(row[6])) % len(active)],
                "wrong fault binding",
            )
            if match and t >= end and p in (-1, int(row[11])):
                reuse = t if reuse is None else min(reuse, t)
    return dict(
        affected_posts=affected,
        incorrect_isolations=0,
        reuse_ns=reuse,
        recovery_covered=reuse is not None and (affected > 0 or p == -1),
    )
