"""Regressions for the independent review of 2026-10-15 (findings R1–R7; archive sha256 da3c6f03…).

The reviewer's eight probes are kept here with their invariants. R1 is adapted to the new explicit identity selector
(the reviewer's harness called the triple-only selector before its own `pytest.raises`); it still refuses the
ambiguous selection and additionally checks that each identity is scored from its own predictions. Each finding has
further cases. Invented data only; no provider request. Software checks, not model-quality measurements.
"""
import json
from datetime import timedelta

import pytest
from django.core.management import CommandError, call_command

from feedback.ai import extraction, identity
from feedback.ai.client import LLMClient
from feedback.models import (ActionItem, AnalysisJob, ClusterEvent, ClusterMembership, IssueAlert, IssueMention,
                             LLMRequestLog, MessageAnalysis)
from feedback.services import acceptance, clusters, evaluation, jobs, trends
from feedback.services.actions import ActionError
from feedback.services.evaluation import EvalConfig, GoldItem
from feedback.services.trends_v2 import ALERT_FINGERPRINT_FORMAT, TrendServiceV2
from tests import factories
from tests.fake_openai import provider as fake_openai_provider
from tests.test_trends_v2 import CHARGE, END, WEEK, analysed, baseline_and_current, django_capture_on_commit
from tests.v5 import mock_service, obs, out, real_client_with, run_with

pytestmark = pytest.mark.django_db
CRASH = "application_errors.app_crash"


# ------------------------------------------------------------------ R1 full identity in evaluation
def _two_identities(monkeypatch):
    old = identity.current_config("openai", "gpt-4o-mini")
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-review-alternate")
    new = identity.current_config("openai", "gpt-4o-mini")
    monkeypatch.undo()
    m = factories.message(text="The app crashes.")
    base = dict(message=m, provider="openai", model_name="gpt-4o-mini", prompt_version="extract-v5", is_mock=False,
                source="llm", status="succeeded")
    MessageAnalysis.objects.create(**base, extraction_config=old, is_current=False, message_type="question")
    MessageAnalysis.objects.create(**base, extraction_config=new, is_current=True, message_type="complaint")
    return m, old, new


def test_review_evaluation_refuses_ambiguous_full_configuration(monkeypatch):
    m, old, new = _two_identities(monkeypatch)
    cfg = EvalConfig("openai", "gpt-4o-mini", "extract-v5")
    with pytest.raises(ValueError, match="(?i)config|ambig|identity"):
        evaluation.select_predictions(cfg, [m.source_message_id])
    with pytest.raises(ValueError, match="(?i)ambig"):
        evaluation.evaluate([GoldItem(m.source_message_id, "complaint", set())], cfg, target_ids=[m.source_message_id])
    gold = [GoldItem(m.source_message_id, "complaint", set())]
    for cfg_row, recall in ((old, 0.0), (new, 1.0)):  # each identity is scored from its OWN prediction
        r = evaluation.evaluate(gold, EvalConfig("openai", "gpt-4o-mini", "extract-v5", cfg_row.config_hash),
                                target_ids=[m.source_message_id])
        assert r["complaint_detection"]["recall"] == recall
        assert r["configuration"]["extraction_config_hash"] == cfg_row.config_hash
        assert r["predictions"]["provenance"][0]["extraction_config_hash"] == cfg_row.config_hash


def test_identity_must_match_the_requested_triple_and_exist(monkeypatch):
    m, old, _ = _two_identities(monkeypatch)
    with pytest.raises(ValueError, match="does not match"):
        evaluation.select_predictions(EvalConfig("openai", "gpt-4o-mini", "extract-v4", old.config_hash),
                                      [m.source_message_id])
    with pytest.raises(ValueError, match="Unknown"):
        evaluation.select_predictions(EvalConfig("openai", "gpt-4o-mini", "extract-v5", "0" * 64),
                                      [m.source_message_id])


def test_legacy_triple_selection_is_unchanged():
    m = factories.analysed_message(factories.batch(), END, (CHARGE,))
    r = evaluation.evaluate([GoldItem(m.source_message_id, "complaint", {CHARGE})], EvalConfig("test", "t", "v"),
                            target_ids=[m.source_message_id])
    assert r["configuration"]["identity_selection"] == "legacy (no identity)" and r["counts"]["usable"] == 1


