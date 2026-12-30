"""extract-v5 / validator-5 / acceptance-v2 (offline).

DETERMINISTIC tests of the application: the output contract, structural validation, per-observation decisions,
partial acceptance, review provenance, identity-bound reuse and jobs, audit sanitisation and the admission bound.
Every message and model output is INVENTED and every provider reply is simulated (mock provider or the installed
openai SDK over a fake HTTP transport). These tests do NOT show that a real model follows the decision guide or
classifies accurately; prompt-content tests only show that the text exists.
"""
import json

import pytest
from django.core.exceptions import PermissionDenied

from feedback import decision_guide, taxonomy
from feedback.ai import extraction, identity
from feedback.ai.extraction import ExtractionSchemaError, validate_v5
from feedback.models import (AnalysisJob, ExtractionConfig, ExtractionObservation, IssueMention, LLMRequestLog,
                             MessageAnalysis, ObservationDecision)
from feedback.services import acceptance, jobs
from feedback.services.actions import ActionError
from feedback.services.analysis import AnalysisService
from tests import factories
from tests.v5 import mock_service, obs, out, real_client_with, run_with

TEXT = "I was charged twice this month and the app crashes when I open a playlist"


def decisions(r):
    return [(o.index, o.decision, o.mapping, o.reasons) for o in r.observations]


# ------------------------------------------------------------------ contract and schema
def test_versions_and_contract():
    assert (extraction.PROMPT_VERSION, extraction.VALIDATOR_VERSION, extraction.ACCEPTANCE_POLICY,
            extraction.CONTEXT_POLICY) == ("extract-v5", "validator-5", "acceptance-v3", "context-root-only-v1")
    s = extraction.OUTPUT_SCHEMA
    assert set(s["required"]) == {"message_type", "overall_sentiment", "observations", "concern"}
    assert "is_complaint" not in s["properties"]  # derived in code, never self-certified by the model
    item = s["properties"]["observations"]["items"]
    assert item["properties"]["mapping"]["enum"] == ["known_mapping", "taxonomy_gap", "insufficient_context"]
    assert "invalid_output" not in item["properties"]["mapping"]["enum"]  # derived by the validator only
    assert item["properties"]["basis"]["enum"] == ["explicit", "hedged"]


def test_issue_key_enum_is_exactly_the_valid_taxonomy_pairs():
    keys = extraction.OUTPUT_SCHEMA["properties"]["observations"]["items"]["properties"]["issue_key"]["enum"]
    valid = {taxonomy.issue_key(c, s) for c, d in taxonomy.CATEGORIES.items() for s in d["subtypes"]}
    assert set(keys) == valid and len(keys) == len(valid)
    assert "application_errors.service_outage" not in keys  # a cross-category pair cannot be generated


# ------------------------------------------------------------------ structural validation and automatic decisions
def test_independent_explicit_observations_are_both_accepted():
    r = validate_v5(out([obs("billing_subscription.unexpected_charge", "charged twice"),
                         obs("application_errors.app_crash", "the app crashes when I open a playlist")]), TEXT)
    assert [d[1] for d in decisions(r)] == ["accepted", "accepted"] and not r.needs_review
    assert r.is_complaint is True and [TEXT[a.start:a.end] for a in r.aspects] == [a.evidence for a in r.aspects]


def test_failure_question_is_kept_and_neutral_question_is_clean():
    text = "why does my queue reset every time I close the app?"
    r = validate_v5(out([obs("recommendations_ads.autoplay_shuffle", "my queue reset every time")]), text)
    assert decisions(r)[0][1] == "accepted"  # a question that reports a failure keeps its observation
    clean = validate_v5(out([], mtype="question"), "when is the new album out?")
    assert not clean.needs_review and clean.observations == [] and clean.is_complaint is False


