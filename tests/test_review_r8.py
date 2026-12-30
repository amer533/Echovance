"""Regressions for finding R8 of the second independent review (source revision 2, sha256 e5c46ce5…).

R8: several accepted observations of one message can share that bucket's single IssueMention. The mention carried
one evidence quote, and that quote was also used as "the" evidence of every supporter: a reviewer-corrected quote of
the second supporter was not kept anywhere except the shared mention (which kept the first supporter's quote), the
audit log recorded the shared mention's quote for whichever observation was reviewed, and rejecting the first
supporter restored the remaining supporter's ORIGINAL model quote instead of its reviewed one.

The reviewer's original probe file was not available when these were written (the review package could not be
retrieved); the two probes below are reconstructed under the reviewer's test names from the reported defect and keep
its invariants. Invented data only; no provider request. Software checks, not model-quality measurements.
"""
import pytest

from feedback.models import IssueMention
from feedback.services import acceptance
from tests.v5 import obs, out, run_with

pytestmark = pytest.mark.django_db
CRASH = "application_errors.app_crash"
TEXT = "The app crashes when I share a playlist. Separately the app crashes when my car connects."
Q1, Q2 = "The app crashes when I share a playlist", "the app crashes when my car connects"
Q1_REVIEWED, Q2_REVIEWED = "crashes when I share a playlist", "crashes when my car connects"


def _shared():
    _, a = run_with(out([obs(CRASH, Q1, desc="Crash during playlist sharing."),
                         obs(CRASH, Q2, desc="Crash on car connection.")]), TEXT)
    o1, o2 = a.observations.order_by("index")
    assert o1.decision == o2.decision == "accepted" and o1.mention_id == o2.mention_id
    return a, o1, o2


def _fresh(o):
    o.refresh_from_db()
    return o


def test_rejecting_one_supporter_preserves_the_other_reviewed_evidence(analyst):
    a, o1, o2 = _shared()
    acceptance.decide(o2, analyst, "accepted", "narrower quote", evidence=Q2_REVIEWED)
    acceptance.decide(o1, analyst, "rejected", "not a crash")
    m = IssueMention.objects.get(pk=_fresh(o2).mention_id)
    assert m.is_active
    assert m.evidence_text == Q2_REVIEWED  # the remaining supporter's REVIEWED quote, not its model proposal
    assert TEXT[m.evidence_start:m.evidence_end] == Q2_REVIEWED
    assert IssueMention.objects.filter(message=a.message, issue__key=CRASH, is_active=True).count() == 1
    # the model proposal and the automatic decision stay immutable
    assert (o2.evidence_text, o2.auto_decision, o2.mapping) == (Q2, "accepted", "known_mapping")


def test_each_shared_observation_audit_uses_its_own_reviewed_quote(analyst):
    a, o1, o2 = _shared()
    acceptance.decide(o1, analyst, "accepted", "narrower quote", evidence=Q1_REVIEWED)
    acceptance.decide(o2, analyst, "accepted", "narrower quote", evidence=Q2_REVIEWED)
    d1, d2 = _fresh(o1).decisions.get(), _fresh(o2).decisions.get()
    assert (d1.before["evidence"], d1.after["evidence"]) == (Q1, Q1_REVIEWED)
    assert (d2.before["evidence"], d2.after["evidence"]) == (Q2, Q2_REVIEWED)  # not o1's quote of the mention
    for d, q in ((d1, Q1_REVIEWED), (d2, Q2_REVIEWED)):
        assert TEXT[d.after["evidence_span"][0]:d.after["evidence_span"][1]] == q
    assert (o1.accepted_evidence_text, o2.accepted_evidence_text) == (Q1_REVIEWED, Q2_REVIEWED)
    assert (o1.evidence_text, o2.evidence_text) == (Q1, Q2)  # proposals unchanged


def test_correcting_the_representative_quote_updates_the_shared_mention(analyst):
    _, o1, o2 = _shared()
    acceptance.decide(o1, analyst, "accepted", "narrower quote", evidence=Q1_REVIEWED)
    m = IssueMention.objects.get(pk=o1.mention_id)
    assert m.is_active and m.evidence_text == Q1_REVIEWED  # the corrected-away quote is not left on the mention


def test_rejected_or_corrected_evidence_is_never_resurrected(analyst):
    a, o1, o2 = _shared()
    acceptance.decide(o2, analyst, "accepted", "narrower quote", evidence=Q2_REVIEWED)
    acceptance.decide(o2, analyst, "rejected", "not a crash after all")
    assert _fresh(o2).accepted_evidence_text == "" and o2.accepted_evidence_start is None
    acceptance.decide(o1, analyst, "rejected", "not a crash either")
    m = IssueMention.objects.get(pk=o1.mention_id)
    assert not m.is_active  # no accepted supporter left; o2's rejected quotes do not revive it
    assert not IssueMention.objects.filter(message=a.message, is_active=True).exists()
    log = list(o2.decisions.order_by("id").values_list("before", "after"))
    assert log[0][1]["evidence"] == Q2_REVIEWED and log[1][0]["evidence"] == Q2_REVIEWED  # append-only history


def test_audit_shows_the_shared_mention_separately(analyst):
    _, o1, o2 = _shared()
    acceptance.decide(o2, analyst, "accepted", "narrower quote", evidence=Q2_REVIEWED)
    after = _fresh(o2).decisions.get().after
    assert after["evidence"] == Q2_REVIEWED and after["mention_evidence"] == Q1  # representative = first supporter
    assert after["mention_id"] == o1.mention_id and after["mention_active"]


