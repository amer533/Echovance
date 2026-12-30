"""Migration 0013 (R8) backfills only exactly known evidence (disposable test database only).

The database is rolled back to 0012 and observations are written with the historical models. After 0013, an
observation still accepted by the automatic policy carries the model quote as its accepted evidence (that is what
acceptance stored for it); a human-accepted one stays unknown (its reviewed quote lived only on the shared mention and
is not reconstructed); pending and rejected ones have none. The database is left at the latest migration.
"""
from datetime import datetime, timezone

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)
BEFORE = [("feedback", "0012_review_fixes_shared_mention_alert_fingerprint")]
LATEST = [("feedback", "0013_observation_accepted_evidence")]
T = datetime(2017, 10, 10, tzinfo=timezone.utc)
TEXT = "The app crashes when I share a playlist. Separately the app crashes when my car connects."


def _migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_0013_backfills_only_automatic_accepted_evidence():
    old = _migrate(BEFORE)
    Batch, Msg = old.get_model("feedback", "ImportBatch"), old.get_model("feedback", "CustomerMessage")
    Analysis, Obs = old.get_model("feedback", "MessageAnalysis"), old.get_model("feedback", "ExtractionObservation")
    b = Batch.objects.create(source="command", original_filename="x.csv", file_sha256="1" * 64, file_size_bytes=1,
                             brand_account="SpotifyCares", status="completed")
    m = Msg.objects.create(source_message_id=123456789, import_batch=b, author_role="customer", author_hash="h",
                           brand_account="SpotifyCares", created_at=T, text=TEXT, is_thread_root=True)
    a = Analysis.objects.create(message=m, provider="mock", model_name="m", prompt_version="extract-v5",
                                is_mock=True, source="llm", status="succeeded", is_current=True)
    common = {"analysis": a, "message": m, "description": "d", "mapping": "known_mapping",
              "category": "application_errors", "subtype": "app_crash"}
    auto = Obs.objects.create(index=0, evidence_text=TEXT[:39], evidence_start=0, evidence_end=39,
                              auto_decision="accepted", decision="accepted", **common)
    human = Obs.objects.create(index=1, evidence_text=TEXT[54:], evidence_start=54, evidence_end=len(TEXT),
                               auto_decision="pending", decision="accepted", decision_source="human", **common)
    rejected = Obs.objects.create(index=2, evidence_text="crashes", evidence_start=8, evidence_end=15,
                                  auto_decision="accepted", decision="rejected", decision_source="human", **common)

    _migrate(LATEST)
    from feedback.models import ExtractionObservation
    rows = {o.pk: o for o in ExtractionObservation.objects.all()}
    assert (rows[auto.pk].accepted_evidence_text, rows[auto.pk].accepted_evidence_start,
            rows[auto.pk].accepted_evidence_end) == (TEXT[:39], 0, 39)
    for pk in (human.pk, rejected.pk):  # unknown / none: never invented
        assert (rows[pk].accepted_evidence_text, rows[pk].accepted_evidence_start) == ("", None)
    assert rows[human.pk].evidence_text == TEXT[54:]  # the model proposal is untouched
