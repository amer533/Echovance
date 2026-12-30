"""trend-v2 (offline, invented data): one eligible population for numerator and denominator, configuration and
cohort isolation, coverage, the unchanged thresholds and minimum-data guard, staleness and revisions.

Fixtures persist analyses exactly like the pipeline (validate_v5 + acceptance.persist_observations) without a
provider call, so 100+ roots per window stay fast. The thresholds are the production ones (settings.TREND_RULES);
nothing is lowered to produce an alert. Simulated counts say nothing about real model accuracy.
"""
from datetime import datetime, timedelta, timezone

import pytest

from feedback.ai import extraction, identity
from feedback.models import (ActionItem, CustomerMessage, ExtractionConfig, IssueAlert, IssueMention, MessageAnalysis,
                             TrendDetectionRun)
from feedback.services import acceptance, clusters, trends
from feedback.services.grouping import get_or_create_issue
from feedback.services.trends_v2 import COVERAGE_DEFINITIONS, Cohort, CohortError, TrendServiceV2, Window
from tests import factories
from tests.v5 import obs, out

pytestmark = pytest.mark.django_db
END = datetime(2017, 11, 1, tzinfo=timezone.utc)
WEEK = timedelta(days=7)
CHARGE = "billing_subscription.unexpected_charge"
CRASH = "application_errors.app_crash"
EVIDENCE = {CHARGE: "charged twice", CRASH: "the app crashes", "application_errors.other": "a weird glitch"}
TEXT = "charged twice, the app crashes and a weird glitch; also a question"


@pytest.fixture
def config():
    return identity.current_config("openai", "gpt-4o-mini")  # synthetic data; no request is made


def analysed(b, created, cfg, keys=(), gaps=(), mtype=None, failed=False):
    """One root with a CURRENT policy-tracked analysis of `cfg`: `keys` accepted, `gaps` pending (taxonomy gap)."""
    m = factories.message(b, text=TEXT, created=created)
    if failed:
        MessageAnalysis.objects.create(message=m, provider=cfg.provider, model_name=cfg.model_name,
                                       prompt_version=cfg.prompt_version, extraction_config=cfg, is_mock=False,
                                       source="llm", status="failed", error_code="invalid_json")
        CustomerMessage.objects.filter(pk=m.pk).update(analysis_status="failed")
        return m
    observations = [obs(k, EVIDENCE[k]) for k in keys] + [obs(g, EVIDENCE[g], mapping="taxonomy_gap") for g in gaps]
    v = extraction.validate_v5(out(observations, mtype=mtype or ("complaint" if observations else "question")), TEXT)
    a = MessageAnalysis.objects.create(
        message=m, provider=cfg.provider, model_name=cfg.model_name, prompt_version=cfg.prompt_version,
        extraction_config=cfg, is_mock=False, source="llm", status="needs_review" if v.needs_review else "succeeded",
        is_current=True, message_type=v.message_type, is_complaint=v.is_complaint, review_reasons=v.review_reasons,
        validated_output=v.as_dict(), review_state="open" if v.needs_review else "")
    acceptance.persist_observations(a, v)
    CustomerMessage.objects.filter(pk=m.pk).update(analysis_status="needs_review" if v.needs_review else "completed")
    return m


def fill(b, start, cfg, total, plan):
    """`total` roots in [start, start+7d): plan = list of (count, kwargs); the rest are clean questions."""
    slot, i = WEEK / total, 0
    for count, kw in plan:
        for _ in range(count):
            analysed(b, start + slot * i, cfg, **kw)
            i += 1
    while i < total:
        analysed(b, start + slot * i, cfg)
        i += 1


def baseline_and_current(cfg, current_plan, baseline_plan=((2, {"keys": (CHARGE,)}),), totals=(100, 100, 100, 100)):
    b = factories.batch()
    for w in range(3):
        fill(b, END - WEEK * (4 - w), cfg, totals[w], baseline_plan)
    fill(b, END - WEEK, cfg, totals[3], current_plan)
    return b


# ------------------------------------------------------------------ one population for numerator and denominator
def test_partially_accepted_roots_are_counted_inside_the_denominator(config):
    baseline_and_current(config, [(12, {"keys": (CHARGE,), "gaps": ("application_errors.other",)})])
    svc = TrendServiceV2(config)
    cur = Window(END - WEEK, END)
    eligible = set(svc.eligible_roots(cur).values_list("pk", flat=True))
    counted = set(svc.mentions(cur).filter(issue__key=CHARGE).values_list("message_id", flat=True))
    assert len(counted) == 12 and counted <= eligible and len(eligible) == 100
    res = svc.evaluate(END)
    ev = next(e for e in res.evaluations if e.issue.key == CHARGE)
    assert (ev.current, ev.baseline_counts, ev.rule) == (12, [2, 2, 2], "surge")  # unchanged thresholds
    assert res.coverage[-1]["pending_observations"] == 12 and res.coverage[-1]["unresolved"] == 0