def test_evaluate_command_takes_an_explicit_identity(tiny_cohort, tmp_path, monkeypatch):
    old = identity.current_config("openai", "gpt-4o-mini")
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-review-alternate")
    new = identity.current_config("openai", "gpt-4o-mini")
    monkeypatch.undo()
    for i, m in enumerate(tiny_cohort):
        for cfg_row, mtype in ((old, "question"), (new, "complaint")):
            MessageAnalysis.objects.create(message=m, provider="openai", model_name="gpt-4o-mini",
                                           prompt_version="extract-v5", extraction_config=cfg_row, is_mock=False,
                                           source="llm", status="succeeded", message_type=mtype)
    args = ["evaluate_ai", "--provider", "openai", "--model", "gpt-4o-mini", "--prompt-version", "extract-v5",
            "--custom-cohort", "--out", str(tmp_path / "r.json"), "--errors", str(tmp_path / "e.csv")]
    monkeypatch.setattr("feedback.services.split_guard.current_prompts", lambda: {"p": "clean prompt"})
    with pytest.raises(CommandError, match="Ambiguous"):
        call_command(*args)
    call_command(*args, "--extraction-config", new.config_hash)
    r = json.loads((tmp_path / "r.json").read_text())
    assert r["configuration"]["extraction_config_hash"] == new.config_hash and r["counts"]["usable"] == 3


# ------------------------------------------------------------------ R2 alert dependencies cover the baselines
def _alert_with_changed_baselines():
    cfg = identity.current_config("openai", "gpt-4o-mini")
    b = baseline_and_current(cfg, [(12, {"keys": (CHARGE,)})])
    svc = TrendServiceV2(cfg)
    result = svc.detect(END)
    alert = next(x for x in result.created if x.issue.key == CHARGE)
    assert alert.rule == "surge" and float(alert.baseline_mean) == 2
    assert alert.fingerprint_format == ALERT_FINGERPRINT_FORMAT
    for w in range(3):
        for i in range(10):
            analysed(b, END - WEEK * (4 - w) + timedelta(minutes=i), cfg, keys=(CHARGE,))
    ev = next(x for x in svc.evaluate(END).evaluations if x.issue.key == CHARGE)
    assert ev.baseline_counts == [12, 12, 12] and ev.current == 12 and ev.rule is None
    return svc, result, alert


def test_review_baseline_only_change_invalidates_old_alert(manager):
    _, result, alert = _alert_with_changed_baselines()
    action = ActionItem.objects.create(issue=alert.issue, alert=alert, title="t", description="d", origin="manual",
                                       created_by=manager)
    trends.refresh_alert_staleness()
    result.run.refresh_from_db()
    alert.refresh_from_db()
    assert alert.is_stale and result.run.is_stale and "baseline" in alert.stale_reason
    assert float(alert.baseline_mean) == 2 and alert.actions.get() == action  # snapshot values and action kept


def test_review_redetect_does_not_reuse_alert_with_changed_baselines():
    svc, _, alert = _alert_with_changed_baselines()
    again = svc.detect(END)
    alert.refresh_from_db()
    assert alert.is_stale and alert in again.staled and not again.created and not again.existing
    assert "no longer fires" in alert.stale_reason


def test_newly_insufficient_data_does_not_leave_the_old_alert_trusted():
    cfg = identity.current_config("openai", "gpt-4o-mini")
    baseline_and_current(cfg, [(12, {"keys": (CHARGE,)})])
    svc = TrendServiceV2(cfg)
    alert = svc.detect(END).created[0]
    victim = MessageAnalysis.objects.filter(message__created_at__lt=END - WEEK * 3,
                                            message_type="question").first()  # a baseline-window question root
    MessageAnalysis.objects.filter(pk=victim.pk).update(status="failed")  # baseline denominator drops to 99
    res = svc.detect(END)
    alert.refresh_from_db()
    assert not res.sufficient_data and alert in res.staled and "sufficient eligible data" in alert.stale_reason


def test_older_fingerprint_format_is_not_trusted():
    cfg = identity.current_config("openai", "gpt-4o-mini")
    baseline_and_current(cfg, [(12, {"keys": (CHARGE,)})])
    alert = TrendServiceV2(cfg).detect(END).created[0]
    IssueAlert.objects.filter(pk=alert.pk).update(fingerprint_format="")  # an alert of the first trend-v2 format
    trends.refresh_alert_staleness()
    alert.refresh_from_db()
    assert alert.is_stale and "format superseded" in alert.stale_reason and alert.current_count == 12


