"""extract-v4 / validator-3 (offline) — the FROZEN candidate before extract-v5, kept as history.

The runtime now uses extract-v5 / validator-5 / acceptance-v2 (tests/test_extract_v5.py). This file keeps:
* the legacy validator rules (every "other" subtype flagged), called with the legacy prompt version explicitly;
* human corrections, which still use the legacy structural rules and may deliberately choose an "other" subtype;
* no silent mixing: historical extract-v3/v4 rows are never reused, relabelled or selected as extract-v5 results;
* the job guard for jobs drafted under an earlier prompt version;
* PROMPT CONTENT checks of the frozen v4 text (they only show that the text exists, not that a model follows it).
All messages and model outputs are invented; nothing here measures real model accuracy.
"""
import pytest

from feedback import taxonomy
from feedback.ai import extraction
from feedback.models import AnalysisJob, IssueMention, LLMRequestLog, MessageAnalysis
from feedback.services import corrections, evaluation, jobs
from feedback.services.analysis import AnalysisService
from tests import factories, v5
from tests.test_extract_v3 import asp, out

OTHER_PAIRS = [(c, "other") for c in taxonomy.CATEGORIES]  # all nine categories have an "other" subtype


def validate_v4(data, text):
    return extraction.validate_extraction(data, text, prompt_version="extract-v4")


def test_versions():
    assert (extraction.LEGACY_PROMPT_VERSION, extraction.LEGACY_VALIDATOR_VERSION) == ("extract-v4", "validator-3")
    assert (extraction.PROMPT_VERSION, extraction.VALIDATOR_VERSION, extraction.ACCEPTANCE_POLICY) == (
        "extract-v5", "validator-5", "acceptance-v3")


# ------------------------------------------------------------------ legacy rule: every "other" subtype goes to review
@pytest.mark.parametrize("cat,sub", OTHER_PAIRS)
def test_every_other_subtype_is_flagged(cat, sub):
    text = "something about the service is not right for me"
    r = validate_v4(out([asp(cat, sub, "not right for me")], mtype="feature_request"
                        if cat == "feature_request" else "complaint"), text)
    assert [(a.category, a.subtype) for a in r.aspects] == [(cat, sub)]  # accepted (kept for the reviewer) ...
    assert r.review_reasons == ["aspect_0_uncertain_subtype"] and r.needs_review  # ... but flagged
    assert r.audit["flagged_aspects"] == [{"index": 0, "reasons": ["uncertain_subtype"]}]
    assert r.audit["validator_version"] == "validator-3"


# ------------------------------------------------------------------ human corrections keep their deliberate "other"
@pytest.mark.django_db
@pytest.mark.parametrize("cat", ["feature_request", "other_unclear", "playback_performance"])
def test_reviewer_may_choose_an_other_subtype(analyst, cat):
    text = "the volume resets to max every time I connect"
    m, llm = v5.run_with(v5.out([v5.obs(f"{cat}.other", "the volume resets to max", mapping="taxonomy_gap")],
                                mtype="feature_request" if cat == "feature_request" else "complaint"), text)
    assert llm.status == "needs_review"
    before = (llm.status, list(llm.review_reasons), llm.validated_output, llm.extraction_audit)
    human = corrections.correct_analysis(
        m, analyst, message_type="complaint",
        aspects=[{"category": cat, "subtype": "other", "evidence": "the volume resets to max every time"}])
    assert human.source == "human" and human.status == "succeeded" and human.is_current
    assert IssueMention.objects.get(analysis=human, is_active=True).issue.key == f"{cat}.other"
    llm.refresh_from_db()
    assert not llm.is_current
    assert (llm.status, llm.review_reasons, llm.validated_output, llm.extraction_audit) == before  # history intact


@pytest.mark.django_db
def test_correction_still_rejects_evidence_not_in_the_message(analyst):
    m = factories.message(text="the volume resets to max every time I connect")
    from feedback.services.actions import ActionError
    with pytest.raises(ActionError, match="evidence_not_in_message"):
        corrections.correct_analysis(m, analyst, message_type="complaint",
                                     aspects=[{"category": "other_unclear", "subtype": "other",
                                               "evidence": "words the customer never wrote"}])