def test_observation_on_question_type_is_held_for_review_not_discarded():
    text = "why does my queue reset every time I close the app?"
    r = validate_v5(out([obs("recommendations_ads.autoplay_shuffle", "my queue reset every time")],
                        mtype="question"), text)
    assert decisions(r) == [(0, "pending", "known_mapping", ["held_message_type_contradiction"])]
    assert "observations_on_question_message" in r.review_reasons and r.aspects == []


@pytest.mark.parametrize("mtype,keys,reason", [
    ("feature_request", ["application_errors.app_crash"], "problem_observation_on_feature_request_message"),
    ("complaint", ["feature_request.new_feature"], "only_feature_requests_on_complaint_message"),
])
def test_type_and_observation_contradictions_hold_the_whole_message(mtype, keys, reason):
    text = "please add a sleep timer, the app crashes"
    evidence = {"application_errors.app_crash": "the app crashes", "feature_request.new_feature": "add a sleep timer"}
    r = validate_v5(out([obs(k, evidence[k]) for k in keys], mtype=mtype), text)
    assert reason in r.review_reasons and all(o.decision == "pending" for o in r.observations) and not r.aspects


def test_mixed_complaint_and_request_both_accepted():
    text = "the app crashes on start, and please add a sleep timer"
    r = validate_v5(out([obs("application_errors.app_crash", "the app crashes on start"),
                         obs("feature_request.new_feature", "please add a sleep timer", sent="neutral")]), text)
    assert [o.decision for o in r.observations] == ["accepted", "accepted"] and not r.needs_review


@pytest.mark.parametrize("o,reasons,mapping", [
    (obs("playback_performance.service_outage", "is the site down", basis="hedged"), ["hedged_report"],
     "known_mapping"),
    (obs("application_errors.other", "the app does a weird thing"), ["unspecific_subtype"], "known_mapping"),
    (obs("application_errors.other", "the app does a weird thing", mapping="taxonomy_gap"), ["taxonomy_gap"],
     "taxonomy_gap"),
    (obs("other_unclear.other", "same problem again", mapping="insufficient_context"), ["insufficient_context"],
     "insufficient_context"),
])
def test_pending_cases_are_kept_visible_and_not_accepted(o, reasons, mapping):
    text = "is the site down? the app does a weird thing, same problem again"
    r = validate_v5(out([o]), text)
    assert decisions(r) == [(0, "pending", mapping, reasons)] and r.needs_review and r.aspects == []


@pytest.mark.parametrize("o,code", [
    (obs("application_errors.service_outage", "the app is down"), "invalid_issue_key"),  # cross-category pair
    (obs("billing_subscription.refund_request", "I want a refund"), "evidence_not_in_message"),
    (obs("application_errors.app_crash", "😡😡"), "evidence_without_letters_or_digits"),
    ({**obs("application_errors.app_crash", "the app is down"), "basis": "inferred"}, "invalid_basis"),
    ({**obs("application_errors.app_crash", "the app is down"), "mapping": "invalid_output"}, "invalid_mapping"),
    (obs("application_errors.app_crash", "the app is down", desc="  "), "empty_description"),
])
def test_invalid_output_is_never_repaired_into_a_label(o, code):
    text = "the app is down again 😡😡"
    r = validate_v5(out([o]), text)
    ob = r.observations[0]
    assert ob.mapping == "invalid_output" and ob.decision == "pending" and code in ob.reasons
    assert r.aspects == [] and f"observation_0_{code}" in r.review_reasons
    if code == "invalid_issue_key":
        assert (ob.category, ob.subtype) == ("", "")  # not remapped to playback_performance.service_outage


def test_duplicates_over_max_and_concern():
    text = "charged twice charged twice"
    many = [obs("billing_subscription.unexpected_charge", "charged twice")] * (extraction.MAX_OBSERVATIONS + 1)
    r = validate_v5(out(many), text)
    assert [o.decision for o in r.observations] == ["accepted"] + ["rejected"] * extraction.MAX_OBSERVATIONS
    assert r.observations[1].reasons == ["duplicate_observation"]  # same quote again: a real duplicate
    assert r.observations[-1].reasons == ["over_max_observations"]
    assert "too_many_observations_truncated" in r.review_reasons
    held = validate_v5(out([obs("billing_subscription.unexpected_charge", "charged twice")], concern="sarcasm?"), text)
    assert held.observations[0].reasons == ["held_model_concern"] and held.review_reasons[0] == "model_concern: sarcasm?"


