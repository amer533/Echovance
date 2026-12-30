"""Before/after regression demonstrations (offline, invented data, mock provider).

These tests use only interfaces that exist both in the baseline (extract-v4 / validator-3, commit e15a95e + its
uncommitted fixes) and in the extract-v5 candidate, and build the simulated model reply in whichever output shape the
running code asks for. They were run unchanged against an isolated copy of the baseline to show which defects the
baseline has (see CANDIDATE_EXTRACT_V5.md, "Improvement evidence"). The last test is a baseline safeguard that must
pass in both.
"""
import json

import pytest

from feedback.ai import extraction
from feedback.ai.client import LLMClient, MockProvider
from feedback.models import IssueMention, MessageAnalysis
from feedback.services import jobs
from feedback.services.analysis import AnalysisService
from tests import factories

pytestmark = pytest.mark.django_db
TEXT = "I was charged twice this month and my playlists keep vanishing"


def reply(items, mtype="complaint"):
    """(category, subtype, evidence) items in the output shape of the RUNNING prompt version."""
    if extraction.PROMPT_VERSION == "extract-v5":
        return {"message_type": mtype, "overall_sentiment": "negative", "concern": "",
                "observations": [{"description": "The customer reports a problem.", "evidence": ev, "basis": "explicit",
                                  "mapping": "known_mapping", "issue_key": f"{c}.{s}", "sentiment": "negative"}
                                 for c, s, ev in items]}
    return {"message_type": mtype, "is_complaint": mtype == "complaint", "overall_sentiment": "negative",
            "needs_review": False, "review_reason": "",
            "aspects": [{"classification": {"category": c, "subtype": s}, "sentiment": "negative",
                         "summary": "The customer reports a problem.", "evidence": ev, "evidence_basis": "explicit",
                         "related_symptoms": []} for c, s, ev in items]}


def client_for(payload):
    return LLMClient(MockProvider(responder=lambda s, u: json.dumps(payload)), sleep=lambda s: None)


def test_independent_valid_observation_is_counted_when_another_needs_review():
    """Baseline defect: one unverifiable aspect put the whole message in review, so the independent, verified
    duplicate-charge report created no counted mention at all."""
    m = factories.message(text=TEXT)
    payload = reply([("billing_subscription", "unexpected_charge", "charged twice"),
                     ("application_errors", "library_data_loss", "my library was wiped")])  # quote not in the text
    AnalysisService(client_for(payload)).run(limit=1)
    assert m.analyses.get().status == "needs_review"
    assert IssueMention.objects.filter(message=m, is_active=True).values_list("issue__key", flat=True).get() == \
        "billing_subscription.unexpected_charge"


def test_validator_only_change_keeps_a_separate_result(monkeypatch):
    """Baseline defect: results were unique per (message, provider, model, prompt) only, so a validator-only change
    could not produce a separate, traceable result for the same message."""
    m = factories.message(text=TEXT)
    payload = reply([("billing_subscription", "unexpected_charge", "charged twice")])
    AnalysisService(client_for(payload)).run(limit=1)
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-demo")
    AnalysisService(client_for(payload)).run(limit=1, message_ids=[m.pk])
    assert MessageAnalysis.objects.filter(message=m).count() == 2


def test_job_stops_when_only_the_validator_changed(manager, monkeypatch):
    """Baseline defect: the job guard compared the prompt version only; a job ran under a different validator."""
    m = factories.message(text=TEXT)
    client = client_for(reply([("billing_subscription", "unexpected_charge", "charged twice")]))
    job = jobs.create_job(user=manager, selection="message_ids", message_ids=[m.pk], max_messages=1, client=client)
    jobs.authorize(job, manager)
    monkeypatch.setattr(extraction, "VALIDATOR_VERSION", "validator-demo")
    done = jobs.run_job(job.pk, client=client)
    assert done.status == "stopped" and not MessageAnalysis.objects.exists()


def test_safeguard_invalid_pair_is_never_remapped_into_a_counted_label():
    """Baseline safeguard (must pass before AND after): a cross-category pair is not repaired into a label."""
    m = factories.message(text="the app is down during my commute")
    AnalysisService(client_for(reply([("application_errors", "service_outage", "the app is down")]))).run(limit=1)
    assert m.analyses.get().status == "needs_review" and not IssueMention.objects.filter(message=m).exists()
