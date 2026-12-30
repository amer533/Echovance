"""evaluate_ai: explicit configuration, split/gold integrity, coverage status and sanitized summaries."""
import json

import pytest
from django.core.management import CommandError, call_command

from feedback.ai import extraction
from feedback.models import MessageAnalysis
from feedback.services import evaluation

pytestmark = pytest.mark.django_db


def run_eval(tmp_path, *extra, prompt_version="extract-v2"):
    out = tmp_path / "r.json"
    call_command("evaluate_ai", "--provider", "openai", "--model", "gpt-4o-mini", "--prompt-version", prompt_version,
                 "--out", str(out), "--errors", str(tmp_path / "e.csv"), *extra)
    return json.loads(out.read_text())


def test_command_requires_an_explicit_configuration():
    with pytest.raises(CommandError, match="--provider"):
        call_command("evaluate_ai")


def test_official_run_refuses_a_custom_cohort(tiny_cohort, tmp_path):
    with pytest.raises(CommandError, match="official cohort has 200"):
        run_eval(tmp_path)
    assert json.loads((tmp_path / "r.json").read_text())["status"] == "invalid"


def test_pending_then_partial_then_complete(tiny_cohort, tmp_path, analyst):
    r = run_eval(tmp_path, "--custom-cohort")
    assert r["status"] == "pending" and r["official"] is False and r["counts"]["target"] == 3
    assert r["agreement"]["inter_annotator_agreement"]["status"] == "unavailable"
    for m in tiny_cohort:
        evaluation.save_label(analyst, m, "question", [])
    r = run_eval(tmp_path, "--custom-cohort")
    assert r["status"] == "pending" and r["counts"]["gold"] == 3 and r["counts"]["missing"] == 3
    for i, m in enumerate(tiny_cohort):
        MessageAnalysis.objects.create(message=m, provider="openai", model_name="gpt-4o-mini",
                                       prompt_version="extract-v2", is_mock=False, source="llm",
                                       status="failed" if i == 0 else "succeeded", message_type="question")
    r = run_eval(tmp_path, "--custom-cohort", "--summary-out", str(tmp_path / "s.json"))
    assert r["status"] == "partial" and r["counts"]["evaluated"] == 2 and r["counts"]["failed"] == 1
    assert r["splits"]["files"]["eval"]["count"] == 3 and r["configuration"]["model_name"] == "gpt-4o-mini"
    summary = (tmp_path / "s.json").read_text()
    assert "SYNTHETIC-TEXT" not in summary and str(tiny_cohort[0].source_message_id) not in summary
    MessageAnalysis.objects.update(status="succeeded")
    assert run_eval(tmp_path, "--custom-cohort")["status"] == "complete"


def test_gold_outside_the_split_or_in_dev_is_rejected(tiny_cohort, tmp_path):
    gold = tmp_path / "gold.csv"
    gold.write_text(f"tweet_id,message_type,issue_keys\n{tiny_cohort[0].source_message_id},question,\n1,question,\n")
    with pytest.raises(CommandError, match="development split"):
        run_eval(tmp_path, "--custom-cohort", "--gold-source", "csv", "--gold", str(gold))
    gold.write_text("tweet_id,message_type,issue_keys\n777,question,\n")
    with pytest.raises(CommandError, match="not in the held-out split"):
        run_eval(tmp_path, "--custom-cohort", "--gold-source", "csv", "--gold", str(gold))


def test_prompt_leakage_invalidates_the_current_configuration(tiny_cohort, tmp_path, monkeypatch):
    monkeypatch.setattr("feedback.services.split_guard.current_prompts",
                        lambda: {"p": "intro synthetic 1 and more words to reach eight words here"})
    monkeypatch.setattr("feedback.services.split_guard._rows",
                        lambda name: [{"tweet_id": "1", "text": "synthetic 1 and more words to reach eight words"}]
                        if name == "dev_examples.csv" else [])
    with pytest.raises(CommandError, match="leakage"):  # the check guards the CURRENT prompt version
        run_eval(tmp_path, "--custom-cohort", prompt_version=extraction.PROMPT_VERSION)