# ------------------------------------------------------------------ lifecycle checks (reviewer's acceptance criteria)
CHARGE = "billing_subscription.unexpected_charge"
BILL_TEXT = "The app crashes. I was charged twice. A second unexpected charge appeared."


def _corrected_billing(manager):
    """Reviewer's reproduction A: a crash observation corrected into an existing billing bucket."""
    _, a = run_with(out([obs(CRASH, "The app crashes", desc="Crash at launch."),
                         obs(CHARGE, "A second unexpected charge appeared", desc="An unexpected charge.")]), BILL_TEXT)
    corrected, billing = a.observations.order_by("index")
    corrected = acceptance.decide(corrected, manager, "accepted", "Correct to the explicit billing report.",
                                  issue_key=CHARGE, evidence="I was charged twice")
    return a, corrected, _fresh(billing)


def _span(text, start, end):
    return text[start:end]


def test_corrected_supporter_keeps_quote_and_offsets_after_the_other_is_rejected(manager):
    a, corrected, billing = _corrected_billing(manager)
    acceptance.decide(billing, manager, "rejected", "Keep the corrected observation.")
    m = IssueMention.objects.get(issue__key=CHARGE, is_active=True)
    corrected = _fresh(corrected)
    assert (m.evidence_text, _span(BILL_TEXT, m.evidence_start, m.evidence_end)) == ("I was charged twice",) * 2
    assert (corrected.accepted_evidence_start, corrected.accepted_evidence_end) == (m.evidence_start, m.evidence_end)
    # the proposal, its mapping and the automatic decision are untouched; the crash mention has no supporter left
    assert (corrected.category, corrected.subtype, corrected.evidence_text, corrected.mapping, corrected.auto_decision) == (
        "application_errors", "app_crash", "The app crashes", "known_mapping", "accepted")
    assert not IssueMention.objects.filter(message=a.message, issue__key=CRASH, is_active=True).exists()
    ev = corrected.decisions.get()
    assert (ev.before["issue_key"], ev.before["evidence"], ev.before["evidence_span"]) == (CRASH, "The app crashes", [0, 15])
    assert (ev.after["issue_key"], ev.after["evidence"]) == (CHARGE, "I was charged twice")
    assert _span(BILL_TEXT, *ev.after["evidence_span"]) == "I was charged twice"


def test_repeated_review_starts_from_the_effective_state(manager):
    _, corrected, _ = _corrected_billing(manager)
    again = acceptance.decide(corrected, manager, "accepted", "Re-confirm without changing anything.")
    assert (again.issue.key, again.accepted_evidence_text) == (CHARGE, "I was charged twice")  # no silent revert
    ev = again.decisions.latest("id")
    assert ev.before["issue_key"] == ev.after["issue_key"] == CHARGE
    assert ev.before["evidence"] == ev.after["evidence"] == "I was charged twice"
    assert ev.after["changed_from_proposal"] is True


def test_reject_and_reaccept_reuses_the_mention_and_the_log_stays_append_only(manager):
    a, o1, o2 = _shared()
    acceptance.decide(o1, manager, "accepted", "narrower", evidence=Q1_REVIEWED)
    first = list(o1.decisions.values_list("id", "before", "after"))
    acceptance.decide(o1, manager, "rejected", "not a crash")
    acceptance.decide(o2, manager, "rejected", "not a crash either")  # last supporter removed
    m = IssueMention.objects.get(pk=o1.mention_id)
    assert not m.is_active and not IssueMention.objects.filter(message=a.message, is_active=True).exists()
    acceptance.decide(o2, manager, "accepted", "it is a crash after all", evidence=Q2_REVIEWED)
    m.refresh_from_db()
    assert m.is_active and m.evidence_text == Q2_REVIEWED  # same bucket mention re-activated, never Q1/Q1_REVIEWED
    assert IssueMention.objects.filter(message=a.message, issue__key=CRASH).count() == 1
    assert list(o1.decisions.order_by("id").values_list("id", "before", "after"))[:1] == first  # history unchanged
    assert [d.to_decision for d in _fresh(o1).decisions.order_by("id")] == ["accepted", "rejected"]


def test_corrected_invalid_observation_records_its_reviewed_evidence(manager):
    text = "The app crashes when I start playback."
    _, a = run_with(out([obs("invented.invalid", "The app crashes")]), text)
    o = acceptance.decide(a.observations.get(), manager, "accepted", "Correct the invalid key.", issue_key=CRASH,
                          evidence="crashes when I start playback")
    assert (o.mapping, o.category, o.auto_decision) == ("invalid_output", "", "pending")  # provenance kept
    assert _span(text, o.accepted_evidence_start, o.accepted_evidence_end) == "crashes when I start playback"
    assert IssueMention.objects.get(issue__key=CRASH, is_active=True).evidence_text == "crashes when I start playback"


def test_grouping_text_uses_the_accepted_evidence(manager):
    from feedback.services import clusters
    _, corrected, _ = _corrected_billing(manager)
    doc = clusters._doc_for_observation(_fresh(corrected))
    assert "I was charged twice" in doc and "The app crashes" not in doc


def test_acceptance_version_distinguishes_the_reviewed_evidence_semantics(settings):
    from feedback.ai import extraction, identity
    assert extraction.ACCEPTANCE_POLICY == "acceptance-v3"
    d = identity.definition("openai", "gpt-4o-mini")
    assert d["acceptance_policy"] == "acceptance-v3"
    assert identity.config_hash(d) != identity.config_hash({**d, "acceptance_policy": "acceptance-v2"})