def test_complaint_without_observations_and_truncation_need_review():
    r = validate_v5(out([]), "this is so annoying")
    assert r.review_reasons == ["no_observations_for_complaint"]
    body, _ = extraction.prepared_body(TEXT, 30)  # the visible prefix that was actually transmitted
    t = validate_v5(out([obs("billing_subscription.unexpected_charge", "charged twice")]), TEXT, truncated=True,
                    transmitted_text=body)
    assert "input_truncated" in t.review_reasons and t.observations[0].decision == "accepted"  # visible prefix
    unknown = validate_v5(out([obs("billing_subscription.unexpected_charge", "charged twice")]), TEXT, truncated=True)
    assert unknown.observations[0].reasons == ["evidence_not_in_transmitted_text"]  # body unknown: not automatic


@pytest.mark.parametrize("bad", [
    {}, {"message_type": "rant", "overall_sentiment": "negative", "observations": [], "concern": ""},
    {"message_type": "complaint", "overall_sentiment": "angry", "observations": [], "concern": ""},
    {"message_type": "complaint", "overall_sentiment": "negative", "observations": "none", "concern": ""},
    {"message_type": "complaint", "overall_sentiment": "negative", "observations": ["x"], "concern": ""},
    {"message_type": "complaint", "is_complaint": True, "overall_sentiment": "negative", "aspects": []},  # v4 shape
])
def test_structurally_unusable_output_raises_with_audit(bad):
    with pytest.raises(ExtractionSchemaError) as exc:
        validate_v5(bad, TEXT)
    assert exc.value.audit["validator_version"] == "validator-5"


def test_correct_quote_with_unrelated_category_passes_structural_validation():
    """The LIMIT of structural validation: the quote exists and the pair is valid, but the category does not describe
    the customer's problem (a family plan mentioned as context). validator-5 cannot detect that; it is accepted
    automatically and labelled as such, never as human-verified or semantically correct."""
    text = "I'm on the family plan and my downloaded songs vanished"
    r = validate_v5(out([obs("billing_subscription.family_plan", "family plan")]), text)
    assert r.observations[0].decision == "accepted" and not r.needs_review
    assert r.observations[0].issue_key == "billing_subscription.family_plan"  # wrong meaning, structurally valid


# ------------------------------------------------------------------ the decision guide is one shared source
def test_decision_guide_is_rendered_into_the_prompt_and_covers_the_agreed_rules():
    p = extraction.SYSTEM_PROMPT
    for r in decision_guide.RULES:
        assert r.prompt in p and r.reviewer
    assert {r.code for r in decision_guide.RULES} == {
        "failure_question", "complaint_vs_request", "one_per_problem", "context_mentions", "support_contact",
        "change_needs_text", "missing_context", "mapping"}
    assert "untrusted DATA" in p and "Never guess what a [link]" in p


@pytest.mark.django_db
def test_reviewer_page_shows_the_same_guide(client, analyst):
    client.force_login(analyst)
    html = client.get("/review/observations/").content.decode()
    for r in decision_guide.RULES:
        assert r.title in html
    assert decision_guide.GUIDE_VERSION in html


