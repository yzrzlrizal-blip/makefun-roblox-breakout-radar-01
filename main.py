#!/usr/bin/env python3
"""Undervisited Radar: rank the next Roblox breakout.

Reads one snapshot ({"snapshot_date": ..., "games": [...]}) and writes a
ranked list of at most 10 eligible game ids (visits < 25,000) most likely to
reach 100,000 visits within the next 30 days.

Method (fitted on the 12 public practice snapshots):
  * Robust recent level: median of the last 7 daily counts excluding the
    largest (spike-proof); for games with <= 3 nonzero days, the mean of
    their nonzero days.
  * Growth rate: Theil-Sen slope of log(daily + 1) over nonzero days,
    clipped to [0, 0.2] per day. Games with <= 4 nonzero days (fresh
    launches) get slope 0: a two-day jump is noise, not signal.
  * Projection: visits + level * ((1 + r)^30 - 1) / r, the visits the
    game would add if its daily rate kept compounding at r for 30 days.
  * Spike-decay guard: if a game's peak day is at least 3 days before
    the snapshot and its last day is under half the peak, the spike is
    fading, not growth: slope 0 and the level is the median of the days
    before the peak.
  * Quality multiplier for established games: 1 + 5 * (favorites share
    - 0.05) + 0.01 * (avg session minutes - 13), floored at 0.5.
    Staying power (favorites share, session length) predicts whether
    growth lasts.
  * Week kind from the median log-linear growth slope across all games:
    below -0.013 the platform is in a no-breakout week -> output an
    empty list (any pick scores 0 there). Otherwise cap picks at 4
    (quiet), 8 (normal) or 10 (viral) and keep only games projecting
    >= 120,000 visits.

Deterministic, stdlib only. Reads /input/<id>.in, writes /output/<id>.out;
accepts optional [input_path, output_path] arguments for local testing.
"""

import json
import math
import os
import statistics
import sys

CLIP = 0.2            # max daily log-growth rate used in the projection
THRESH = 120000.0     # projected total visits needed to earn a pick
BOUND_NONE = -0.013   # median platform slope below this -> no-breakout week
CAPS = {"none": 0, "quiet": 4, "normal": 8, "viral": 10}


def loglin_slope(d):
    """Least-squares slope of log(daily + 1) over nonzero days."""
    idx = [i for i, v in enumerate(d) if v > 0]
    if len(idx) < 2:
        return 0.0
    ys = [math.log(d[i] + 1.0) for i in idx]
    mx = sum(idx) / len(idx)
    my = sum(ys) / len(ys)
    den = sum((i - mx) * (i - mx) for i in idx)
    if den == 0.0:
        return 0.0
    return sum((i - mx) * (y - my) for i, y in zip(idx, ys)) / den


def theil_sen(d):
    """Median pairwise slope of log(daily + 1): robust to one-day spikes."""
    idx = [i for i, v in enumerate(d) if v > 0]
    if len(idx) < 2:
        return 0.0
    slopes = []
    for a in range(len(idx)):
        ia = idx[a]
        la = math.log(d[ia] + 1.0)
        for b in range(a + 1, len(idx)):
            ib = idx[b]
            slopes.append((math.log(d[ib] + 1.0) - la) / (ib - ia))
    return statistics.median(slopes)


def level(d):
    """Robust recent daily level, spike-proof."""
    nz = [v for v in d if v > 0]
    if not nz:
        return 0.0
    if len(nz) <= 3:
        return sum(nz) / len(nz)
    s = sorted(d[-7:])
    return statistics.median(s[:-1])


def week_kind(games):
    """Classify the week from the median growth slope of all games."""
    med = statistics.median([loglin_slope(g["daily_visits"]) for g in games])
    if med < BOUND_NONE:
        return "none"
    if med < 0.005:
        return "quiet"
    if med < 0.025:
        return "normal"
    return "viral"


def is_spike_decay(d):
    """True when a one-day spike peaked days ago and is fading fast.

    A genuine grower's peak sits at (or near) the last day; a spike's
    peak sits mid-window with the last day far below it.
    """
    n = len(d)
    if n < 5:
        return False
    mx = max(d)
    if mx <= 0:
        return False
    return d.index(mx) <= n - 4 and d[-1] < 0.5 * mx


def rank(games):
    """Return the ranked list of game ids to pick."""
    kind = week_kind(games)
    cap = CAPS[kind]
    if cap == 0:
        return []
    scored = []
    for g in games:
        visits = g["visits"]
        if visits >= 25000:
            continue
        d = list(g["daily_visits"])
        nnz = sum(1 for v in d if v > 0)
        lvl = level(d)
        decay = nnz > 4 and is_spike_decay(d)
        if decay:
            # Fading spike: fall back to the pre-spike level, no growth.
            pre = [v for v in d[:d.index(max(d))] if v > 0]
            lvl = statistics.median(pre) if pre else lvl
            r = 0.0
        elif nnz <= 4:
            r = 0.0
        else:
            r = theil_sen(d)
            r = 0.0 if r < 0.0 else (CLIP if r > CLIP else r)
        if r > 1e-9:
            proj = visits + lvl * ((1.0 + r) ** 30 - 1.0) / r
        else:
            proj = visits + lvl * 30.0
        if nnz > 4:
            fav = g["favorites"] / visits if visits > 0 else 0.0
            q = 1.0 + 5.0 * (fav - 0.05) + 0.01 * (g["avg_session_min"] - 13.0)
            proj *= 0.5 if q < 0.5 else q
        scored.append((proj, g["id"]))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [gid for proj, gid in scored[:cap] if proj >= THRESH]


def find_paths(argv):
    """Resolve (input_path, output_path).

    Explicit argv wins; otherwise discover the single *.in file under
    /input (grader) or ./input (local), writing the matching *.out file
    under /output or ./output.
    """
    if len(argv) >= 3:
        return argv[1], argv[2]
    for in_dir, out_dir in (("/input", "/output"), ("input", "output")):
        if os.path.isdir(in_dir):
            names = sorted(f for f in os.listdir(in_dir) if f.endswith(".in"))
            if names:
                stem = names[0][:-3]
                return (os.path.join(in_dir, names[0]),
                        os.path.join(out_dir, stem + ".out"))
    raise SystemExit("no input file found under /input or ./input")


def main(argv):
    in_path, out_path = find_paths(argv)
    with open(in_path, "r", encoding="utf-8") as fh:
        snap = json.load(fh)
    picks = rank(snap["games"])
    out_dir = os.path.dirname(out_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    text = json.dumps({"ranked": picks}, separators=(",", ":"))
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(text)


if __name__ == "__main__":
    main(sys.argv)
