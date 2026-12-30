"""Seeded temporal cohort for trend detection: explicit message ids per weekly window (no text, no network).

Reads the published subset and splits (standard library only; no Django, no database) and writes, per 7-day
UTC half-open window [start, end) ending at --window-end, a JSON manifest of customer thread-root ids that
`manage.py create_job --message-ids-file` turns into a draft job.

Selection is blind to content: eligible ids (customer thread roots in the window, minus the development and
held-out splits) are sorted, shuffled with a seed derived from --seed and the window start, and sliced at
[--offset, --offset + --per-window). The same permutation is used for every slice, so an expansion
(--offset 125 --per-window 25) continues the same order and never re-selects or skips a message. Labels,
predicted complaint types and alert outcomes play no role.

    python scripts/temporal_cohort.py --window-end 2017-12-01 --per-window 125 --out cohorts/temporal-2017-12-01
    python scripts/temporal_cohort.py --window-end 2017-12-01 --per-window 25 --offset 125 \
        --out cohorts/temporal-2017-12-01/expansion-1
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ROOT / "data" / "spotifycares_public"
TWITTER_DATE = "%a %b %d %H:%M:%S %z %Y"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def split_ids(path: Path) -> set[int]:
    with path.open(newline="", encoding="utf-8") as f:
        return {int(r["tweet_id"]) for r in csv.DictReader(f)}


def customer_roots(subset: Path) -> dict[int, datetime]:
    """Same rule as the importer: inbound customer tweet that replies to nothing."""
    out = {}
    with subset.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["inbound"].strip().lower() == "true" and not r["in_response_to_tweet_id"].strip():
                out[int(r["tweet_id"])] = datetime.strptime(r["created_at"].strip(), TWITTER_DATE).astimezone(timezone.utc)
    return out


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--window-end", type=date.fromisoformat, required=True, help="Exclusive end (UTC), YYYY-MM-DD")
    ap.add_argument("--windows", type=int, default=4, help="Current window + baselines (trend-v1: 1 + 3)")
    ap.add_argument("--window-days", type=int, default=7)
    ap.add_argument("--per-window", type=int, default=125)
    ap.add_argument("--offset", type=int, default=0, help="Skip this many ids of each window's permutation")
    ap.add_argument("--seed", type=int, default=20171201)
    ap.add_argument("--subset", type=Path, default=PUBLIC / "spotifycares_subset.csv")
    ap.add_argument("--splits", type=Path, default=PUBLIC / "eval")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)

    roots = customer_roots(a.subset)
    excluded = split_ids(a.splits / "dev_examples.csv") | split_ids(a.splits / "eval_sample.csv")
    end = datetime.combine(a.window_end, datetime.min.time(), tzinfo=timezone.utc)
    days = timedelta(days=a.window_days)
    a.out.mkdir(parents=True, exist_ok=True)
    windows = []
    for i in range(a.windows, 0, -1):
        start, stop = end - days * i, end - days * (i - 1)
        in_window = sorted(t for t, d in roots.items() if start <= d < stop)
        eligible = [t for t in in_window if t not in excluded]
        order = eligible[:]
        random.Random(f"{a.seed}:{start:%Y-%m-%d}").shuffle(order)
        chosen = order[a.offset:a.offset + a.per_window]
        if len(chosen) < a.per_window:
            raise SystemExit(f"Window {start:%Y-%m-%d}: only {len(order) - a.offset} eligible ids after offset "
                             f"{a.offset}; asked for {a.per_window}.")
        doc = {"kind": "temporal_cohort_window", "window_start": start.isoformat(), "window_end": stop.isoformat(),
               "seed": a.seed, "offset": a.offset, "count": len(chosen),
               "available_customer_roots": len(in_window), "eligible_after_split_exclusion": len(eligible),
               "permutation_sha256": hashlib.sha256(",".join(map(str, order)).encode()).hexdigest(),
               "tweet_ids": chosen}
        path = a.out / f"window-{start:%Y-%m-%d}.json"
        path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8", newline="\n")
        windows.append({k: doc[k] for k in ("window_start", "window_end", "available_customer_roots",
                                            "eligible_after_split_exclusion", "offset", "count", "permutation_sha256")}
                       | {"file": path.name, "file_sha256": sha256(path)})
    manifest = {
        "kind": "temporal_cohort", "window_end": end.isoformat(), "window_days": a.window_days, "seed": a.seed,
        "per_window": a.per_window, "offset": a.offset, "total": sum(w["count"] for w in windows),
        "inputs": {"subset_sha256": sha256(a.subset), "dev_split_sha256": sha256(a.splits / "dev_examples.csv"),
                   "eval_split_sha256": sha256(a.splits / "eval_sample.csv")},
        "selection": "customer thread roots in [start, end) UTC minus development and held-out split ids; sorted, "
                     "shuffled with Random(f'{seed}:{window_start}'), sliced [offset, offset + per_window)",
        "windows": windows,
    }
    (a.out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: manifest[k] for k in ("window_end", "seed", "per_window", "offset", "total")}))
    for w in windows:
        print(f"{w['window_start'][:10]} .. {w['window_end'][:10]}  roots={w['available_customer_roots']} "
              f"eligible={w['eligible_after_split_exclusion']} selected={w['count']} file={w['file']} "
              f"sha256={w['file_sha256'][:16]}")
    return manifest


if __name__ == "__main__":
    main()