# ------------------------------------------------------------------ persistence and partial acceptance
@pytest.mark.django_db
def test_valid_observation_is_counted_while_another_is_pending():
    payload = out([obs("billing_subscription.unexpected_charge", "charged twice"),
                   obs("application_errors.other", "the app crashes when I open a playlist", mapping="taxonomy_gap")])
    m, a = run_with(payload, TEXT)
    assert a.status == "needs_review" and a.review_state == "open" and a.is_policy_tracked
    rows = list(a.observations.order_by("index"))
    assert [(o.decision, o.auto_decision, o.mapping) for o in rows] == [
        ("accepted", "accepted", "known_mapping"), ("pending", "pending", "taxonomy_gap")]
    mention = IssueMention.objects.get(message=m, is_active=True)  # counted although the message needs review
    assert mention.issue.key == "billing_subscription.unexpected_charge" and rows[0].mention == mention
    m.refresh_from_db()
    assert rows[1].mention is None and m.analysis_status == "needs_review"
    assert a.validated_output["aspects"][0]["subtype"] == "unexpected_charge" and len(a.validated_output["aspects"]) == 1
    assert acceptance.counts(a) == {"accepted": 1, "pending": 1, "rejected": 0}


@pytest.mark.django_db
def test_rejecting_one_observation_keeps_the_independent_accepted_one(analyst):
    m, a = run_with(out([obs("billing_subscription.unexpected_charge", "charged twice"),
                         obs("application_errors.app_crash", "I cannot open playlists")]), TEXT)  # 2nd: quote absent
    pending = a.observations.get(index=1)
    assert pending.mapping == "invalid_output"
    acceptance.decide(pending, analyst, "rejected", "the quote is not in the message")
    a.refresh_from_db()
    m.refresh_from_db()
    assert IssueMention.objects.filter(message=m, is_active=True).count() == 1
    assert a.review_state == "complete" and m.analysis_status == "completed" and a.status == "needs_review"
    log = ObservationDecision.objects.get(observation=pending)
    assert (log.actor, log.from_decision, log.to_decision, log.reason) == (analyst, "pending", "rejected",
                                                                           "the quote is not in the message")


@pytest.mark.django_db
def test_reviewed_acceptance_records_provenance_and_is_idempotent(analyst):
    m, a = run_with(out([obs("application_errors.other", "the app crashes when I open a playlist",
                             mapping="taxonomy_gap")]), TEXT)
    o = a.observations.get()
    acceptance.decide(o, analyst, "accepted", "a specific crash", issue_key="application_errors.app_crash")
    o.refresh_from_db()
    assert (o.decision, o.auto_decision, o.decision_source, o.decided_by, o.issue.key) == (
        "accepted", "pending", "human", analyst, "application_errors.app_crash")
    log = o.decisions.get()
    assert log.before["decision"] == "pending" and log.after["issue_key"] == "application_errors.app_crash"
    assert log.after["changed_from_proposal"] is True and log.after["broad_bucket"] is False
    first_mention = o.mention_id
    acceptance.decide(o, analyst, "accepted", "confirmed again", issue_key="application_errors.app_crash")
    acceptance.decide(o, analyst, "rejected", "on second thought not a crash")
    assert not IssueMention.objects.filter(message=m, is_active=True).exists()
    acceptance.decide(o, analyst, "accepted", "it is a crash after all", issue_key="application_errors.app_crash")
    o.refresh_from_db()
    assert o.mention_id == first_mention  # re-activated, never duplicated
    assert IssueMention.objects.filter(message=m).count() == 1 and o.decisions.count() == 4


@pytest.mark.django_db
def test_reviewer_may_accept_a_broad_bucket_with_real_evidence(analyst):
    m, a = run_with(out([obs("application_errors.other", "the app does a weird thing", mapping="taxonomy_gap")]),
                    "the app does a weird thing with my lyrics")
    o = a.observations.get()
    acceptance.decide(o, analyst, "accepted", "no specific subtype exists yet")
    assert o.decisions.get().after["broad_bucket"] is True
    assert IssueMention.objects.get(message=m, is_active=True).issue.key == "application_errors.other"


