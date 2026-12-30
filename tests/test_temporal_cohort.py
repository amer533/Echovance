"""scripts/temporal_cohort.py on a SYNTHETIC subset: window bounds, split exclusion, determinism, expansions."""
import csv
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("temporal_cohort", ROOT / "scripts" / "temporal_cohort.py")
temporal_cohort = importlib.util.module_from_spec(spec)
spec.loader.exec_module(temporal_cohort)
END = datetime(2017, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def data(tmp_path):
    subset, splits = tmp_path / "subset.csv", tmp_path / "eval"
    splits.mkdir()
    with subset.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["tweet_id", "author_id", "inbound", "created_at", "text", "response_tweet_id",
                    "in_response_to_tweet_id"])
        for i in range(1, 401):  # 400 roots spread over 4 weeks + replies and out-of-window roots
            created = END - timedelta(days=28) + timedelta(hours=i * 28 * 24 / 400 - 0.5)
            w.writerow([i, "c", "True", created.strftime(temporal_cohort.TWITTER_DATE), "synthetic", "", ""])
            w.writerow([10_000 + i, "SpotifyCares", "False", created.strftime(temporal_cohort.TWITTER_DATE), "r", "", i])
        w.writerow([999, "c", "True", END.strftime(temporal_cohort.TWITTER_DATE), "end is exclusive", "", ""])
    for name, ids in (("dev_examples.csv", [1, 2, 3]), ("eval_sample.csv", [4, 5, 399])):
        with (splits / name).open("w", newline="", encoding="utf-8") as f:
            f.write("tweet_id,created_at,text\n" + "".join(f"{i},x,y\n" for i in ids))
    return ["--window-end", "2017-12-01", "--subset", str(subset), "--splits", str(splits)]


def load(out):
    return {p.name: json.loads(p.read_text()) for p in sorted(out.glob("window-*.json"))}


def test_windows_exclude_splits_and_respect_half_open_bounds(data, tmp_path):
    m = temporal_cohort.main([*data, "--per-window", "20", "--out", str(tmp_path / "a")])
    assert [w["window_start"][:10] for w in m["windows"]] == ["2017-11-03", "2017-11-10", "2017-11-17", "2017-11-24"]
    assert [w["available_customer_roots"] for w in m["windows"]] == [100, 100, 100, 100]
    assert m["windows"][0]["eligible_after_split_exclusion"] == 95 and m["windows"][3]["eligible_after_split_exclusion"] == 99
    chosen = [t for w in load(tmp_path / "a").values() for t in w["tweet_ids"]]
    assert len(chosen) == len(set(chosen)) == 80
    assert not set(chosen) & {1, 2, 3, 4, 5, 399, 999} and all(t < 10_000 for t in chosen)


def test_seeded_and_expansions_continue_the_same_order(data, tmp_path):
    temporal_cohort.main([*data, "--per-window", "20", "--out", str(tmp_path / "a")])
    temporal_cohort.main([*data, "--per-window", "20", "--out", str(tmp_path / "b")])
    temporal_cohort.main([*data, "--per-window", "30", "--out", str(tmp_path / "full")])
    temporal_cohort.main([*data, "--per-window", "10", "--offset", "20", "--out", str(tmp_path / "exp")])
    a, b, full, exp = (load(tmp_path / d) for d in ("a", "b", "full", "exp"))
    assert a == b
    for name in a:
        assert a[name]["tweet_ids"] + exp[name]["tweet_ids"] == full[name]["tweet_ids"]
    other = temporal_cohort.main([*data, "--per-window", "20", "--seed", "7", "--out", str(tmp_path / "c")])
    assert other["windows"][0]["permutation_sha256"] != json.loads(
        (tmp_path / "a" / "manifest.json").read_text())["windows"][0]["permutation_sha256"]


def test_too_few_eligible_messages_fail(data, tmp_path):
    with pytest.raises(SystemExit, match="only"):
        temporal_cohort.main([*data, "--per-window", "99", "--out", str(tmp_path / "x")])
