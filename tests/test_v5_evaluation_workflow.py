"""extract-v5 evaluation semantics and the complete offline workflow (invented data, simulated extraction).

* Evaluation: for the partial-acceptance policy the AUTOMATICALLY accepted observation keys are scored even when the
  message still needs review; legacy configurations keep "needs_review contributes no keys". Human review decisions
  never change model predictions. These are software checks, not model-quality measurements.
* Workflow: import -> simulated extraction (mock provider, demo scope) -> observation review -> problem grouping ->
  trend-v2 detection with the PRODUCTION thresholds -> alert review -> manager-approved action -> assignment ->
  completion -> observational monitoring. It proves the workflow runs and keeps provenance; it measures nothing about a
  real model, and a later lower count after an action is not causal evidence.
"""
from datetime import datetime, timedelta, timezone

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from feedback.ai import extraction, identity
from feedback.models import (ActionItem, CustomerMessage, ExtractionObservation, IssueAlert, IssueMention,
                             MessageAnalysis, ProblemCluster)
from feedback.services import acceptance, evaluation
from feedback.services.evaluation import EvalConfig, GoldItem
from tests import factories
from tests.factories import csv_bytes, row
from tests.v5 import obs, out

pytestmark = pytest.mark.django_db
CHARGE, CRASH = "billing_subscription.unexpected_charge", "application_errors.app_crash"
TEXT = "charged twice and the app crashes and a weird glitch"
V5 = EvalConfig("openai", "gpt-4o-mini", "extract-v5")


def _v5_prediction(observations, mtype="complaint"):
    cfg = identity.current_config("openai", "gpt-4o-mini")
    m = factories.message(text=TEXT)
    v = extraction.validate_v5(out(observations, mtype=mtype), TEXT)
    a = MessageAnalysis.objects.create(
        message=m, provider="openai", model_name="gpt-4o-mini", prompt_version="extract-v5", extraction_config=cfg,
        is_mock=False, source="llm", status="needs_review" if v.needs_review else "succeeded", is_current=True,
        message_type=v.message_type, is_complaint=v.is_complaint, review_reasons=v.review_reasons,
        validated_output=v.as_dict(), review_state="open" if v.needs_review else "")
    acceptance.persist_observations(a, v)
    return m, a


def test_partially_accepted_keys_are_scored_and_abstentions_counted(analyst):
    m1, a1 = _v5_prediction([obs(CHARGE, "charged twice"), obs("application_errors.other", "a weird glitch",
                                                                   mapping="taxonomy_gap")])
    m2, a2 = _v5_prediction([obs("application_errors.other", "a weird glitch", mapping="taxonomy_gap")])
    m3, a3 = _v5_prediction([obs(CRASH, "the app crashes")])
    gold = [GoldItem(m1.source_message_id, "complaint", {CHARGE, CRASH}), GoldItem(m2.source_message_id, "complaint",
                                                                                     {CRASH}),
            GoldItem(m3.source_message_id, "complaint", {CRASH})]
    ids = [g.tweet_id for g in gold]
    r = evaluation.evaluate(gold, V5, target_ids=ids)
    c = r["counts"]
    assert (c["needs_review"], c["succeeded"], c["policy_tracked_predictions"]) == (2, 1, 3)
    assert (c["messages_partially_accepted"], c["messages_unresolved_without_keys"]) == (1, 1)
    assert (c["observations_auto_accepted"], c["observations_auto_pending"]) == (2, 2)
    micro = r["issue_extraction"]["micro"]
    assert (micro["tp"], micro["fp"], micro["fn"]) == (2, 0, 2)  # CHARGE of m1 scored although m1 needs review
    # a later human acceptance is not model output: predictions are unchanged
    acceptance.decide(a2.observations.get(), analyst, "accepted", "it is a crash", issue_key=CRASH)
    assert evaluation.evaluate(gold, V5, target_ids=ids)["issue_extraction"]["micro"] == micro


def test_legacy_configuration_keeps_the_no_keys_rule_for_needs_review():
    m = factories.analysed_message(factories.batch(), datetime(2017, 10, 10, tzinfo=timezone.utc), (CHARGE,))
    a = m.analyses.get()
    a.status = "needs_review"
    a.save()
    IssueMention.objects.filter(analysis=a).delete()  # legacy needs_review analyses never created mentions
    r = evaluation.evaluate([GoldItem(m.source_message_id, "complaint", {CHARGE})], EvalConfig("test", "t", "v"),
                            target_ids=[m.source_message_id])
    assert r["issue_extraction"]["micro"]["fn"] == 1 and r["counts"]["policy_tracked_predictions"] == 0


# ------------------------------------------------------------------ complete workflow on an isolated fixture
TEXTS = {
    "charge": "@SpotifyCares I was charged twice for premium this month",
    "offline": "@SpotifyCares my offline downloads disappeared again, why?",
    "request": "@SpotifyCares would be great if offline download worked on my watch",  # problem on a request: held
    "question": "@SpotifyCares how do I change my profile picture?",
}


def workflow_csv() -> bytes:
    """4 dated weeks, 110 customer roots each (the production minimum is 100 eligible roots per window) and one
    brand reply per root. Duplicate charges: 2 per baseline week, 14 in the last week (INVENTED)."""
    rows, tid = [], 1
    start = datetime(2017, 10, 4, tzinfo=timezone.utc)
    for week in range(4):
        n_charge = 14 if week == 3 else 2
        plan = ["charge"] * n_charge + ["offline"] * 3 + ["request"] * 2
        plan += ["question"] * (110 - len(plan))
        for i, kind in enumerate(plan):
            created = start + timedelta(days=7 * week, minutes=90 * i)
            rows.append(row(tid, author=str(7000 + tid), created=created, text=TEXTS[kind], response=str(tid + 1)))
            rows.append(row(tid + 1, author="SpotifyCares", inbound="False", created=created + timedelta(minutes=5),
                            text="@x Sorry to hear that, please DM us", in_reply=str(tid)))
            tid += 2
    return csv_bytes(rows)