@pytest.mark.django_db
@pytest.mark.parametrize("kwargs,match", [
    ({"evidence": "words never written"}, "copied exactly"),
    ({"evidence": "😡"}, "copied exactly"),
    ({"issue_key": "application_errors.service_outage"}, "valid issue"),
])
def test_review_uses_the_same_evidence_rules(analyst, kwargs, match):
    m, a = run_with(out([obs("application_errors.other", "weird thing", mapping="taxonomy_gap")]),
                    "the app does a weird thing 😡")
    with pytest.raises(ActionError, match=match):
        acceptance.decide(a.observations.get(), analyst, "accepted", "reason", **kwargs)
    assert not IssueMention.objects.exists()


@pytest.mark.django_db
def test_review_needs_permission_reason_and_a_current_analysis(viewer, analyst):
    m, a = run_with(out([obs("application_errors.other", "weird thing", mapping="taxonomy_gap")]), "a weird thing")
    o = a.observations.get()
    with pytest.raises(PermissionDenied):
        acceptance.decide(o, viewer, "accepted", "reason")
    with pytest.raises(ActionError, match="reason"):
        acceptance.decide(o, analyst, "accepted", "   ")
    MessageAnalysis.objects.filter(pk=a.pk).update(is_current=False)
    with pytest.raises(ActionError, match="no longer current"):
        acceptance.decide(o, analyst, "accepted", "reason")


@pytest.mark.django_db
def test_second_acceptance_in_the_same_bucket_shares_the_root_mention(analyst):
    """Two accepted observations of one root in one bucket: one shared counted mention (the root counts once per
    bucket); rejecting either one never switches off the other's signal."""
    text = "charged twice and then charged again"
    m, a = run_with(out([obs("billing_subscription.unexpected_charge", "charged twice"),
                         obs("billing_subscription.other", "charged again", mapping="taxonomy_gap")]), text)
    first, second = a.observations.get(index=0), a.observations.get(index=1)
    acceptance.decide(second, analyst, "accepted", "a second, separate charge",
                      issue_key="billing_subscription.unexpected_charge")
    second.refresh_from_db()
    assert second.mention_id == first.mention_id
    assert IssueMention.objects.filter(message=m, is_active=True).count() == 1
    acceptance.decide(first, analyst, "rejected", "the first quote is not a charge problem")
    shared = IssueMention.objects.get(pk=second.mention_id)
    assert shared.is_active and shared.evidence_text == "charged again"  # now shows the remaining supporter
    acceptance.decide(second, analyst, "rejected", "neither is")
    assert not IssueMention.objects.filter(message=m, is_active=True).exists()


@pytest.mark.django_db
def test_message_wide_hold_then_review_and_close(analyst):
    m, a = run_with(out([obs("billing_subscription.unexpected_charge", "charged twice")], concern="maybe sarcasm"),
                    "lol charged twice, great service")
    assert not IssueMention.objects.exists() and a.observations.get().reasons == ["held_model_concern"]
    acceptance.decide(a.observations.get(), analyst, "accepted", "it is a real duplicate charge")
    a.refresh_from_db()
    assert IssueMention.objects.filter(is_active=True).count() == 1 and a.review_state == "open"  # concern unresolved
    acceptance.close_review(a, analyst, "not sarcasm")
    a.refresh_from_db()
    m.refresh_from_db()
    assert a.review_state == "complete" and m.analysis_status == "completed" and a.review_closed_by == analyst


@pytest.mark.django_db
def test_close_review_refused_while_observations_are_pending(analyst):
    m, a = run_with(out([obs("application_errors.other", "weird thing", mapping="taxonomy_gap")]), "a weird thing")
    with pytest.raises(ActionError, match="pending"):
        acceptance.close_review(a, analyst, "done")


@pytest.mark.django_db
def test_failed_output_has_no_observations_and_reprocessing_creates_no_duplicates():
    m = factories.message(text=TEXT)
    calls = {"n": 0}

    def responder(s, u):
        calls["n"] += 1
        return "{not json" if calls["n"] == 1 else json.dumps(out([obs("billing_subscription.unexpected_charge",
                                                                       "charged twice")]))
    svc = mock_service(responder)
    svc.run(limit=5)
    a = m.analyses.get()
    assert a.status == "failed" and not a.observations.exists()
    svc.run(limit=5)  # failed -> retried in place
    svc.run(limit=5)  # done -> nothing selected
    a = m.analyses.get()
    assert a.status == "succeeded" and a.observations.count() == 1
    assert IssueMention.objects.filter(message=m, is_active=True).count() == 1


