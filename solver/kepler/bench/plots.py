"""Figures from single-shot benchmark rows.

python -m kepler.bench.plots results/heldout/single_shot.jsonl --out docs/img
python -m kepler.bench.plots results/heldout/final/matched_speedup_xls.jsonl --matched --out docs/img
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import itertools

import matplotlib.pyplot as plt
import numpy as np

from kepler.bench.summarise import load, pair_up

# Three categorical hues that stay distinguishable under colour-vision
# deficiency, plus a neutral for context series. Every series is also labelled
# directly, so colour is never the only cue.
BLUE, ORANGE, AQUA, GREY = "#257de0", "#f47230", "#00b894", "#8a8a8a"
INK, MUTED, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"

LABELS = {
    "greedy": "greedy repair",
    "dnss": "D-NSS style",
    "repair": "Kepler repair",
    "alns_warm": "warm-started ALNS",
    "mip": "full re-solve (MIP)",
}


def _style(ax, xlabel: str, ylabel: str) -> None:
    ax.set_facecolor("white")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
        ax.spines[side].set_linewidth(1)
    ax.grid(True, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    ax.tick_params(colors=MUTED, length=0, labelsize=9)
    ax.set_xlabel(xlabel, color=MUTED, fontsize=10)
    ax.set_ylabel(ylabel, color=MUTED, fontsize=10)


def _dot(ax, x, y, colour, size=9):
    ax.plot([x], [y], "o", ms=size, color=colour, mec="white", mew=2, zorder=5)


def time_vs_value(rows: list[dict], path: Path, title: str) -> None:
    """Where each method lands: how long it took and how much value it kept."""
    cases = [c for c in pair_up(rows) if {"repair", "alns_warm", "mip"} <= c.keys()]
    if not cases:
        raise SystemExit("time_vs_value needs rows that include the MIP re-solve")
    fig, ax = plt.subplots(figsize=(7.6, 4.6), dpi=200)
    _style(ax, "replan time, seconds (log scale)", "objective relative to full re-solve")

    def relative(c: dict, value: float) -> float:
        return value / c["mip"]["objective"]

    # Warm-started ALNS is an anytime method: average its trace over disruptions.
    grid = np.logspace(-3, np.log10(max(c["alns_warm"]["cap_s"] for c in cases)), 60)
    curves = []
    for c in cases:
        ts, vs = zip(*c["alns_warm"]["trace"])
        idx = np.searchsorted(ts, grid, side="right") - 1
        curves.append([relative(c, vs[i]) if i >= 0 else np.nan for i in idx])
    with np.errstate(all="ignore"):
        mean_curve = np.nanmean(np.array(curves), axis=0)
    shown = ~np.isnan(mean_curve)
    ax.plot(grid[shown], mean_curve[shown], color=ORANGE, lw=2, solid_capstyle="round", zorder=3)
    ax.annotate(LABELS["alns_warm"], (grid[shown][-1], mean_curve[shown][-1]), xytext=(0, -15),
                textcoords="offset points", ha="right", color=INK, fontsize=9)  # fmt: skip

    for method, colour, offset in (
        ("greedy", GREY, (0, 9)),
        ("dnss", GREY, (0, 9)),
        ("repair", BLUE, (0, 9)),
        ("mip", AQUA, (0, 9)),
    ):
        got = [c[method] for c in cases if method in c]
        if not got:
            continue
        seconds = np.array([r["seconds"] for r in got])
        value = float(np.mean([relative(c, c[method]["objective"]) for c in cases if method in c]))
        x = float(np.median(seconds))
        ax.plot(
            np.percentile(seconds, [5, 95]),
            [value, value],
            color=colour,
            lw=2,
            solid_capstyle="round",
            zorder=4,
        )
        _dot(ax, x, value, colour)
        ax.annotate(LABELS[method], (x, value), xytext=offset, textcoords="offset points",
                    ha="center", color=INK, fontsize=9,
                    fontweight="bold" if method == "repair" else "normal")  # fmt: skip

    ax.set_xscale("log")
    low, high = ax.get_ylim()
    ax.set_ylim(low, high + 0.08 * (high - low))  # headroom for the label above the top point
    ax.set_title(title, loc="left", color=INK, fontsize=11, fontweight="bold")
    fig.text(0.125, 0.01, f"{len(cases)} disruptions. Dots: median time, mean value; bars: 5th-95th percentile of time.",
             color=MUTED, fontsize=8)  # fmt: skip
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def stability_vs_severity(rows: list[dict], path: Path, title: str) -> None:
    """How much of the untouched plan each method leaves alone as disruptions grow."""
    cases = [c for c in pair_up(rows) if {"repair", "alns_warm"} <= c.keys()]
    severity = np.array([c["repair"]["severity"] for c in cases])
    edges = np.array([0.0, 0.02, 0.05, 0.10, 0.20, 1.0])
    centres = ["<2%", "2-5%", "5-10%", "10-20%", ">20%"]
    which = np.clip(np.digitize(severity, edges) - 1, 0, len(centres) - 1)

    fig, ax = plt.subplots(figsize=(7.6, 4.6), dpi=200)
    _style(
        ax,
        "share of remaining plan value hit by the disruption",
        "untouched assignments left unchanged",
    )
    ends = []
    # The repair is drawn last so that it stays visible where lines coincide.
    for method, colour in (("alns_warm", ORANGE), ("dnss", AQUA), ("repair", BLUE)):
        values = np.array([c[method]["stability"] if method in c else np.nan for c in cases])
        xs, means = [], []
        for b in range(len(centres)):
            sel = values[which == b]
            sel = sel[~np.isnan(sel)]
            if len(sel):
                xs.append(b)
                means.append(float(sel.mean()))
        if not xs:
            continue
        ax.plot(xs, means, color=colour, lw=2, solid_capstyle="round", zorder=3)
        for x, y in zip(xs, means):
            _dot(ax, x, y, colour, size=8)
        ends.append([means[-1], xs[-1], method])
    # End labels sit beside their lines; nudge apart any that would collide.
    ends.sort(reverse=True)
    for upper, lower in itertools.pairwise(ends):
        lower.append(min(lower[0], (upper[3] if len(upper) > 3 else upper[0]) - 0.06))
    for end in ends:
        y, x, method = end[:3]
        ax.annotate(LABELS[method], (x, y), xytext=(x + 0.12, end[3] if len(end) > 3 else y),
                    va="center", color=INK, fontsize=9, fontweight="bold" if method == "repair" else "normal")  # fmt: skip
    ax.axhline(0.9, color=AXIS, lw=1, zorder=1)
    ax.annotate(
        "90% target", (0, 0.9), xytext=(0, 4), textcoords="offset points", color=MUTED, fontsize=8
    )
    ax.set_xticks(range(len(centres)), centres)
    ax.set_xlim(-0.3, len(centres) - 1 + 1.3)
    ax.set_ylim(0, 1.04)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
    ax.set_title(title, loc="left", color=INK, fontsize=11, fontweight="bold")
    counts = ", ".join(f"{c}: {int((which == b).sum())}" for b, c in enumerate(centres))
    fig.text(
        0.125,
        0.01,
        f"Mean per severity band. Disruptions per band: {counts}.",
        color=MUTED,
        fontsize=8,
    )
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, facecolor="white")
    plt.close(fig)


# Surfaces and inks for a page read in either colour scheme.
THEMES = {
    "light": {"surface": "#ffffff", "ink": "#191919", "muted": "#666666", "grid": "#e7e7e7",
              "before": "#8a8a8a", "after": "#257de0"},
    "dark": {"surface": "#0d1117", "ink": "#efefef", "muted": "#9c9c9c", "grid": "#303030",
             "before": "#7d7d7d", "after": "#338ced"},
}  # fmt: skip


def before_and_after(first: list[dict], pruned: list[dict], path: Path, theme: str) -> None:
    """Median CPU time to replan each kind of disruption, with the unpruned
    search and the pruned one, timed side by side in one process."""
    c = THEMES[theme]
    first = [r for r in first if r["method"] == "repair"]
    kinds = sorted(
        {(r["kind"], r["size"], r["permanent"]) for r in pruned},
        key=lambda k: (k[0] != "outage", k[1], k[2]),
    )
    sats = max(size for kind, size, _ in kinds if kind == "outage") * 2

    def label(kind: str, size: int, permanent: bool) -> str:
        if kind == "urgent":
            return f"{size} urgent requests"
        return f"{size} satellites lost {'for good' if permanent else 'for one orbit'}"

    def median(rows: list[dict], key: tuple) -> float:
        got = [r["cpu_seconds"] for r in rows if (r["kind"], r["size"], r["permanent"]) == key]
        return float(np.median(got))

    def text(seconds: float) -> str:
        return f"{seconds:.1f} s" if seconds >= 1 else f"{seconds * 1000:.0f} ms"

    p95 = [float(np.percentile([r["cpu_seconds"] for r in rows], 95)) for rows in (first, pruned)]
    fig, ax = plt.subplots(figsize=(8.4, 4.9), dpi=200, facecolor=c["surface"])
    ax.set_facecolor(c["surface"])
    for y, key in enumerate(kinds):
        old, new = median(first, key), median(pruned, key)
        ax.plot([new, old], [y, y], color=c["grid"], lw=3, solid_capstyle="round", zorder=2)
        for x, colour in ((old, c["before"]), (new, c["after"])):
            ax.plot([x], [y], "o", ms=9, color=colour, mec=c["surface"], mew=2, zorder=4)
        ax.annotate(f"{text(old)} \u2192 {text(new)}", (1.015, y), xycoords=("axes fraction", "data"),
                    va="center", color=c["ink"], fontsize=9, annotation_clip=False)  # fmt: skip
    ax.set_xscale("log")
    ax.set_xlim(0.004, 60)
    ax.set_xticks([0.01, 0.1, 1, 10], ["10 ms", "100 ms", "1 s", "10 s"])
    ax.minorticks_off()
    ax.set_yticks(range(len(kinds)), [label(*k) for k in kinds])
    ax.set_ylim(len(kinds) - 0.4, -0.9)
    ax.grid(True, axis="x", color=c["grid"], linewidth=1)
    ax.set_axisbelow(True)
    for side in ax.spines.values():
        side.set_visible(False)
    ax.tick_params(length=0, labelsize=9, colors=c["muted"])
    ax.axvline(1, color=c["muted"], lw=1, zorder=1)
    ax.annotate("1 s target", (1, -0.9), xytext=(4, -2), textcoords="offset points", va="top",
                color=c["muted"], fontsize=8)  # fmt: skip
    handles = [
        plt.Line2D([], [], marker="o", ls="", ms=8, color=c[k], label=name)
        for k, name in (("before", "every window tried"), ("after", "pruned search"))
    ]
    ax.legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1.0), ncols=2, frameon=False,
              fontsize=9, labelcolor=c["ink"], handletextpad=0.2, borderaxespad=0.3)  # fmt: skip
    fig.text(0.015, 0.955, f"Replanning a {sats:,}-satellite fleet on a full plan: "
             f"p95 {text(p95[0])} \u2192 {text(p95[1])}, same schedules",
             color=c["ink"], fontsize=11.5, fontweight="bold")  # fmt: skip
    fig.text(0.015, 0.018, f"Median CPU time per disruption over 10 seeds, log scale; {len(pruned)} held-out "
             "disruptions, both searches in one process. The p95 in the title is over all of them.",
             color=c["muted"], fontsize=8)  # fmt: skip
    fig.subplots_adjust(left=0.27, right=0.82, top=0.83, bottom=0.12)
    fig.savefig(path, facecolor=c["surface"])
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rows", type=Path)
    ap.add_argument("--out", type=Path, default=Path("docs/img"))
    ap.add_argument("--label", default="held-out scenarios")
    ap.add_argument("--matched", action="store_true",
                    help="rows are the before-and-after timing of the repair: plot that")  # fmt: skip
    args = ap.parse_args()
    rows = load(args.rows)
    args.out.mkdir(parents=True, exist_ok=True)
    plt.rcParams["font.family"] = ["Helvetica Neue", "Arial", "DejaVu Sans"]
    if args.matched:
        keys = ("kind", "size", "permanent")
        first = [
            {**{k: r[k] for k in keys}, "method": "repair", "cpu_seconds": r["old_cpu_s"]}
            for r in rows
        ]
        pruned = [
            {**{k: r[k] for k in keys}, "method": "repair", "cpu_seconds": r["new_cpu_s"]}
            for r in rows
        ]
        for theme in THEMES:
            before_and_after(first, pruned, args.out / f"pruning_{theme}.png", theme)
        return
    for tier in sorted({r["tier"] for r in rows}):
        sub = [r for r in rows if r["tier"] == tier]
        sats = {"S": 20, "M": 100, "L": 500, "XL": "1,000"}[tier]
        stability_vs_severity(sub, args.out / f"stability_vs_severity_{tier.lower()}.png",
                              f"Plan stability by disruption severity, {sats} satellites, {args.label}")  # fmt: skip
        if any(r["method"] == "mip" for r in sub):
            time_vs_value(sub, args.out / f"time_vs_value_{tier.lower()}.png",
                          f"Replan time and value kept, {sats} satellites, {args.label}")  # fmt: skip


if __name__ == "__main__":
    main()
