"""Split location (configured / local / published fallback) and official integrity checks."""
import shutil

import pytest

from feedback.services import splits
from tests import factories


def test_clean_checkout_falls_back_to_the_published_splits(settings, tmp_path):
    shutil.copytree(factories.PUBLISHED_SPLITS, tmp_path / "data" / "spotifycares_public" / "eval")
    settings.BASE_DIR, settings.EVALUATION = tmp_path, {"SPLITS_DIR": ""}
    assert splits.location().source == "published"
    m = splits.official_manifest()
    assert m["official"] and m["files"]["eval"]["count"] == 200 and m["files"]["dev"]["count"] == 50
    assert m["files"]["eval"]["sha256"] == "c10e7145dfe111e24fdb38014b4de9bdf42251c804562114a48cc85f4878d65b"


def test_local_copy_takes_precedence_and_partial_copies_fail(settings, tmp_path):
    shutil.copytree(factories.PUBLISHED_SPLITS, tmp_path / "data" / "spotifycares_public" / "eval")
    settings.BASE_DIR, settings.EVALUATION = tmp_path, {"SPLITS_DIR": ""}
    factories.write_split(tmp_path / "data" / "eval", "eval_sample.csv", factories.published_split_ids("eval"))
    assert splits.location().source == "local" and len(splits.ids("eval")) == 200
    with pytest.raises(splits.SplitError, match="dev_examples.csv is missing"):
        splits.ids("dev")  # a half-copied local directory never mixes with the published one


def test_configured_location_never_falls_back(settings, tmp_path):
    settings.EVALUATION = {"SPLITS_DIR": str(tmp_path / "nowhere")}
    with pytest.raises(splits.SplitError, match="does not exist"):
        splits.ids("eval")
    settings.EVALUATION = {"SPLITS_DIR": str(tmp_path)}
    factories.write_split(tmp_path, "dev_examples.csv", [1, 2])
    assert splits.ids("dev") == [1, 2]
    with pytest.raises(splits.SplitError, match="eval_sample.csv is missing"):
        splits.ids("eval")


@pytest.mark.parametrize("dev, held_out, error", [
    ([1, 2], [3, 3, 4], "duplicate"),
    ([1, 2], [2, 3], "both the development and the held-out"),
    ([1, 2], [], "empty"),
])
def test_official_manifest_rejects_broken_splits(settings, tmp_path, dev, held_out, error):
    settings.EVALUATION = {"SPLITS_DIR": str(tmp_path)}
    factories.write_split(tmp_path, "dev_examples.csv", dev)
    factories.write_split(tmp_path, "eval_sample.csv", held_out)
    with pytest.raises(splits.SplitError, match=error):
        splits.official_manifest(custom=True)


def test_official_sizes_and_ids_are_enforced_unless_custom(settings, tmp_path):
    settings.EVALUATION = {"SPLITS_DIR": str(tmp_path)}
    factories.write_split(tmp_path, "dev_examples.csv", [1, 2])
    factories.write_split(tmp_path, "eval_sample.csv", [3, 4, 5])
    with pytest.raises(splits.SplitError, match="official cohort has 200"):
        splits.official_manifest()
    m = splits.official_manifest(custom=True)
    assert m["official"] is False and m["files"]["eval"]["count"] == 3
    assert m["files"]["eval"]["ids_sha256"] == splits.ids_digest([5, 4, 3])


def test_dev_selection_never_opens_the_held_out_file(settings, tmp_path):
    settings.EVALUATION = {"SPLITS_DIR": str(tmp_path)}
    factories.write_split(tmp_path, "dev_examples.csv", [1, 2])
    (tmp_path / "eval_sample.csv").write_text("not,a,valid\nfile", encoding="utf-8")  # would fail if read
    from feedback.services import jobs
    assert jobs.dev_sample_ids() == [1, 2]
