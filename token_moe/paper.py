"""Draw the two-load comparison from the archived, already paired trial records."""
import csv
from pathlib import Path
from statistics import median

from .routes import ROOT


def plot(directory: Path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    with (directory / "main-pairs.csv").open() as f:
        pairs = list(csv.DictReader(f))
    names = [("S0", "S4"), ("M0", "M3"), ("M2", "M3")]
    fig, axes = plt.subplots(2, 3, figsize=(11.5, 5.4), sharey=True)
    for i, (profile, caption) in enumerate([("H2", "H2   Moving hot set"), ("U1", "U1   Uniform")]):
        for j, (metric, label) in enumerate([("D", "Dispatch"), ("C", "Combine"), ("round", "Full round")]):
            ax = axes[i, j]
            for pos, (base, opt) in enumerate(names):
                rows = [r for r in pairs if (r["profile"], r["base"], r["opt"]) == (profile, base, opt)]
                if sorted(int(r["seed"]) for r in rows) != [11, 23, 37]:
                    raise ValueError("expected one pair per seed")
                values = [float(r[metric + "_us_drop_pct"]) for r in rows]
                m = median(values)
                color = "#00756e" if m >= 0 else "#bb421d"
                ax.plot([min(values), max(values)], [pos, pos], color=color, lw=1.5)
                ax.scatter(values, [pos - 0.04, pos, pos + 0.04], s=27, facecolors="white",
                           edgecolors=color, zorder=3)
                ax.text(1.05, pos, f"{m:+.2f}%", transform=ax.get_yaxis_transform(),
                        va="center", color=color, fontsize=10, weight="bold")
            ax.axvline(0, color="#64748b", lw=1, ls="--")
            ax.set_yticks(range(3), [f"{o} vs {b}" for b, o in names])
            ax.set_ylim(2.52, -0.55)
            ax.set_xlim((-1, 17) if i == 0 else (-110, 12))
            ax.grid(axis="x", alpha=0.13)
            ax.spines[["left", "top", "right"]].set_visible(False)
            ax.tick_params(axis="both", length=0, labelsize=9)
            if i == 0:
                ax.set_title(label, fontsize=12, pad=12, weight="bold")
            if j == 0:
                ax.set_ylabel(caption, weight="bold", labelpad=13)
    fig.suptitle("1,024 ranks    /    Paired latency reduction (%)", fontsize=15, weight="bold")
    fig.text(.5, .025, "Positive is faster.  Dots = seeds 11, 23, 37.  Labels = median.  Scales differ by load.  Synthetic ns-3 simulation.",
             ha="center", fontsize=9, color="#475569")
    fig.subplots_adjust(top=.8, bottom=.13, left=.13, right=.915, hspace=.38, wspace=.55)
    fig.savefig(directory / "paired-latency.png", dpi=175, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    plot(ROOT / "docs/pangu")