@pytest.mark.e2e
def test_complete_workflow_with_review_grouping_trend_and_managed_action(api, settings):
    assert settings.TREND_RULES["MIN_WINDOW_ANALYZED_MESSAGES"] == 100  # production thresholds, not lowered
    analyst, manager = factories.user("wa", "Analysts"), factories.user("wm", "Managers")
    owner = factories.user("wo")

    # 1. import
    api.force_authenticate(analyst)
    imp = api.post("/api/imports/", {"file": SimpleUploadedFile("w.csv", workflow_csv()),
                                     "brand_account": "SpotifyCares"}, format="multipart").json()
    assert imp["customer_root_count"] == 440 and imp["agent_count"] == 440

    # 2. simulated extraction (mock provider: demo scope, labelled MOCK) in bounded batches
    while CustomerMessage.objects.filter(analysis_status="pending").exists():
        assert api.post("/api/analyses/run/", {"limit": 25}, format="json").status_code == 201
    cfg = MessageAnalysis.objects.filter(is_current=True).first().extraction_config
    assert cfg.prompt_version == "extract-v5" and not MessageAnalysis.objects.filter(extraction_config=None).exists()
    held = ExtractionObservation.objects.filter(decision="pending")
    assert held.count() == 8  # the 2 requests per week report a download problem: held for review, not counted
    assert all(r == ["held_message_type_contradiction"] for r in held.values_list("reasons", flat=True))

    # 3. review: one held observation accepted with a reason, one rejected; provenance kept
    first, second = held.order_by("id")[:2]
    r = api.post(f"/api/observations/{first.pk}/decide/", {"decision": "accepted", "reason": "a real download "
                                                           "failure on a watch"}, format="json")
    assert r.status_code == 200 and r.json()["decision_source"] == "human" and r.json()["decisions"][0]["reason"]
    assert api.post(f"/api/observations/{second.pk}/decide/", {"decision": "rejected", "reason": "only a wish"},
                    format="json").status_code == 200

    # 4. grouping: a manager turns duplicate-charge observations into an accepted operational problem
    api.force_authenticate(manager)
    charge_obs = list(ExtractionObservation.objects.filter(issue__key=CHARGE, decision="accepted").order_by("id"))
    created = api.post("/api/clusters/", {"issue": charge_obs[0].issue_id, "title": "Duplicate premium charge",
                                          "observation": charge_obs[0].pk, "accept": True}, format="json").json()
    for o in charge_obs[1:5]:
        assert api.post(f"/api/clusters/{created['id']}/assign/", {"observation": o.pk},
                        format="json").status_code == 200
    assert ProblemCluster.objects.get(pk=created["id"]).state == "accepted"

    # 5. trend-v2 detection: explicit configuration, cohort, grouping revision; production thresholds
    run = api.post("/api/trend-runs/detect/", {"extraction_config": cfg.config_hash, "scope": "demo",
                                               "window_end": "2017-11-01"}, format="json").json()
    # 110 roots per week; the 2 held requests are unresolved (not eligible, not non-complaints) except the one
    # accepted on review in week 1. The rejected one keeps an open message-level reason, so it stays unresolved.
    assert run["sufficient_data"] and [c["eligible"] for c in run["coverage"]] == [109, 108, 108, 108]
    assert [c["unresolved"] for c in run["coverage"]] == [1, 2, 2, 2]
    # the five grouped observations are the oldest charges: 2 + 2 + 1 roots in the baselines, none in the current week
    assert run["grouping_revision"] > 0 and run["cluster_counts"][0]["counts_oldest_first"] == [2, 2, 1, 0]
    alert = IssueAlert.objects.get(pk__in=run["alerts_created"], issue__key=CHARGE)
    assert alert.rule == "surge" and alert.current_count == 14 and alert.extraction_config == cfg

    # 6. alert review and a manager-approved, assigned, completed action
    assert api.post(f"/api/alerts/{alert.pk}/review/", {"status": "acknowledged", "note": "real increase"},
                    format="json").status_code == 200
    action = api.post("/api/actions/suggest/", {"issue": alert.issue_id, "alert": alert.pk}, format="json").json()
    assert action["status"] == "proposed" and action["ai_is_mock"] is True
    assert api.patch(f"/api/actions/{action['id']}/", {"status": "approved", "note": "go"},
                     format="json").status_code == 200
    assert api.patch(f"/api/actions/{action['id']}/", {"assignee": owner.pk}, format="json").status_code == 200
    api.force_authenticate(owner)
    assert api.patch(f"/api/actions/{action['id']}/", {"status": "in_progress"}, format="json").status_code == 200
    assert api.patch(f"/api/actions/{action['id']}/", {"status": "completed", "note": "billing fix deployed"},
                     format="json").status_code == 200
    assert ActionItem.objects.get(pk=action["id"]).status == "completed"

    # 7. observational monitoring: the issue is set to monitoring by a manager; completing the action resolves nothing
    api.force_authenticate(manager)
    assert api.patch(f"/api/issues/{alert.issue_id}/", {"status": "monitoring"}, format="json").status_code == 200
    again = api.post("/api/trend-runs/detect/", {"extraction_config": cfg.config_hash, "scope": "demo",
                                                 "window_end": "2017-11-01"}, format="json").json()
    assert again["alerts_existing"] == [alert.pk] and again["alerts_created"] == []  # unchanged inputs: same snapshot
    alert.refresh_from_db()
    assert not alert.is_stale and alert.actions.get().status == "completed"