# ------------------------------------------------------------------ R3 bucket correction reconciles membership
def test_review_changed_bucket_ends_incompatible_old_membership(manager):
    text = "The app crashes. I was charged twice."
    _, a = run_with(out([obs(CRASH, "The app crashes")]), text)
    o = a.observations.get()
    g = clusters.create_cluster(manager, issue=o.issue, title="Crash at launch", from_observation=o, accept=True)
    o = acceptance.decide(o, manager, "accepted", "Correct this observation to the independently stated billing "
                                                  "issue.", issue_key=CHARGE, evidence="charged twice")
    rows = {r["cluster"].pk: r for r in clusters.cluster_rows()}
    assert rows[g.pk]["counted_roots"] == 0
    assert not ClusterMembership.objects.filter(observation=o, cluster=g, is_active=True).exists()
    ended = ClusterMembership.objects.get(observation=o, cluster=g)
    assert "billing_subscription.unexpected_charge" in ended.end_reason and ended.ended_by == manager
    ev = ClusterEvent.objects.filter(cluster=g, action="remove_member").latest("id")
    assert (ev.details["before_bucket"], ev.details["after_bucket"]) == (CRASH, CHARGE)
    assert o in list(clusters.discovery_queue())  # discoverable again for reassignment
    assert o.decisions.latest("id").after["ended_memberships"] == [ended.pk]


def test_bucket_correction_keeps_other_observations_memberships(manager):
    text = "The app crashes on launch. The app crashes when my car connects. I was charged twice."
    _, a = run_with(out([obs(CRASH, "The app crashes on launch", desc="Crash on launch."),
                         obs(CRASH, "The app crashes when my car connects", desc="Crash on car connection.")]), text)
    o1, o2 = a.observations.order_by("index")
    g = clusters.create_cluster(manager, issue=o1.issue, title="Crashes", from_observation=o1, accept=True)
    clusters.assign(g, manager, observation=o2)
    acceptance.decide(o1, manager, "accepted", "really billing", issue_key=CHARGE, evidence="charged twice")
    assert ClusterMembership.objects.filter(observation=o2, cluster=g, is_active=True).exists()
    assert next(r for r in clusters.cluster_rows() if r["cluster"].pk == g.pk)["counted_roots"] == 1


def test_counting_ignores_a_member_whose_effective_bucket_differs(manager):
    _, a = run_with(out([obs(CRASH, "The app crashes")]), "The app crashes. I was charged twice.")
    o = a.observations.get()
    g = clusters.create_cluster(manager, issue=o.issue, title="Crash", from_observation=o, accept=True)
    from feedback.models import ExtractionObservation
    # simulate an inconsistent row written outside the services: the effective bucket is no longer the cluster's
    ExtractionObservation.objects.filter(pk=o.pk).update(
        issue=factories.get_or_create_issue("billing_subscription", "unexpected_charge"))
    assert next(r for r in clusters.cluster_rows() if r["cluster"].pk == g.pk)["counted_roots"] == 0  # defensive


# ------------------------------------------------------------------ R4 corrected invalid observations are groupable
def test_review_corrected_invalid_observation_can_be_grouped(manager):
    _, a = run_with(out([obs("invented.invalid", "The app crashes")]), "The app crashes when I start playback.")
    o = a.observations.get()
    assert o.mapping == "invalid_output" and o.decision == "pending"
    o = acceptance.decide(o, manager, "accepted", "Correct the invalid model key using the actual report.",
                          issue_key=CRASH, evidence="The app crashes")
    g = clusters.create_cluster(manager, issue=o.issue, title="Crash at playback start", accept=True)
    clusters.assign(g, manager, observation=o)
    assert g.memberships.filter(is_active=True, observation=o).exists()
    assert o.mapping == "invalid_output" and o.decisions.get().after["original_mapping"] == "invalid_output"


@pytest.mark.parametrize("mapping,key", [("invalid_output", "invented.invalid"),
                                         ("insufficient_context", "other_unclear.other")])
def test_unreviewed_invalid_or_context_observation_stays_ungroupable(manager, mapping, key):
    kw = {"mapping": "insufficient_context"} if mapping == "insufficient_context" else {}
    _, a = run_with(out([obs(key, "same problem again", **kw)]), "same problem again")
    o = a.observations.get()
    g = clusters.create_cluster(manager, issue=factories.get_or_create_issue("other_unclear", "other"), title="x")
    with pytest.raises(ActionError, match="unreviewed"):
        clusters.assign(g, manager, observation=o)


