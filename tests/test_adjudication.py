"""Manager adjudication of disagreeing labels: permissions, blindness to model output, separate storage."""
import pytest

from feedback.models import EvaluationLabel, MessageAnalysis
from feedback.services import evaluation

pytestmark = pytest.mark.django_db


@pytest.fixture
def disagreement(tiny_cohort, analyst, manager):
    m = tiny_cohort[0]
    evaluation.save_label(analyst, m, "complaint", ["billing_subscription.unexpected_charge"], notes="charged")
    evaluation.save_label(manager, m, "question", [])
    MessageAnalysis.objects.create(message=m, provider="openai", model_name="gpt-4o-mini", prompt_version="extract-v2",
                                   is_mock=False, source="llm", status="succeeded", message_type="praise",
                                   review_reasons=["MODEL-ONLY-MARKER"], is_current=True)
    return m


def test_adjudication_page_is_manager_only(client, analyst, viewer, disagreement):
    for user in (analyst, viewer):
        client.force_login(user)
        assert client.get("/evaluation/adjudicate/").status_code == 403
        assert client.post("/evaluation/adjudicate/", {"message": disagreement.pk,
                                                       "message_type": "complaint"}).status_code == 403
    assert not EvaluationLabel.objects.filter(role="adjudicator").exists()


def test_adjudication_shows_human_labels_never_model_output(client, manager, disagreement):
    client.force_login(manager)
    html = client.get("/evaluation/adjudicate/").content.decode()
    assert disagreement.text in html and "Annotator 1" in html and "Annotator 2" in html
    assert "billing_subscription.unexpected_charge" in html and "charged" in html
    assert "praise" not in html.split("Adjudicated message type")[0].split("Independent human labels")[1]
    assert "MODEL-ONLY-MARKER" not in html and "gpt-4o-mini" not in html
    assert "<td>ana</td>" not in html and "<td>mgr</td>" not in html  # annotators shown as numbers, not names


def test_adjudication_post_is_stored_separately(client, manager, disagreement):
    client.force_login(manager)
    r = client.post("/evaluation/adjudicate/", {"message": disagreement.pk, "message_type": "complaint",
                                                "issue_keys": ["billing_subscription.unexpected_charge"]})
    assert r.status_code == 302
    adj = EvaluationLabel.objects.get(role="adjudicator")
    assert adj.annotator == manager and adj.message_type == "complaint"
    assert EvaluationLabel.objects.filter(role="annotator", message=disagreement).count() == 2
    assert "No disagreements" in client.get("/evaluation/adjudicate/").content.decode()


@pytest.mark.parametrize("data", [{"message": "abc"}, {"message": ""}, {"message": "999999"}])
def test_adjudication_rejects_unknown_messages(client, manager, tiny_cohort, data):
    client.force_login(manager)
    assert client.post("/evaluation/adjudicate/", {**data, "message_type": "complaint"}).status_code == 404


def test_adjudication_of_an_undisputed_message_is_refused(client, manager, tiny_cohort):
    client.force_login(manager)
    r = client.post("/evaluation/adjudicate/", {"message": tiny_cohort[1].pk, "message_type": "complaint"},
                    follow=True)
    assert "disagreeing labels" in r.content.decode() and not EvaluationLabel.objects.exists()
    r = client.post("/evaluation/adjudicate/", {"message": tiny_cohort[1].pk, "message_type": "nonsense"},
                    follow=True)
    assert "Please correct the form" in r.content.decode()


def test_annotator_page_stays_blind_to_other_labels(client, analyst, manager, tiny_cohort):
    evaluation.save_label(manager, tiny_cohort[0], "praise", [], notes="OTHER-ANNOTATOR-NOTE")
    client.force_login(analyst)
    html = client.get("/evaluation/label/").content.decode()
    assert tiny_cohort[0].text in html and "OTHER-ANNOTATOR-NOTE" not in html and "adjudicate" not in html
