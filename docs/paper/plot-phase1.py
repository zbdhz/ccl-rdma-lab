"""Draw the fixed-decrease sweep using the checked-in mean times."""
from pathlib import Path
import csv

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator

ROOT = Path(__file__).resolve().parent
with (ROOT / "data/phase1-means.csv").open() as source:
    data = {(r["scenario"], r["mode"]): float(r["mean_us"])
            for r in csv.DictReader(source) if r["size_mib"] == "16"}

families = {f.name for f in font_manager.fontManager.ttflist}
font = next((f for f in ("Noto Sans CJK SC", "Noto Sans CJK JP", "Microsoft YaHei", "SimHei")
             if f in families), "sans-serif")
plt.rcParams.update({"font.family": font, "font.size": 10})
ink, muted = "#193449", "#556879"
styles = [("fixed", "无条件固定", "#B54321", "o"),
          ("gated", "满足迁流条件后固定", "#007A7E", "s")]
fig, axes = plt.subplots(2, 2, figsize=(11.6, 7.3))
fig.subplots_adjust(left=.08, right=.96, bottom=.125, top=.77, wspace=.24, hspace=.53)
fig.text(.035, .93, "固定降速幅度对集合通信耗时的影响", fontsize=18, weight="bold", color=ink)
fig.text(.035, .878, "纵轴为完成时间（µs），越低越好。横轴为保留的 DCQCN 原降幅，100% 对应仅选路。", color=muted, fontsize=11)
for ax, (key, title) in zip(axes.flat, [("fixed", "固定热点 · AllToAll"), ("overlap", "两批热点 · AllToAll"),
                                        ("ring", "异速链路 · Ring AllReduce"), ("tight", "对称 50 Gbps 低阈值 · AllToAll")]):
    ax.set_title(title, loc="left", color=ink, fontsize=12, weight="bold", pad=10)
    ax.axhline(data[key, "eecn-joint"], color="#6851AA", ls="--", lw=1.8)
    for kind, label, color, marker in styles:
        x = [25, 50, 75, 100]
        y = [data[key, f"ecn-{kind}-{i}"] for i in x]
        ax.plot(x, y, lw=2.3, color=color, marker=marker, ms=6, markeredgewidth=1.6,
                markerfacecolor=color if kind == "fixed" else "white")
    ax.margins(x=.055, y=.14)
    ax.set_xticks(x, [f"{i}%" for i in x])
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#DBE4EA", linewidth=.8)
    ax.tick_params(length=0, pad=6, colors=muted)
    for spine in ax.spines.values():
        spine.set_visible(False)
handles = [Line2D([0], [0], color=c, lw=2, marker=m, label=label,
                  markerfacecolor=c if k == "fixed" else "white", markeredgewidth=1.6)
           for k, label, c, m in styles]
handles.append(Line2D([0], [0], color="#6851AA", ls="--", lw=2, label="按拥塞覆盖率自适应"))
fig.legend(handles=handles, ncol=3, loc="center right", bbox_to_anchor=(.98, .831), frameon=False)
fig.text(.035, .031, "每个点为 5 个轮询起点的均值。每 rank 16 MiB，AllToAll 取前台 QP 完成跨度，Ring 取 rank 0 通信时间。各图纵轴范围不同。", color=muted, fontsize=9.5)
(ROOT / "figures").mkdir(exist_ok=True)
fig.savefig(ROOT / "figures/phase1-sweep.png", dpi=170)