# ------------------------------------------------------------------ R5 identity covers request parameters
def test_review_configuration_includes_sampling_and_output_limits(settings):
    before = identity.config_hash(identity.definition("openai", "gpt-4o-mini"))
    settings.LLM = {**settings.LLM, "TEMPERATURE": 0.7, "MAX_OUTPUT_TOKENS": 512}
    assert identity.config_hash(identity.definition("openai", "gpt-4o-mini")) != before


@pytest.mark.parametrize("change", [{"TEMPERATURE": 0.7}, {"MAX_OUTPUT_TOKENS": 512}, {"TEMPERATURE": None}])
def test_each_request_setting_changes_the_identity_on_its_own(settings, change):
    base = identity.config_hash(identity.definition("openai", "gpt-4o-mini"))
    settings.LLM = {**settings.LLM, **change}
    assert identity.config_hash(identity.definition("openai", "gpt-4o-mini")) != base
    assert identity.definition("openai", "gpt-4o-mini")["format"] == "extraction-identity-v2"


def test_identity_comes_from_the_client_that_sends_the_request(settings, manager):
    """A custom client with other parameters never runs under the settings-derived identity."""
    client, calls = real_client_with(settings, out([]))
    m = factories.message(text="when is the new album out?")
    job = jobs.create_job(user=manager, selection="message_ids", message_ids=[m.pk], max_messages=1, client=client)
    assert job.extraction_config.config_hash == identity.config_hash(identity.definition("openai", "gpt-4o-mini"))
    jobs.authorize(job, manager)
    other = LLMClient(fake_openai_provider(lambda r: None, max_output_tokens=512), guard=client.guard)
    assert identity.config_for_client(other).config_hash != job.extraction_config.config_hash
    done = jobs.run_job(job.pk, client=other)
    assert done.status == "stopped" and "configuration changed" in done.stop_reason and calls == []
    assert not LLMRequestLog.objects.exists() and AnalysisJob.objects.get(pk=job.pk).processed == 0


def test_provider_without_reported_parameters_gets_an_explicit_marker():
    class Bare:  # a provider object that does not report its request parameters
        name, model, is_mock = "openai", "gpt-4o-mini", False
    request = identity.client_request(Bare())
    assert request == {"parameters": identity.UNREPORTED}
    defn = identity.definition("openai", "gpt-4o-mini", request)
    assert identity.config_hash(defn) != identity.config_hash(identity.definition("openai", "gpt-4o-mini"))
    assert "sk-" not in json.dumps(defn)


# ------------------------------------------------------------------ R6 independent same-bucket observations survive
TWO_CRASHES = "The app crashes when I share a playlist. Separately the app crashes when my car connects."


def test_review_independent_same_bucket_problems_survive_as_observations():
    r = extraction.validate_v5(out([
        obs(CRASH, "The app crashes when I share a playlist", desc="Crash during playlist sharing."),
        obs(CRASH, "the app crashes when my car connects", desc="Crash on car connection."),
    ]), TWO_CRASHES)
    assert [o.decision for o in r.observations] == ["accepted", "accepted"]


def test_same_bucket_observations_join_different_groups_and_count_once_per_bucket(manager, analyst):
    _, a = run_with(out([obs(CRASH, "The app crashes when I share a playlist", desc="Crash during sharing."),
                         obs(CRASH, "the app crashes when my car connects", desc="Crash on car connection.")]),
                    TWO_CRASHES)
    o1, o2 = a.observations.order_by("index")
    assert a.status == "succeeded" and o1.mention_id == o2.mention_id
    assert IssueMention.objects.filter(issue__key=CRASH, is_active=True).count() == 1  # root once per bucket
    g1 = clusters.create_cluster(manager, issue=o1.issue, title="Sharing crash", from_observation=o1, accept=True)
    g2 = clusters.create_cluster(manager, issue=o2.issue, title="Car crash", from_observation=o2, accept=True)
    rows = {r["cluster"].pk: r for r in clusters.cluster_rows()}
    assert rows[g1.pk]["counted_roots"] == rows[g2.pk]["counted_roots"] == 1
    acceptance.decide(o1, analyst, "rejected", "not a crash")  # the other signal survives
    rows = {r["cluster"].pk: r for r in clusters.cluster_rows()}
    assert (rows[g1.pk]["counted_roots"], rows[g2.pk]["counted_roots"]) == (0, 1)
    assert IssueMention.objects.get(issue__key=CRASH).is_active
    acceptance.decide(o2, analyst, "accepted", "billing after all", issue_key=CHARGE,
                      evidence="the app crashes when my car connects")
    assert not IssueMention.objects.filter(issue__key=CRASH, is_active=True).exists()  # no supporter left


