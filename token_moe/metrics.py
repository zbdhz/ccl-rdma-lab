"""Read only completed runs. Pair by frozen inputs and physical fabric."""

import csv
import json
import math
import statistics as st
import shlex
from collections import defaultdict, Counter

from .routes import OUT
from .analysis import overlap, distributions, settings


def table(path, rows, columns=None):
    with path.open("w", newline="") as f:
        if not rows and not columns:
            return
        writer = csv.DictWriter(f, fieldnames=columns or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def read(d, name):
    with (d / (name + ".csv")).open() as f:
        yield from csv.DictReader(f)


def cv(values):
    return st.pstdev(values) / st.mean(values) if sum(values) else None


def diagnostic(d, c):
    # Counts at downstream switch ports only. A packet can contribute at
    # multiple bottlenecks. These are never summed as end-to-end goodput.
    ports = {}
    g = c["world_size"]
    h = g // c["ranks_per_server"]
    group = h // c["servers_per_leaf"] + c["spines_per_plane"]
    for row in read(d, "ports"):
        a, b = int(row["node"]), int(row["peer"])
        if a >= g + h and (b < g or (a - g - h) % group >= group - c["spines_per_plane"]):
            ports[a, int(row["actual_ifindex"])] = int(row["rate_bps"]) // 10**9
    stats = defaultdict(Counter)
    with (d / "queues.csv").open() as f:
        next(f)
        for line in csv.reader(f):
            r, t, node, i, arr, dep, busy, peak, sources, ce = map(int, line)
            rate = ports.get((node, i))
            if not rate:
                continue
            v = stats[r]
            v["ce"] += ce
            v["peak"] = max(peak, v["peak"])
            v["active_windows"] += arr > 0
            v["overloaded"] += sources >= 2 and arr * 8 > rate * c["bin_ns"]
    with (d / "pfc.txt").open() as f:
        pauses = 0
        duration = 0
        since = {}
        for line in f:
            t, a, _, i, event = map(int, line.split())
            if event:
                pauses += 1
                since.setdefault((a, i), t)
            elif (a, i) in since:
                duration += t - since.pop((a, i))
    return stats, pauses, duration


def summaries(d):
    m = json.loads((d / "manifest.json").read_text())
    info = json.loads((d / "invocation.json").read_text())
    c = m["config"]
    stats, pauses, pause_ns = diagnostic(d, c)
    stages = list(read(d, "stages"))
    loads = defaultdict(lambda: [0] * c["planes"])
    blocks = Counter()
    dest = defaultdict(Counter)
    for x in read(d, "planes"):
        r = int(x["round"])
        loads[r][int(x["plane"])] += int(x["wire_bytes"])
        blocks[r] += int(x["blocks"])
    for x in read(d, "matrix"):
        if x["stage"] == "D":
            dest[int(x["round"])][int(x["dst"])] += int(x["bytes"])
    base = {
        k: c[k]
        for k in (
            "world_size",
            "profile",
            "policy",
            "transport",
            "planes",
            "tokens_per_rank",
            "top_k",
            "seed",
            "fault_profile",
            "notify_ns",
        )
    }
    with (d / "results.csv").open() as f:
        next(f)
        for r in range(c["rounds"]):
            D, C = stages[2 * r : 2 * r + 2]
            start = int(D["start_ns"])
            n = int(D["original_tokens"])
            latency = sorted(int(next(f).rsplit(",", 1)[1]) - start for _ in range(n))
            elapsed = int(C["done_ns"]) - start
            v = stats[r]
            yield dict(
                base,
                run_id=d.name,
                round=r,
                D_us=(int(D["done_ns"]) - start) / 1000,
                FFN_us=(int(C["start_ns"]) - int(D["done_ns"])) / 1000,
                C_us=(int(C["done_ns"]) - int(C["start_ns"])) / 1000,
                round_us=elapsed / 1000,
                tokens_s=n * 1e9 / elapsed,
                D_bytes=int(D["unique_bytes"]),
                C_bytes=int(C["unique_bytes"]),
                D_wire=int(D["wire_bytes"]),
                C_wire=int(C["wire_bytes"]),
                blocks=blocks[r],
                p50_us=latency[math.ceil(n * 0.5) - 1] / 1000,
                p95_us=latency[math.ceil(n * 0.95) - 1] / 1000,
                p99_us=latency[math.ceil(n * 0.99) - 1] / 1000,
                plane_cv=cv(loads[r]),
                peak_queue_B=v["peak"],
                overloaded_port_windows=v["overloaded"],
                active_port_windows=v["active_windows"],
                ce=v["ce"],
                pfc_run=pauses,
                pause_port_ns_run=pause_ns,
                wall_s_run=info["wall_s"],
                rss_kib_run=info["rss_kib"],
                routes_sha=m["hashes"]["routes.csv"],
                hot_dst=max(dest[r], key=dest[r].get, default=None),
            )


def pairkey(d):
    m = json.loads((d / "manifest.json").read_text())
    config = {
        k: v
        for k, v in m["config"].items()
        if k not in ("policy", "dispatch", "routing", "combine", "name")
    }
    binary = json.loads((d / "invocation.json").read_text())["binary_sha"]
    return (
        json.dumps(config, sort_keys=True),
        binary,
        *(
            m["hashes"][x]
            for x in ("routes.csv", "placement.csv", "topology.txt", "faults.csv", "SimAI.conf")
        ),
    )


def report(path):
    data = json.loads(path.read_text())
    out = path.parent
    pairs = defaultdict(dict)
    raw = []
    overlaps = []
    missing = []
    for x in data["runs"]:
        d = OUT / x.get("run_id", "")
        if x["status"] != "PASS":
            missing.append(
                (x.get("run_id", x["config"]["policy"]), x["status"], x.get("error", ""))
            )
            continue
        if json.loads((d / "validation.json").read_text())["status"] != "PASS":
            raise ValueError(d)
        rows = list(summaries(d))
        raw.extend(rows)
        overlaps.extend(overlap(d))
        pairs[pairkey(d)][rows[0]["policy"]] = rows
    diffs = []
    for key, group in pairs.items():
        for baseline, opt in [
            ("S0", "S4"),
            ("S0", "S1"),
            ("S0", "S2"),
            ("S3", "S4"),
            ("S1", "S3"),
            ("S2", "S3"),
            ("M0", "M3"),
            ("M2", "M3"),
            ("M1", "M3"),
            ("M0", "M1"),
            ("M1", "M2"),
            ("FIFO", "S4"),
            ("pair_rr", "M3"),
            ("chunk_hash", "M3"),
            ("no_shift", "S3"),
            ("no_sort", "S3"),
            ("unlimited", "S3"),
        ]:
            if baseline not in group or opt not in group:
                continue
            a, b = group[baseline], group[opt]
            rec = {
                k: a[0][k]
                for k in (
                    "world_size",
                    "profile",
                    "transport",
                    "tokens_per_rank",
                    "top_k",
                    "seed",
                    "routes_sha",
                )
            }
            rec.update(settings=settings(json.loads(key[0])))
            rec.update(
                base=baseline, opt=opt, base_id=a[0]["run_id"], opt_id=b[0]["run_id"], rounds=len(a)
            )
            for name in ["D_us", "C_us", "round_us"]:
                x, y = (st.mean(r[name] for r in rows) for rows in (a, b))
                rec.update(
                    {name + "_base": x, name + "_opt": y, name + "_drop_pct": 100 * (x - y) / x}
                )
            diffs.append(rec)
    ranges = list(distributions(diffs))
    table(out / "seed_statistics.csv", ranges)
    table(out / "overlap.csv", overlaps)
    table(out / "paired.csv", diffs)
    table(out / "summary.csv", raw)
    from .plots import figures

    if raw:
        figures(out, raw)
    with (out / "report.md").open("w") as f:
        f.write(
            "# Token AlltoAllV 仿真结果\n\n合成工作负载，未校准。控制事件仅模拟提交前隔离。时延降幅按各 seed 的轮均值计算，负数表示退化。\n\n"
        )
        f.write("复现命令\n\n```bash\npython3 " + shlex.join(data["argv"]) + "\n```\n\n")
        f.write(
            f"通过 {len(data['runs'])-len(missing)} 个进程，共 {len(raw)} 轮。另有 {len(missing)} 个未通过或待运行进程。\n\n"
        )
        for run, status, error in missing:
            f.write(f"- {run} {status} {error}\n")
        f.write(
            "\n|卡数|输入|模式|seed|策略|Dispatch 降幅 %|Combine 降幅 %|整轮降幅 %|\n|---|---|---|---|---|---:|---:|---:|\n"
        )
        for v in diffs:
            f.write(
                "|{world_size}|{profile}|{transport}|{seed}|{opt} 对 {base}|{D_us_drop_pct:.2f}|{C_us_drop_pct:.2f}|{round_us_drop_pct:.2f}|\n".format(
                    **v
                )
            )
        if ranges:
            f.write(
                "\n## 配对种子分布\n\n表内为时延降幅的中位数和最小至最大值，单位为 %。五个及以上种子的整组重采样区间见 seed_statistics.csv。\n\n"
            )
            f.write("|输入|策略|种子数|Dispatch|Combine|整轮|\n|---|---|---:|---:|---:|---:|\n")
            for v in ranges:
                cells = [
                    f"{v[k+'_median_pct']:.2f} [{v[k+'_min_pct']:.2f}, {v[k+'_max_pct']:.2f}]"
                    for k in ("D_us", "C_us", "round_us")
                ]
                f.write(
                    f"|{v['world_size']} {v['profile']} {v['transport']}|{v['opt']} 对 {v['base']}|{v['seeds']}|"
                    + "|".join(cells)
                    + "|\n"
                )
        if not diffs:
            f.write("\n暂无严格配对。绝对时间见 summary.csv。\n")
    print(out / "report.md", flush=True)
    return any(
        x["status"] != "PASS"
        and not (x["status"] == "TIMEOUT" and x["config"]["fault_profile"] == "Fall_timeout")
        for x in data["runs"]
    )