@pytest.mark.django_db
def test_input_preparation_is_recorded_root_only_with_truncation(settings):
    settings.LLM = {**settings.LLM, "MAX_INPUT_CHARS": 20}
    seen = []

    def responder(s, u):
        seen.append(u)
        return json.dumps(out([obs("billing_subscription.unexpected_charge", "charged twice")]))
    m = factories.message(text=TEXT)
    mock_service(responder).run(limit=1)
    a = m.analyses.get()
    assert seen[0].endswith("<customer_message>\nI was charged twice \n[message truncated]\n</customer_message>")
    assert a.input_context["truncated"] is True and a.input_context["root_only"] is True
    assert a.input_context["decision_time"] == m.created_at.isoformat() and "input_truncated" in a.review_reasons


# ------------------------------------------------------------------ identity, uniqueness, reuse and jobs
@pytest.mark.django_db
def test_identity_is_canonical_secret_free_and_stable(settings):
    d1 = identity.definition("openai", "gpt-4o-mini")
    settings.LLM = {**settings.LLM, "OPENAI_API_KEY": "sk-should-never-appear", "OPENAI_BASE_URL": "https://x"}
    d2 = identity.definition("openai", "gpt-4o-mini")
    assert identity.config_hash(d1) == identity.config_hash(d2)
    dumped = json.dumps(d2)
    assert "sk-should-never-appear" not in dumped and "https://x" not in dumped
    assert {"prompt_sha256", "schema_sha256", "taxonomy_sha256", "validator_version", "acceptance_policy",
            "decision_guide_version", "preprocessing"} <= set(d1)
    settings.LLM = {**settings.LLM, "MAX_INPUT_CHARS": 999}
    assert identity.config_hash(identity.definition("openai", "gpt-4o-mini")) != identity.config_hash(d1)


@pytest.mark.django_db
def test_validator_only_change_keeps_both_results(monkeypatch):
    m = factories.message(text=TEXT)
    payload = out([obs("billing_subscription.unexpected_charge", "charged twice")])
    mock_service(payload).run(limit=1)
    first = m.analyses.get()
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-4-test")
    mock_service(payload).run(limit=1, message_ids=[m.pk])
    assert m.analyses.count() == 2  # a new row, not an overwrite of the earlier configuration's result
    first.refresh_from_db()
    assert not first.is_current and first.status == "succeeded" and first.extraction_config.validator_version == \
        "validator-5"
    assert m.analyses.get(is_current=True).extraction_config.validator_version == "validator-4-test"
    assert ExtractionConfig.objects.count() == 2
    assert IssueMention.objects.filter(message=m, is_active=True).count() == 1  # old mention superseded, not doubled


@pytest.mark.django_db
def test_legacy_rows_keep_their_original_uniqueness():
    m = factories.message(text=TEXT)
    MessageAnalysis.objects.create(message=m, provider="openai", model_name="gpt-4o-mini",
                                   prompt_version="extract-v4", is_mock=False, source="llm", status="succeeded")
    from django.db import IntegrityError, transaction
    with pytest.raises(IntegrityError), transaction.atomic():
        MessageAnalysis.objects.create(message=m, provider="openai", model_name="gpt-4o-mini",
                                       prompt_version="extract-v4", is_mock=False, source="llm", status="failed")