def test_unresolved_and_failed_roots_are_not_confirmed_non_complaints(config):
    b = baseline_and_current(config, [(5, {"keys": (CHARGE,)})])
    for i in range(7):  # needs review with nothing accepted: not eligible, shown as unresolved
        analysed(b, END - WEEK + timedelta(hours=i), config, gaps=("application_errors.other",))
    for i in range(3):
        analysed(b, END - WEEK + timedelta(hours=10 + i), config, failed=True)
    cov = TrendServiceV2(config).coverage(Window(END - WEEK, END))
    assert (cov["received"], cov["usable"], cov["eligible"], cov["unresolved"], cov["failed"]) == (110, 107, 100, 7, 3)
    assert cov["attempted"] == 110 and cov["not_attempted"] == 0 and set(COVERAGE_DEFINITIONS) >= {"eligible"}


def test_minimum_data_guard_is_unchanged_and_counts_eligible_roots(config, settings):
    assert settings.TREND_RULES["MIN_WINDOW_ANALYZED_MESSAGES"] == 100
    b = factories.batch()
    for w in range(3):
        fill(b, END - WEEK * (4 - w), config, 100, [])
    fill(b, END - WEEK, config, 95, [(10, {"keys": (CHARGE,)})])
    for i in range(10):  # 105 received, but only 95 eligible: still insufficient
        analysed(b, END - WEEK + timedelta(minutes=i), config, gaps=("application_errors.other",))
    res = TrendServiceV2(config).detect(END)
    assert not res.sufficient_data and "eligible" in res.insufficient_reason and not res.created
    assert res.run.coverage[-1]["eligible"] == 95 and res.run.coverage[-1]["received"] == 105


# ------------------------------------------------------------------ configuration and cohort isolation
def test_other_configuration_and_legacy_analyses_are_excluded(config, monkeypatch):
    b = baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-5-other")
    other = identity.current_config("openai", "gpt-4o-mini")
    monkeypatch.undo()
    assert other.pk != config.pk
    for i in range(30):
        analysed(b, END - WEEK + timedelta(minutes=i), other, keys=(CHARGE,))
        factories.analysed_message(b, END - WEEK + timedelta(minutes=i), (CHARGE,))  # legacy (no identity)
    svc = TrendServiceV2(config)
    res = svc.evaluate(END)
    assert next(e for e in res.evaluations if e.issue.key == CHARGE).current == 12
    assert res.coverage[-1]["other_configuration"] == 60 and res.coverage[-1]["eligible"] == 100
    cov_other = TrendServiceV2(other).coverage(Window(END - WEEK, END))
    assert cov_other["eligible"] == 30 and cov_other["other_configuration"] == 130  # each run sees only its own


def test_cohort_restricts_the_population_and_refuses_split_ids(config, settings, tmp_path):
    b = baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    current_ids = list(CustomerMessage.objects.filter(created_at__gte=END - WEEK).values_list("source_message_id",
                                                                                            flat=True))
    settings.EVALUATION = {"SPLITS_DIR": str(tmp_path / "splits")}
    factories.write_split(tmp_path / "splits", "dev_examples.csv", [current_ids[0]])
    factories.write_split(tmp_path / "splits", "eval_sample.csv", [current_ids[1]])
    with pytest.raises(CohortError, match="development or held-out"):
        Cohort.from_ids("t", current_ids)
    cohort = Cohort.from_ids("t", current_ids[2:52])
    cov = TrendServiceV2(config, cohort).coverage(Window(END - WEEK, END))
    assert cov["received"] == 50 and cohort.key.startswith("temporal:t:")
    assert TrendServiceV2(config, cohort).detect(END).run.cohort_definition["count"] == 50


def test_alerts_of_different_configurations_do_not_collide(config, monkeypatch):
    baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    first = TrendServiceV2(config).detect(END)
    assert [a.issue.key for a in first.created] == [CHARGE]
    a = first.created[0]
    assert (a.rule_version, a.extraction_config, a.cohort_key, a.detection_run) == ("trend-v2", config, "all",
                                                                                   first.run)
    again = TrendServiceV2(config).detect(END)
    assert again.created == [] and again.existing == [a]  # idempotent per configuration/cohort/window


# ------------------------------------------------------------------ explanation, emerging, pending visibility
def test_emerging_explanation_and_pending_disclosure(config):
    baseline_and_current(config, [(6, {"keys": (CRASH,)}), (4, {"gaps": ("application_errors.other",),
                                                                 "keys": (CHARGE,)})], baseline_plan=())
    res = TrendServiceV2(config).detect(END)
    crash = next(a for a in res.created if a.issue.key == CRASH)
    assert crash.rule == "emerging" and "ZERO accepted baseline mentions" in crash.explanation
    assert "do not establish a cause" in crash.explanation and config.short_hash in crash.explanation
    other = next(e for e in res.evaluations if e.issue.key == CHARGE)
    assert other.rule is None  # 4 < 6: below the unchanged emerging threshold


