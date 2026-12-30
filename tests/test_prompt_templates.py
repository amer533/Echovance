"""Prompt templates (feedback/ai/prompts): exact rendering, pinned versions, clear failures, no dataset text."""
import hashlib
import json
from pathlib import Path

import pytest

from feedback.ai import actions as action_ai
from feedback.ai import extraction, prompts

# A prompt version names one exact prompt text. Changing the text without a new version would silently mix
# results of different prompts under one label (and break request de-duplication), so the hashes are pinned.
PINNED = {
    "extract-v2": "7106db3603ef3e4d48c3653b5d5e1ae53ca85ffecf88c4350eed5e9c461c573d",
    "extract-v3": "9c25b5259391457a0ae7d3703b040d17e64549bff732ddf67a549d60ed54928f",
    "extract-v4": "6af567ead832563b90ae1c3adb2ad683469acd57c2030e3775376f7bd28f22e6",
    # extract-v5 is rendered with the decision guide (feedback/decision_guide.py, guide-v1): changing a guide text
    # changes this hash, so the guide is pinned together with the prompt.
    "extract-v5": "da46264b56193a6958c213a89f022ab5e307aa2a180db3f20cb5a518a1bde441",
    "action-v2": "d0ace6ed2c7eb072600f7fc70b4707db362bce231814ea8c082bafd2a9d0429c",
}
# The extraction version also names the output schema sent with the prompt (sha256 of json.dumps(sort_keys=True)).
PINNED_SCHEMA = {
    "extract-v3": "b8a38aedfa87a35d01731998f6b35fbbdffe725b15621cb1aeaaf5c10390a621",
    "extract-v4": "b8a38aedfa87a35d01731998f6b35fbbdffe725b15621cb1aeaaf5c10390a621",  # same valid-pair schema as v3
    "extract-v5": "50be68a3026a831f45a6d8e4fe68686d1d8e9e0b0023bf0fd45ebc520b5c3e91",  # observations + issue_key enum
}


def test_rendered_prompts_are_pinned_per_version():
    for module in (extraction, action_ai):
        digest = hashlib.sha256(module.SYSTEM_PROMPT.encode("utf-8")).hexdigest()
        assert digest == PINNED[module.PROMPT_VERSION], f"{module.PROMPT_VERSION} changed: bump the version"
    schema = json.dumps(extraction.OUTPUT_SCHEMA, sort_keys=True).encode("utf-8")
    assert hashlib.sha256(schema).hexdigest() == PINNED_SCHEMA[extraction.PROMPT_VERSION], "schema changed: bump"


def test_frozen_extract_v4_prompt_and_schema_are_unchanged():
    """The frozen candidate (extract-v4 / validator-3, freeze manifest 2026-10-15) stays byte-for-byte."""
    assert extraction.LEGACY_PROMPT_VERSION == "extract-v4"
    assert hashlib.sha256(extraction.LEGACY_SYSTEM_PROMPT.encode("utf-8")).hexdigest() == PINNED["extract-v4"]
    schema = json.dumps(extraction.LEGACY_OUTPUT_SCHEMA, sort_keys=True).encode("utf-8")
    assert hashlib.sha256(schema).hexdigest() == PINNED_SCHEMA["extract-v4"]
    assert hashlib.sha256(render_version("extract-v4").encode("utf-8")).hexdigest() == PINNED["extract-v4"]


def render_version(version: str) -> str:
    """Render a (possibly superseded) extraction prompt file with the values every version so far has used."""
    t = extraction.taxonomy
    return prompts.render(version, message_types=", ".join(t.MESSAGE_TYPES), max_aspects=4,
                          taxonomy=t.describe_for_prompt(), max_evidence_chars=300, max_summary_chars=200,
                          max_symptoms=3)