# ------------------------------------------------------------------ no silent mixing with earlier configurations
def _historical_row(message, prompt_version="extract-v3", validator="validator-2"):
    return MessageAnalysis.objects.create(
        message=message, provider="openai", model_name="gpt-4o-mini", prompt_version=prompt_version, is_mock=False,
        source="llm", status="succeeded", is_current=True, message_type="feature_request", is_complaint=False,
        validated_output={"message_type": "feature_request", "is_complaint": False, "overall_sentiment": "neutral",
                          "review_reasons": [], "aspects": [{
                              "category": "feature_request", "subtype": "other", "sentiment": "neutral",
                              "summary": "x", "evidence": "sort by date", "start": 0, "end": 12,
                              "evidence_basis": "explicit", "related_symptoms": []}]},
        extraction_audit={"validator_version": validator, "prompt_version": prompt_version,
                          "origin": "provider_response"})


@pytest.mark.django_db
@pytest.mark.parametrize("version,validator", [("extract-v3", "validator-2"), ("extract-v4", "validator-3")])
def test_historical_results_are_kept_and_never_reused_or_relabelled(settings, version, validator):
    text = "please let me sort by date added"
    old_msg = factories.message(text=text)
    old = _historical_row(old_msg, version, validator)
    snapshot = (old.status, old.prompt_version, old.validated_output, old.extraction_audit, old.extraction_config_id)
    client, calls = v5.real_client_with(settings, v5.out([v5.obs("feature_request.new_feature", "sort by date added",
                                                                 sent="neutral")], mtype="feature_request"))
    new_msg = factories.message(text=text)
    AnalysisService(client).run(limit=1, message_ids=[new_msg.pk])
    new = new_msg.analyses.get()
    assert len(calls) == 1 and new.reused_from is None and new.prompt_version == "extract-v5"
    old.refresh_from_db()
    assert (old.status, old.prompt_version, old.validated_output, old.extraction_audit,
            old.extraction_config_id) == snapshot  # never given the new identity, never relabelled
    ids = [old_msg.source_message_id, new_msg.source_message_id]
    hist = evaluation.select_predictions(evaluation.EvalConfig("openai", "gpt-4o-mini", version), ids)
    cur = evaluation.select_predictions(evaluation.EvalConfig("openai", "gpt-4o-mini", "extract-v5"), ids)
    assert set(hist) == {old_msg.source_message_id} and set(cur) == {new_msg.source_message_id}


@pytest.mark.django_db
def test_job_created_for_an_earlier_prompt_version_stops_before_any_request(settings, manager):
    client, calls = v5.real_client_with(settings, v5.out([]))
    m = factories.message(text="I was charged twice")
    job = jobs.create_job(user=manager, selection="message_ids", message_ids=[m.pk], max_messages=1, client=client,
                          stop_on_error=True)
    AnalysisJob.objects.filter(pk=job.pk).update(prompt_version="extract-v4")  # a job drafted before extract-v5
    jobs.authorize(AnalysisJob.objects.get(pk=job.pk), manager)
    done = jobs.run_job(job.pk, client=client)
    assert done.status == "stopped" and "Prompt version changed" in done.stop_reason
    assert calls == [] and not LLMRequestLog.objects.exists() and not MessageAnalysis.objects.exists()


# ------------------------------------------------------------------ PROMPT CONTENT of the frozen v4 text
def test_v4_prompt_states_the_clarified_rules():
    p = extraction.LEGACY_SYSTEM_PROMPT
    for phrase in ("a question that reports\n     a failure the customer experienced",
                   "Asking how to change an existing setting is a question, not a request for a new feature",
                   '"help me" or "please fix it" is not a customer_support aspect',
                   "Never split one request into its goal and its condition",
                   "one\n     removal into a complaint plus a request to restore it",
                   "It must show this aspect's specific category and subtype",
                   "is\n     explicit evidence of that error, not of an outage. Never guess what a [link] points to.",
                   "never list a request for help as a symptom",
                   "Never add emotions, intentions\n   or events the customer did not state",
                   'needs_review: true for every "other" subtype'):
        assert phrase in p, phrase