# ------------------------------------------------------------------ review / grouping changes invalidate snapshots
def test_review_decision_marks_run_and_alert_stale_and_redetection_creates_revision(config, analyst, manager):
    baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    res = TrendServiceV2(config).detect(END)
    alert = res.created[0]
    action = ActionItem.objects.create(issue=alert.issue, alert=alert, title="t", description="d", origin="manual",
                                       created_by=manager)
    o = IssueMention.objects.filter(issue=alert.issue, message_created_at__gte=END - WEEK).first().observations.first()
    with django_capture_on_commit():
        acceptance.decide(o, analyst, "rejected", "not a duplicate charge")
    alert.refresh_from_db()
    run = TrendDetectionRun.objects.get(pk=res.run.pk)
    assert alert.is_stale and run.is_stale and alert.actions.get() == action  # action history kept
    again = TrendServiceV2(config).detect(END)
    new = again.created[0]
    alert.refresh_from_db()
    assert new.revision == 2 and new.current_count == 11 and alert.superseded_by == new


def test_grouping_change_marks_only_the_run_stale(config, manager):
    baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    res = TrendServiceV2(config).detect(END)
    o = IssueMention.objects.filter(issue__key=CHARGE).first().observations.first()
    with django_capture_on_commit():
        clusters.create_cluster(manager, issue=get_or_create_issue("billing_subscription", "unexpected_charge"),
                                title="Duplicate charge after renewal", from_observation=o)
    assert TrendDetectionRun.objects.get(pk=res.run.pk).is_stale
    assert "grouping" in TrendDetectionRun.objects.get(pk=res.run.pk).stale_reason
    assert not IssueAlert.objects.get(pk=res.created[0].pk).is_stale  # issue counts did not change


def test_legacy_trend_v1_is_unchanged_and_not_touched_by_v2(config, settings):
    b = factories.batch()
    for w in range(3):
        factories.fill_window(b, END - WEEK * (4 - w), 7, 100, {CHARGE: 2})
    factories.fill_window(b, END - WEEK, 7, 100, {CHARGE: 12})
    legacy = trends.TrendService().detect(END)
    assert [a.rule_version for a in legacy.created] == ["trend-v1"] and legacy.created[0].extraction_config is None
    # v2 for the new configuration sees none of these legacy analyses
    res = TrendServiceV2(config).detect(END)
    assert not res.sufficient_data and res.run.coverage[-1]["other_configuration"] == 100
    assert trends.refresh_alert_staleness() == 0 and not IssueAlert.objects.filter(is_stale=True).exists()


def test_trend_v1_never_counts_a_root_outside_its_own_denominator(config):
    """trend-v1's denominator is succeeded analyses only; a partially accepted extract-v5 root (needs_review with
    an accepted observation) is therefore outside its numerator too. trend-v2 counts that root in both."""
    b = factories.batch()
    m = analysed(b, END - WEEK + timedelta(hours=1), config, keys=(CHARGE,), gaps=("application_errors.other",))
    assert IssueMention.objects.filter(message=m, is_active=True).exists()
    v1 = trends.TrendService()
    cur = Window(END - WEEK, END)
    assert v1.volume(cur) == 0 and v1.issue_counts(cur) == {}
    v2 = TrendServiceV2(config)
    assert v2.coverage(cur)["eligible"] == 1 and sum(v2.issue_counts(cur).values()) == 1


# ------------------------------------------------------------------ API and pages
def test_detect_api_requires_configuration_and_permission(api, viewer, analyst, config):
    baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    api.force_authenticate(viewer)
    assert api.post("/api/trend-runs/detect/", {"extraction_config": config.config_hash},
                    format="json").status_code == 403
    api.force_authenticate(analyst)
    assert api.post("/api/trend-runs/detect/", {}, format="json").status_code == 400
    assert api.post("/api/trend-runs/detect/", {"extraction_config": config.config_hash, "cohort": "../etc"},
                    format="json").status_code == 400
    r = api.post("/api/trend-runs/detect/", {"extraction_config": config.config_hash},
                 format="json")
    body = r.json()
    assert r.status_code == 201 and body["rule_version"] == "trend-v2" and body["extraction_config_hash"] == \
        config.config_hash
    assert body["coverage"][-1]["eligible"] == 100 and "eligible" in body["coverage_definitions"]
    assert len(body["alerts_created"]) == 1
    api.force_authenticate(viewer)
    assert api.get(f"/api/trend-runs/{body['id']}/").status_code == 200


def test_trend_run_page_shows_coverage_and_definitions(client, analyst, config):
    baseline_and_current(config, [(12, {"keys": (CHARGE,)})])
    run = TrendServiceV2(config).detect(END).run
    client.force_login(analyst)
    html = client.get(f"/trends/runs/{run.pk}/").content.decode()
    assert "Eligible (denominator)" in html and config.config_hash in html and "grouping revision" in html
    assert client.get("/trends/runs/").status_code == 200


class django_capture_on_commit:
    """Run transaction.on_commit callbacks inside the test transaction (staleness refresh is scheduled on commit)."""

    def __enter__(self):
        from django.db import connection
        self.conn = connection
        self.start = len(connection.run_on_commit)
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            callbacks = self.conn.run_on_commit[self.start:]
            del self.conn.run_on_commit[self.start:]
            for _, fn, _ in callbacks:
                fn()
        return False
