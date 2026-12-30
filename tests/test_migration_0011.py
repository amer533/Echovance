"""Migrations 0011 and 0012 are additive and keep legacy rows and their meaning (disposable test database only).

The database is rolled back to 0010, legacy rows are written with the historical models, then 0011 is applied:
legacy analyses keep extraction_config NULL (never given an invented identity), their original uniqueness still
holds, trend-v1 alerts keep their constraints, and nothing is backfilled.
"""
from datetime import datetime, timezone

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)
BEFORE = [("feedback", "0010_extraction_audit")]
AFTER = [("feedback", "0011_observations_identity_clusters_trend_runs")]
LATEST = [("feedback", "0013_observation_accepted_evidence")]  # leave the disposable database fully migrated
T = datetime(2017, 10, 10, tzinfo=timezone.utc)


def _migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_0011_is_additive_and_legacy_rows_keep_their_meaning():
    old = _migrate(BEFORE)
    Batch, Msg = old.get_model("feedback", "ImportBatch"), old.get_model("feedback", "CustomerMessage")
    Analysis, Issue = old.get_model("feedback", "MessageAnalysis"), old.get_model("feedback", "Issue")
    Mention, Alert = old.get_model("feedback", "IssueMention"), old.get_model("feedback", "IssueAlert")
    b = Batch.objects.create(source="command", original_filename="legacy.csv", file_sha256="0" * 64,
                             file_size_bytes=1, brand_account="SpotifyCares", status="completed")
    m = Msg.objects.create(source_message_id=987654321, import_batch=b, author_role="customer", author_hash="h",
                           brand_account="SpotifyCares", created_at=T, text="charged twice", is_thread_root=True,
                           analysis_status="needs_review")
    a = Analysis.objects.create(message=m, provider="openai", model_name="gpt-4o-mini", prompt_version="extract-v4",
                                is_mock=False, source="llm", status="needs_review", is_current=True,
                                message_type="complaint", is_complaint=True, review_reasons=["aspect_0_x"],
                                extraction_audit={"validator_version": "validator-3"})
    issue = Issue.objects.create(key="billing_subscription.unexpected_charge", category="billing_subscription",
                                 subtype="unexpected_charge", title="t")
    Mention.objects.create(issue=issue, analysis=a, message=m, message_created_at=T, sentiment="negative",
                           summary="s", evidence_text="charged twice", evidence_start=0, evidence_end=13)
    Alert.objects.create(issue=issue, rule="surge", rule_version="trend-v1", window_start=T,
                         window_end=datetime(2017, 10, 17, tzinfo=timezone.utc), baseline_start=T, baseline_end=T,
                         current_count=1, baseline_total=0, baseline_mean=0, current_share=0.1, baseline_share=0,
                         current_window_volume=10, thresholds={}, explanation="legacy")

    _migrate(AFTER)
    _migrate(LATEST)  # 0012: shared observation->mention FK, alert fingerprint format (default ''); 0013: R8 fields
    from feedback.models import ExtractionObservation, IssueAlert, MessageAnalysis, ProblemCluster
    a2 = MessageAnalysis.objects.get(pk=a.pk)
    assert (a2.status, a2.prompt_version, a2.review_reasons, a2.extraction_audit) == (
        "needs_review", "extract-v4", ["aspect_0_x"], {"validator_version": "validator-3"})
    assert a2.extraction_config_id is None and a2.review_state == "" and a2.provider_model_id == ""
    assert not a2.is_policy_tracked and not ExtractionObservation.objects.exists()  # nothing backfilled
    assert not ProblemCluster.objects.exists()
    alert = IssueAlert.objects.get()
    assert (alert.rule_version, alert.extraction_config_id, alert.cohort_key, alert.detection_run_id,
            alert.fingerprint_format) == ("trend-v1", None, "", None, "")
    with pytest.raises(IntegrityError), transaction.atomic():  # legacy uniqueness still enforced
        MessageAnalysis.objects.create(message_id=m.pk, provider="openai", model_name="gpt-4o-mini",
                                       prompt_version="extract-v4", is_mock=False, source="llm", status="failed")
    with pytest.raises(IntegrityError), transaction.atomic():  # one fresh trend-v1 alert per window, unchanged
        IssueAlert.objects.create(issue_id=issue.pk, rule="surge", rule_version="trend-v1", window_start=T,
                                  window_end=datetime(2017, 10, 17, tzinfo=timezone.utc), baseline_start=T,
                                  baseline_end=T, current_count=1, baseline_total=0, baseline_mean=0,
                                  current_share=0.1, baseline_share=0, current_window_volume=10, thresholds={},
                                  explanation="duplicate", revision=2)