@pytest.mark.django_db
def test_succeeded_result_is_reused_and_partial_result_never_is(settings):
    full = out([obs("billing_subscription.unexpected_charge", "charged twice")])
    partial = out([obs("billing_subscription.unexpected_charge", "charged twice"),
                   obs("application_errors.other", "the app crashes when I open a playlist", mapping="taxonomy_gap")])
    client, calls = real_client_with(settings, lambda n: full if n == 1 else partial)
    m1, m2 = factories.message(text=TEXT), factories.message(text=TEXT)
    AnalysisService(client).run(limit=1, message_ids=[m1.pk])
    AnalysisService(client).run(limit=1, message_ids=[m2.pk])
    a1, a2 = m1.analyses.get(), m2.analyses.get()
    assert len(calls) == 1 and a2.reused_from == a1 and a2.status == "succeeded" and a2.input_tokens == 0
    assert a2.observations.count() == 1 and a2.extraction_audit["origin"] == "reused_accepted_output"
    assert IssueMention.objects.filter(message=m2, is_active=True).count() == 1
    # a partially accepted (needs_review) result is never copied as a full success
    m3, m4 = factories.message(text=TEXT + " again"), factories.message(text=TEXT + " again")
    AnalysisService(client).run(limit=1, message_ids=[m3.pk])
    AnalysisService(client).run(limit=1, message_ids=[m4.pk])
    a3, a4 = m3.analyses.get(), m4.analyses.get()
    assert a3.status == "needs_review" and a4.reused_from is None and len(calls) == 3
    assert a4.status == "needs_review" and acceptance.counts(a4) == {"accepted": 1, "pending": 1, "rejected": 0}


@pytest.mark.django_db
def test_configuration_mismatch_blocks_reuse(settings, monkeypatch):
    client, calls = real_client_with(settings, out([obs("billing_subscription.unexpected_charge", "charged twice")]))
    m1, m2 = factories.message(text=TEXT), factories.message(text=TEXT)
    AnalysisService(client).run(limit=1, message_ids=[m1.pk])
    monkeypatch.setattr(extraction, "ACCEPTANCE_POLICY", "acceptance-v1-test")  # same prompt, other policy
    AnalysisService(client).run(limit=1, message_ids=[m2.pk])
    assert len(calls) == 2 and m2.analyses.get().reused_from is None


@pytest.mark.django_db
def test_job_bound_to_identity_stops_on_any_configuration_change(settings, manager, monkeypatch):
    client, calls = real_client_with(settings, out([]))
    m = factories.message(text="when is the new album out?")
    job = jobs.create_job(user=manager, selection="message_ids", message_ids=[m.pk], max_messages=1, client=client)
    assert job.extraction_config.config_hash == identity.config_hash(identity.definition("openai", "gpt-4o-mini"))
    jobs.authorize(job, manager)
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-4-test")  # prompt version unchanged
    done = jobs.run_job(job.pk, client=client)
    assert done.status == "stopped" and "Extraction configuration changed" in done.stop_reason
    assert calls == [] and not LLMRequestLog.objects.exists() and not MessageAnalysis.objects.exists()


@pytest.mark.django_db
def test_job_without_identity_is_refused(settings, manager):
    client, calls = real_client_with(settings, out([]))
    m = factories.message(text="when is the new album out?")
    job = jobs.create_job(user=manager, selection="message_ids", message_ids=[m.pk], max_messages=1, client=client)
    AnalysisJob.objects.filter(pk=job.pk).update(extraction_config=None)  # a job from before identities existed
    jobs.authorize(AnalysisJob.objects.get(pk=job.pk), manager)
    done = jobs.run_job(job.pk, client=client)
    assert done.status == "stopped" and "no extraction-configuration identity" in done.stop_reason and calls == []


