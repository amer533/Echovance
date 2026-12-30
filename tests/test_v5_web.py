"""extract-v5 pages and API: wording of automatic acceptance, permissions, escaping (invented data)."""
import pytest

from feedback.models import ExtractionObservation, IssueMention
from tests.v5 import obs, out, run_with

pytestmark = pytest.mark.django_db
TEXT = "I was charged twice <b>today</b> and a weird glitch"


@pytest.fixture
def analysed():
    payload = out([obs("billing_subscription.unexpected_charge", "charged twice",
                       desc="<script>alert('x')</script> The customer reports a duplicate charge."),
                   obs("application_errors.other", "a weird glitch", mapping="taxonomy_gap")])
    return run_with(payload, TEXT)


def test_message_page_states_what_automatic_acceptance_means(client, viewer, analysed):
    m, a = analysed
    client.force_login(viewer)
    html = client.get(f"/messages/{m.pk}/").content.decode()
    assert "accepted automatically" in html and "Not human-verified" in html
    assert "1 accepted, 1 pending, 0 rejected" in html and "Accepted observations below are counted" in html
    assert "<script>alert('x')</script>" not in html and "&lt;script&gt;" in html
    assert "Review this observation" not in html  # viewers cannot review


def test_analyst_reviews_from_the_page_with_a_reason(client, analyst, analysed):
    m, a = analysed
    client.force_login(analyst)
    assert "Review this observation" in client.get(f"/messages/{m.pk}/").content.decode()
    gap = a.observations.get(index=1)
    client.post(f"/review/observations/{gap.pk}/decide/", {"decision": "accepted", "reason": "",
                                                            "issue_key": "application_errors.app_crash"})
    gap.refresh_from_db()
    assert gap.decision == "pending"  # no reason -> refused
    r = client.post(f"/review/observations/{gap.pk}/decide/", {"decision": "rejected", "reason": "not a problem",
                                                                "next": "https://evil.example/"})
    assert r.status_code == 302 and r["Location"] == f"/messages/{m.pk}/"  # never redirects off-site
    gap.refresh_from_db()
    assert gap.decision == "rejected" and IssueMention.objects.filter(message=m, is_active=True).count() == 1


def test_viewer_cannot_decide_through_web_or_api(client, api, viewer, analysed):
    m, a = analysed
    gap = a.observations.get(index=1)
    client.force_login(viewer)
    client.post(f"/review/observations/{gap.pk}/decide/", {"decision": "accepted", "reason": "x"})
    api.force_authenticate(viewer)
    assert api.post(f"/api/observations/{gap.pk}/decide/", {"decision": "accepted", "reason": "x"},
                    format="json").status_code == 403
    assert ExtractionObservation.objects.get(pk=gap.pk).decision == "pending"
    assert api.post(f"/api/messages/{m.pk}/close-review/", {"reason": "x"}, format="json").status_code == 403


def test_review_queue_lists_pending_and_gap_observations(client, analyst, analysed):
    client.force_login(analyst)
    html = client.get("/review/observations/?decision=pending&mapping=taxonomy_gap").content.decode()
    assert html.count('data-testid="observation"') == 1 and "a weird glitch" in html
    assert "&lt;b&gt;today&lt;/b&gt;" in html  # message text escaped


def test_api_decide_and_close_review(api, analyst, analysed):
    m, a = analysed
    api.force_authenticate(analyst)
    gap = a.observations.get(index=1)
    r = api.post(f"/api/observations/{gap.pk}/decide/", {"decision": "accepted", "reason": "a specific crash",
                                                         "issue_key": "application_errors.app_crash"}, format="json")
    body = r.json()
    assert r.status_code == 200 and body["decision"] == "accepted" and body["auto_decision"] == "pending"
    assert body["decisions"][0]["actor"]["username"] == analyst.username
    bad = api.post(f"/api/observations/{gap.pk}/decide/", {"decision": "accepted", "reason": "x",
                                                           "evidence": "never written"}, format="json")
    assert bad.status_code == 400 and "copied exactly" in bad.json()["detail"]
    detail = api.get(f"/api/messages/{m.pk}/").json()
    assert detail["analyses"][0]["observation_counts"] == {"accepted": 2, "pending": 0, "rejected": 0}
    assert detail["analysis_status"] == "completed"


def test_new_pages_render_for_signed_in_users_only(client, viewer):
    for url in ("/review/observations/", "/clusters/", "/clusters/discovery/", "/trends/runs/"):
        assert client.get(url).status_code == 302  # login required
    client.force_login(viewer)
    for url in ("/review/observations/", "/clusters/", "/clusters/discovery/", "/trends/runs/"):
        assert client.get(url).status_code == 200
    assert client.post("/trends/runs/detect/", {"extraction_config": "x"}).status_code == 403