def test_supersession_deactivates_the_shared_mention_once():
    m, a = run_with(out([obs(CRASH, "The app crashes when I share a playlist", desc="Sharing."),
                         obs(CRASH, "the app crashes when my car connects", desc="Car.")]), TWO_CRASHES)
    mock_service(out([obs(CRASH, "the app crashes when my car connects")]), model="mock-v2").run(
        limit=1, message_ids=[m.pk])
    assert IssueMention.objects.filter(message=m, is_active=True).count() == 1
    assert IssueMention.objects.get(message=m, is_active=True).analysis.is_current


def test_real_duplicates_are_still_suppressed():
    r = extraction.validate_v5(out([obs(CRASH, "The app crashes when I share a playlist"),
                                    obs(CRASH, "app crashes when I share", desc="other words")]), TWO_CRASHES)
    assert [o.decision for o in r.observations] == ["accepted", "rejected"]  # overlapping evidence
    r = extraction.validate_v5(out([obs(CRASH, "The app crashes when I share a playlist", desc="Same."),
                                    obs(CRASH, "the app crashes when my car connects", desc="Same.")]), TWO_CRASHES)
    assert r.observations[1].reasons == ["duplicate_observation"]  # identical description


# ------------------------------------------------------------------ R7 evidence must have been transmitted
def test_review_evidence_cannot_come_from_unsent_truncated_tail():
    text = "a" * 1000 + " I was charged twice."
    prepared, truncated = extraction.build_user_prompt_v5(text, 1000)
    assert truncated and "charged twice" not in prepared
    r = extraction.validate_v5(out([obs(CHARGE, "charged twice")]), text, truncated=True)
    assert r.observations[0].decision != "accepted"
    body, _ = extraction.prepared_body(text, 1000)
    r = extraction.validate_v5(out([obs(CHARGE, "charged twice")]), text, truncated=True, transmitted_text=body)
    assert r.observations[0].reasons == ["evidence_not_in_transmitted_text"]


def test_visible_prefix_evidence_is_accepted_and_the_tail_is_not_counted(settings):
    settings.LLM = {**settings.LLM, "MAX_INPUT_CHARS": 60}
    text = "I was charged twice for premium this month, please help. " + "x" * 50 + " The app crashes daily."
    m, a = run_with(out([obs(CHARGE, "charged twice"), obs(CRASH, "The app crashes daily")]), text)
    decided = {o.proposed_key: (o.decision, o.reasons) for o in a.observations.all()}
    assert decided[CHARGE] == ("accepted", [])
    assert decided[CRASH] == ("pending", ["evidence_not_in_transmitted_text"])
    assert set(IssueMention.objects.filter(message=m, is_active=True).values_list("issue__key", flat=True)) == {CHARGE}


def test_outbound_redaction_does_not_break_visible_evidence():
    text = "Mail me at jane.doe@example.com: I was charged twice https://t.co/abc123 again"
    m, a = run_with(out([obs(CHARGE, "I was charged twice")]), text)
    assert a.observations.get().decision == "accepted"


def test_reviewer_may_accept_tail_evidence_with_human_provenance(settings, analyst):
    settings.LLM = {**settings.LLM, "MAX_INPUT_CHARS": 30}
    text = "Something is wrong with it. " + "y" * 40 + " I was charged twice."
    m, a = run_with(out([obs(CHARGE, "charged twice")]), text)
    o = a.observations.get()
    assert o.decision == "pending"
    acceptance.decide(o, analyst, "accepted", "read the full stored message")
    o.refresh_from_db()
    assert o.decision_source == "human" and o.auto_decision == "pending"


def test_pipeline_records_no_transmitted_text(settings):
    m, a = run_with(out([obs(CHARGE, "charged twice")]), "I was charged twice")
    # the transmitted body lives only in memory during validation; nothing new is persisted for it
    assert "transmitted" not in json.dumps(a.input_context) and "transmitted" not in json.dumps(a.extraction_audit)