# ------------------------------------------------------------------ real SDK path, provenance and audit
@pytest.mark.django_db
def test_installed_sdk_sends_the_v5_schema_strictly_and_records_the_returned_model(settings):
    client, calls = real_client_with(settings, out([obs("playback_performance.service_outage",
                                                        "the app is down again")]))
    m = factories.message(text="the app is down again since this morning")
    AnalysisService(client).run(limit=1, message_ids=[m.pk])
    rf = calls[0]["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"] == extraction.OUTPUT_SCHEMA
    assert calls[0]["messages"][0]["content"] == extraction.SYSTEM_PROMPT
    a = m.analyses.get()
    assert a.status == "succeeded" and a.provider_model_id == "gpt-4o-mini-2024-07-18"  # as reported, not invented
    assert a.model_name == "gpt-4o-mini" and a.extraction_config.model_name == "gpt-4o-mini"
    assert a.extraction_audit["origin"] == "provider_response" and "sk-test" not in json.dumps(a.extraction_audit)
    assert IssueMention.objects.get(analysis=a).issue.key == "playback_performance.service_outage"


@pytest.mark.django_db
def test_v5_audit_is_redacted_size_limited_and_keeps_rejected_quotes():
    text = "my payment fails every time"
    payload = out([obs("billing_subscription.payment_failure", "my payment fails",
                       desc="The customer (jane.doe@example.com, +44 7911 123456) reports it. My name is Jane Doe"),
                   obs("billing_subscription.unexpected_charge", "card 4111 1111 1111 1111 charged")]
                  + [obs("other_unclear.other", "fails", mapping="insufficient_context")] * 8)
    payload["debug_headers"] = {"Authorization": "Bearer sk-live-secret"}
    m, a = run_with(payload, text)
    dumped = json.dumps(a.extraction_audit, ensure_ascii=False)
    for secret in ("jane.doe@example.com", "+44 7911 123456", "4111 1111 1111 1111", "Jane Doe", "sk-live-secret",
                   "Bearer"):
        assert secret not in dumped, secret
    san = a.extraction_audit["sanitization"]
    assert {"email", "phone", "card", "name"} <= set(san["redacted"])
    assert san["dropped_unknown_fields"] == ["debug_headers"] and san["omitted_aspects"] == 10 - 8
    assert [d["decision"] for d in a.extraction_audit["decisions"]][:2] == ["accepted", "pending"]
    assert a.observations.count() == 10 and a.observations.filter(decision="rejected").count() == 6


@pytest.mark.django_db
def test_audit_and_input_context_never_leave_through_the_api(client, viewer):
    m, a = run_with(out([obs("account_access.login_failure", "a quote the customer never wrote")]), "I cannot log in")
    client.force_login(viewer)
    body = client.get(f"/api/messages/{m.pk}/").json()
    analysis = body["analyses"][0]
    assert "extraction_audit" not in analysis and "input_context" not in analysis
    assert analysis["observation_counts"] == {"accepted": 0, "pending": 1, "rejected": 0}
    assert analysis["acceptance_policy"] == "acceptance-v3" and analysis["review_state"] == "open"
    obs_body = client.get(f"/api/observations/?message={m.pk}").json()["results"][0]
    assert set(obs_body) >= {"decision", "auto_decision", "mapping", "proposed_key"}
    assert "extraction_audit" not in json.dumps(obs_body)


# ------------------------------------------------------------------ admission bound (limits unchanged)
@pytest.mark.django_db
def test_worst_case_admission_fits_the_unchanged_limits(settings):
    est = jobs.per_message_estimate("openai")
    assert settings.LLM["MAX_INPUT_TOKENS_PER_REQUEST"] == 4000 and settings.LLM["MAX_INPUT_CHARS"] == 1000
    assert est["input_tokens"] == 3249 <= 4000  # pinned: a prompt/schema change that grows it must be reviewed
    assert est["max_output_tokens"] == settings.LLM["MAX_OUTPUT_TOKENS"] == 1024
    longest, truncated = extraction.build_user_prompt_v5("x" * 1001, 1000)
    assert truncated and extraction.TRUNCATION_MARKER in longest
    import json as _json
    from feedback.services.llm_budget import estimate_tokens
    assert est["input_tokens"] == estimate_tokens(extraction.SYSTEM_PROMPT, longest,
                                                  _json.dumps(extraction.OUTPUT_SCHEMA))