@pytest.mark.parametrize("version", ["extract-v2", "extract-v3"])
def test_superseded_extraction_prompts_are_kept_byte_for_byte(version):
    """Earlier results (extract-v2: 2026-10-15 pilot job #1; extract-v3: R1 job #2) must stay traceable to the exact
    prompt they were made with."""
    assert hashlib.sha256(render_version(version).encode("utf-8")).hexdigest() == PINNED[version]


def test_extraction_prompt_is_filled_from_taxonomy_and_limits():
    p = extraction.LEGACY_SYSTEM_PROMPT
    assert "{{" not in p and "}}" not in p
    assert "message_type: one of complaint, feature_request, question, praise, other." in p
    assert f"(max {extraction.MAX_ASPECTS})" in p and extraction.taxonomy.describe_for_prompt() in p
    assert p.startswith("You are an analyst") and p.endswith("review_reason is an empty string.\n")


def test_v5_prompt_is_filled_from_taxonomy_guide_and_limits():
    from feedback import decision_guide
    p = extraction.SYSTEM_PROMPT
    assert "{{" not in p and "}}" not in p
    assert "message_type: one of complaint, feature_request, question, praise, other (" in p
    assert f"(max {extraction.MAX_OBSERVATIONS})" in p and extraction.taxonomy.describe_for_prompt() in p
    assert decision_guide.render_for_prompt() in p  # the same guide text reviewers see


def test_rendered_v5_prompt_contains_no_dataset_text():
    """The decision guide is rendered into the prompt, so check the RENDERED text, not only the template file
    (programmatic n-gram check against the published splits; their texts are never used as examples)."""
    import csv
    split_dir = Path(__file__).resolve().parent.parent / "data" / "spotifycares_public" / "eval"
    from feedback.services.split_guard import leaked_texts
    texts = []
    for name in ("dev_examples.csv", "eval_sample.csv"):
        with (split_dir / name).open(newline="", encoding="utf-8") as f:
            texts += [r["text"] for r in csv.DictReader(f)]
    assert leaked_texts(extraction.SYSTEM_PROMPT, texts) == 0


@pytest.fixture
def prompt_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(prompts, "PROMPT_DIR", tmp_path)
    return tmp_path


def test_single_braces_are_text_and_values_are_not_reinterpreted(prompt_dir):
    (prompt_dir / "t.md").write_bytes(b'Return {"a": 1} for {{ n }} items.\r\nKeep {x}.\r\n')
    assert prompts.render("t", n="{{ n }}") == 'Return {"a": 1} for {{ n }} items.\nKeep {x}.\n'


@pytest.mark.parametrize("body, values, error", [
    (None, {}, "missing"),
    (b"", {}, "empty"),
    (b"max {{ n }}", {}, "no value supplied for placeholder 'n'"),
    (b"max {{ n }}", {"n": 1, "extra": 2}, "not used"),
    (b"max {{ N-1 }}", {}, "malformed placeholder"),
    (b"max {{ n }} and }} stray", {"n": 1}, "unbalanced"),
    (b"max {{ n", {"n": 1}, "unbalanced"),
    (b"\xff\xfe bad", {}, "not valid UTF-8"),
])
def test_missing_or_malformed_templates_fail_clearly(prompt_dir, body, values, error):
    if body is not None:
        (prompt_dir / "t.md").write_bytes(body)
    with pytest.raises(prompts.PromptTemplateError, match=error):
        prompts.render("t", **values)


def test_shipped_prompt_files_contain_no_dataset_text():
    """Few-shot leakage guard for the files themselves, using the published splits (always present)."""
    import csv
    split_dir = Path(__file__).resolve().parent.parent / "data" / "spotifycares_public" / "eval"
    from feedback.services.split_guard import leaked_texts
    texts = []
    for name in ("dev_examples.csv", "eval_sample.csv"):
        with (split_dir / name).open(newline="", encoding="utf-8") as f:
            texts += [r["text"] for r in csv.DictReader(f)]
    assert len(texts) == 250
    for path in prompts.PROMPT_DIR.glob("*.md"):
        assert leaked_texts(path.read_text(encoding="utf-8"), texts) == 0, path.name
