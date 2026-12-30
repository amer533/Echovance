"""Draft jobs for exact cohorts: the official held-out split (never shrunk) and saved id manifests."""
import json
from datetime import datetime, timezone

import pytest
from django.core.management import CommandError, call_command

from feedback.models import AnalysisJob, CustomerMessage, LLMRequestLog
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def real_mode(settings):
    settings.ECHOVANCE_AI_MODE = "real"
    settings.LLM = {**settings.LLM, "PROVIDER": "openai", "OPENAI_API_KEY": "sk-test", "OPENAI_MODEL": "gpt-4o-mini"}
    settings.EVALUATION = {"SPLITS_DIR": str(factories.PUBLISHED_SPLITS)}
    return settings


def roots(tweet_ids, b=None):
    b = b or factories.batch()
    for t in tweet_ids:
        CustomerMessage.objects.create(source_message_id=t, import_batch=b, author_role="customer", author_hash="h",
                                       brand_account="SpotifyCares", created_at=datetime(2017, 11, 1, tzinfo=timezone.utc),
                                       text=f"synthetic {t}", is_thread_root=True, analysis_status="pending")


def test_eval_all_requires_every_held_out_message_and_never_shrinks(real_mode, analyst):
    held_out = factories.published_split_ids("eval")
    roots(held_out[:-1])
    with pytest.raises(CommandError, match="1 of 200 cohort message"):
        call_command("create_job", "--user", analyst.username, "--eval-all")
    assert AnalysisJob.objects.count() == 0
    roots(held_out[-1:])
    call_command("create_job", "--user", analyst.username, "--eval-all")
    job = AnalysisJob.objects.get()
    assert job.status == "draft" and job.max_messages == 200 and job.max_requests == 200
    assert sorted(CustomerMessage.objects.filter(pk__in=job.message_ids).values_list("source_message_id", flat=True)) \
        == sorted(held_out)
    assert LLMRequestLog.objects.count() == 0


def test_eval_sample_fails_instead_of_clipping(real_mode, analyst):
    with pytest.raises(CommandError, match="exceeds the 200 held-out ids"):
        call_command("create_job", "--user", analyst.username, "--eval-sample", "201")
    with pytest.raises(CommandError, match="not imported"):
        call_command("create_job", "--user", analyst.username, "--eval-sample", "5")
    assert AnalysisJob.objects.count() == 0


def test_message_ids_file_creates_an_exact_draft(real_mode, analyst, tmp_path):
    msgs = [factories.message(text=f"cohort {i}") for i in range(3)]
    manifest = tmp_path / "w1.json"
    manifest.write_text(json.dumps({"kind": "temporal", "tweet_ids": [m.source_message_id for m in msgs]}))
    call_command("create_job", "--user", analyst.username, "--message-ids-file", str(manifest), "--stop-on-error")
    job = AnalysisJob.objects.get()
    assert job.message_ids == [m.pk for m in msgs] and job.max_messages == 3 and job.stop_on_error
    text = tmp_path / "ids.txt"
    text.write_text(f"# cohort\n{msgs[0].source_message_id}\n\n{msgs[1].source_message_id}  # second\n")
    call_command("create_job", "--user", analyst.username, "--message-ids-file", str(text))
    assert AnalysisJob.objects.order_by("id").last().message_ids == [msgs[0].pk, msgs[1].pk]


@pytest.mark.parametrize("content, error", [
    ("{}", "malformed"), ("[]", "no message ids"), ("[1, 1]", "duplicate"), ("[424242]", "not imported"),
    ("HELD_OUT", "held-out evaluation split"),
])
def test_message_ids_file_rejects_bad_cohorts(real_mode, analyst, tmp_path, content, error):
    p = tmp_path / "c.json"
    p.write_text(content.replace("HELD_OUT", json.dumps([factories.published_split_ids("eval")[0]])))
    with pytest.raises(CommandError, match=error):
        call_command("create_job", "--user", analyst.username, "--message-ids-file", str(p))
    assert AnalysisJob.objects.count() == 0


def test_cohort_selection_is_still_a_draft_needing_a_manager(real_mode, analyst, tmp_path):
    from django.core.exceptions import PermissionDenied

    from feedback.services import jobs
    m = factories.message(text="cohort")
    p = tmp_path / "c.txt"
    p.write_text(str(m.source_message_id))
    call_command("create_job", "--user", analyst.username, "--message-ids-file", str(p))
    with pytest.raises(PermissionDenied):
        jobs.authorize(AnalysisJob.objects.get(), analyst)
