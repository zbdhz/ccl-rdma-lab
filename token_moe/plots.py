"""Reproducible figures, using only measured values, with data beside each plot."""

import json
from collections import Counter, defaultdict
from itertools import groupby
from .metrics import table, read
from .routes import OUT


def figures(out, raw):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    folder = out / "figures"
    folder.mkdir(exist_ok=True)

    def save(fig, key, values):
        table(folder / f"figure_{key}.csv", values)
        fig.suptitle("Synthetic simulation | physical planes | uncalibrated", fontsize=10)
        fig.tight_layout()
        fig.savefig(folder / f"figure_{key}.png", dpi=140)
        plt.close(fig)

    sample = next(
        (x for x in raw if x["planes"] == 4 and (OUT / x["run_id"] / "windows.csv").exists()),
        raw[0],
    )
    d = OUT / sample["run_id"]
    n = sample["world_size"]
    g = 4 if n <= 12 else 8
    counts = Counter()
    for x in read(d, "matrix"):
        if x["round"] != "0":
            break
        counts[x["stage"], int(x["src"]) // g, int(x["dst"]) // g] += int(x["bytes"])
    fig, axes = plt.subplots(1, 2, figsize=(9, 4))
    vals = []
    for s, ax in zip("DC", axes):
        image = [[counts[s, a, b] for b in range(n // g)] for a in range(n // g)]
        for a, row in enumerate(image):
            for b, value in enumerate(row):
                vals.append(dict(run_id=d.name, stage=s, src=a, dst=b, bytes=value))
        fig.colorbar(
            ax.imshow(image, vmin=0, vmax=max(counts.values(), default=1), cmap="viridis"), ax=ax
        )
        ax.set(
            title=f"{s} payload (B), round 0", xlabel="Destination server", ylabel="Source server"
        )
    save(fig, "1_matrix", vals)

    if (d / "windows.csv").exists():
        values = []
        for x in read(d, "windows"):
            if int(x["round"]) > 0:
                break
            if x["stage"] == "D" and x["kind"] == "hot_src":
                values.append(dict(x, run_id=d.name))
        if values:
            fig, (ax, queue_ax) = plt.subplots(2, 1, sharex=True, figsize=(10, 6))
            times = sorted({int(x["t_ns"]) for x in values})
            delta = json.loads((d / "resolved_config.json").read_text())["bin_ns"]
            sources = Counter()
            rates = Counter()
            for x in values:
                sources[x["id"]] += int(x["bytes"])
                rates[int(x["t_ns"]), x["id"]] += 8 * int(x["bytes"]) / delta
            top = [x for x, _ in sources.most_common(8)]
            times = list(range(times[0], times[-1] + delta, delta))
            ys = [[rates[t, a] for t in times] for a in top]
            ys.append([sum(rates[t, a] for a in sources if a not in top) for t in times])
            ax.stackplot([t / 1000 for t in times], *ys, labels=top + ["others"], step="post")
            ax.axhline(200, color="k", ls=":")
            ax.legend(ncol=5, fontsize=7)
            ax.set(
                title="Dispatch to preselected hot rank " + values[0]["hot_rank"],
                xlabel="Simulation time (us)",
                ylabel="New contiguous payload (Gbps)",
            )
            hot = values[0]["hot_rank"]
            access = {
                (x["node"], x["actual_ifindex"])
                for x in read(d, "ports")
                if x["role"] == "access" and x["peer"] == hot
            }
            queued = []
            for x in read(d, "queues"):
                if x["round"] != "0" or int(x["t_ns"]) > times[-1]:
                    break
                if (x["node"], x["port"]) in access:
                    queued.append(dict(x, run_id=d.name))
            for node, port in sorted(access):
                peak = {
                    int(x["t_ns"]): int(x["peak_bytes"])
                    for x in queued
                    if x["node"] == node and x["port"] == port
                }
                queue_ax.plot(
                    [t / 1000 for t in times],
                    [peak.get(t, float("nan")) / 1e3 for t in times],
                    label=f"{node}/{port}",
                )
            queue_ax.legend(ncol=4)
            queue_ax.set(xlabel="Simulation time (us)", ylabel="Enqueue peak (kB)")
            table(folder / "figure_2_queue.csv", queued)
            save(fig, "2_hot", values)

    fig, ax = plt.subplots(figsize=(10, 4))
    values = []
    for x in read(d, "token_events"):
        if x["round"] != "0":
            break
        if (
            x["origin"] == "0"
            and int(x["token_idx"]) < 2
            and x["event"] in ("partial", "flag", "reduce", "merge", "final_start", "final")
        ):
            values.append(dict(x, run_id=d.name))
    for label in sorted({x["event"] for x in values}):
        selected = [x for x in values if x["event"] == label]
        ax.scatter(
            [int(x["t_ns"]) / 1000 for x in selected],
            [int(x["token_idx"]) for x in selected],
            label=label,
            alpha=0.7,
        )
    ax.set(
        title="Combine events at origin 0, round 0",
        xlabel="Simulation time (us)",
        ylabel="Token index",
    )
    ax.legend(ncol=3)
    save(fig, "3_combine", values)

    if (d / "service.csv").exists():
        compare = [
            x
            for x in raw
            if x["round"] == 0
            and x["policy"] in ("S3", "FIFO", "S4")
            and x["profile"] == sample["profile"]
            and x["seed"] == sample["seed"]
            and x["world_size"] == sample["world_size"]
            and x["routes_sha"] == sample["routes_sha"]
        ]
        compare = compare[:3] or [sample]
        fig, panels = plt.subplots(len(compare), 1, squeeze=False, figsize=(11, 3 * len(compare)))
        timeline = []
        for axis, config in zip(panels[:, 0], compare):
            run = OUT / config["run_id"]
            start = int(next(s for s in read(run, "stages") if s["stage"] == "C")["start_ns"])
            bands = defaultdict(list)
            for x in read(run, "service"):
                if x["round"] != "0":
                    break
                if x["rank"] != "0" or x["kind"] == "D":
                    continue
                band = int(x["peer_or_core"]) if x["resource"] == "AIV" else 33
                a, b = int(x["start_ns"]), int(x["end_ns"])
                bands[band, x["kind"]].append(((a - start) / 1000, (b - a) / 1000))
            for x in read(run, "injection"):
                if x["round"] != "0":
                    break
                if x["stage"] == "C" and x["src"] == "0":
                    bands[35 + int(x["plane"]), "NIC"].append(
                        ((int(x["t_ns"]) - start) / 1000, int(x["duration_ns"]) / 1000)
                    )
            colors = {
                "local": "#d97706",
                "remote": "#0891b2",
                "final": "#be185d",
                "C": "#475569",
                "NIC": "#166534",
            }
            labels = set()
            for (band, kind), spans in bands.items():
                axis.broken_barh(
                    spans,
                    (band, 1),
                    facecolors=colors[kind],
                    label=kind if kind not in labels else None,
                )
                labels.add(kind)
                timeline.extend(
                    dict(run_id=run.name, band=band, kind=kind, start_us=a, duration_us=b)
                    for a, b in spans
                )
            axis.set(ylabel=config["policy"] + " rank 0", xlabel="Since FFN end (us)")
            axis.legend(ncol=5, fontsize=7)
        save(fig, "3_resources", timeline)

    fig, axes = plt.subplots(
        3, 1, figsize=(max(10, len(set((x["profile"], x["policy"]) for x in raw)) * 0.45), 9)
    )
    for name, ax in zip(["D_us", "C_us", "round_us"], axes):
        series = defaultdict(list)
        for x in raw:
            key = f"{x['world_size']} {x['profile']} {x['policy']} {x['transport']}"
            series[key, x["seed"], x["run_id"]].append(x[name])
        for (key, seed, run), v in series.items():
            ax.scatter(key, sum(v) / len(v), s=18, c="#155e75")
        ax.set(ylabel=name)
        ax.tick_params(axis="x", labelrotation=80, labelsize=7)
    save(fig, "4_time", raw)

    fig, ax = plt.subplots(figsize=(8, 4))
    values = []
    for r, rows in groupby(read(d, "planes"), lambda x: int(x["round"])):
        total = Counter()
        for x in rows:
            total[int(x["plane"])] += int(x["wire_bytes"])
        for p, v in sorted(total.items()):
            values.append(dict(run_id=d.name, round=r, plane=p, wire_bytes=v))
    for p in range(sample["planes"]):
        xs = [x for x in values if x["plane"] == p]
        ax.plot(
            [x["round"] for x in xs],
            [x["wire_bytes"] / 1e6 for x in xs],
            marker="o",
            label=f"Plane {p}",
        )
    ax.set(xlabel="Round", ylabel="Source NIC data (MB)")
    ax.legend()
    save(fig, "5_planes", values)

    fault = next((x for x in raw if x["fault_profile"] not in ("none", "F0")), None)
    if fault:
        d = OUT / fault["run_id"]
        fig, ax = plt.subplots(figsize=(10, 4))
        windows = [x for x in read(d, "windows") if x["kind"] == "tx_plane"]
        for p in range(4):
            xs = [x for x in windows if int(x["id"]) == p]
            ax.scatter(
                [int(x["t_ns"]) / 1000 for x in xs],
                [int(x["bytes"]) for x in xs],
                s=2,
                label=f"Plane {p}",
            )
        markers = list(read(d, "recovery"))
        table(folder / "figure_6_events.csv", markers)
        for x in markers:
            ax.axvline(int(x["time_ns"]) / 1000, label=x["event"], lw=1, ls="--")
        ax.set(
            title="Control events only",
            xlabel="Simulation time (us)",
            ylabel="Transmitted bytes / window",
        )
        ax.legend(ncol=4, fontsize=7)
        save(fig, "6_fault", [dict(x, run_id=d.name) for x in windows])
