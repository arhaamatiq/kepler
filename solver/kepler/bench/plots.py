"""Figures from single-shot benchmark rows.

python -m kepler.bench.plots results/heldout/single_shot.jsonl --out docs/img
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rows", type=Path)
    ap.add_argument("--out", type=Path, default=Path("docs/img"))
    ap.add_argument("--label", default="held-out scenarios")
    args = ap.parse_args()
    rows = load(args.rows)
    args.out.mkdir(parents=True, exist_ok=True)
    plt.rcParams["font.family"] = ["Helvetica Neue", "Arial", "DejaVu Sans"]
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
