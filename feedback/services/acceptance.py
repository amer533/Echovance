"""Authoritative acceptance service for policy-tracked analyses (extract-v5 / acceptance-v1 and later).

This module is the ONLY code that creates, re-activates or deactivates IssueMentions for analyses with
per-observation decisions. Counted mentions therefore exist exactly for accepted observations of the current
analysis, whatever the message-level status:

* persist_observations   called by the analysis service inside its transaction: one ExtractionObservation per
                         model observation; automatically accepted ones get a mention.
* decide                 a reviewer accepts or rejects ONE observation (permission run_pipeline, reason required,
                         same evidence rules as the validator, before/after logged in ObservationDecision).
                         Rejecting one observation never touches an independent accepted one.
* close_review           a reviewer resolves message-level reasons (model concern, type contradiction, missing
                         observations) once no observation is pending.

Idempotency: an observation holds at most one mention; accepting it again re-activates the same mention, and the
existing database constraints (one mention per analysis+issue, one ACTIVE mention per message+issue) make a
duplicate active mention impossible. Decisions on a superseded (non-current) analysis are refused, so history is
never rewritten. Legacy analyses (no configuration identity) keep their original all-or-nothing semantics.
"""
from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from feedback import taxonomy
from feedback.ai import extraction
from feedback.models import CustomerMessage, ExtractionObservation, IssueMention, MessageAnalysis, ObservationDecision

from .actions import ActionError
from .grouping import get_or_create_issue

O = ExtractionObservation.Decision


def can_review(user) -> bool:
    return bool(user and user.is_authenticated and user.has_perm("feedback.run_pipeline"))


def _snapshot(o: ExtractionObservation) -> dict:
    """Audit values of THIS observation. `evidence` is its own effective evidence while accepted (automatic or
    reviewed quote), otherwise the model's proposal; the shared mention's representative quote is listed apart."""
    m = o.mention
    accepted = o.decision == O.ACCEPTED
    return {"decision": o.decision, "issue_key": o.issue.key if o.issue_id else "",
            "evidence": o.accepted_evidence_text if accepted else o.evidence_text,
            "evidence_span": ([o.accepted_evidence_start, o.accepted_evidence_end] if accepted
                              else [o.evidence_start, o.evidence_end]),
            "evidence_source": "accepted" if accepted else "proposal",
            "mention_id": o.mention_id, "mention_active": bool(m and m.is_active),
            "mention_evidence": m.evidence_text if m else ""}


def _supporters(mention: IssueMention, exclude_pk: int | None = None):
    qs = ExtractionObservation.objects.filter(mention=mention, decision=O.ACCEPTED)
    return qs.exclude(pk=exclude_pk) if exclude_pk else qs


def _sync_mention(m: IssueMention, exclude_pk: int | None = None) -> None:
    """Derive a bucket mention from its accepted supporters (optionally ignoring one that is being released): active
    while any supports it, showing the lowest-index supporter's OWN accepted evidence; inactive history otherwise.
    Rejected or corrected-away quotes are never used. A supporter whose evidence is unknown (reviewed before 0013)
    is skipped; if no supporter's evidence is known, the mention's stored evidence is left as it is."""
    others = list(_supporters(m, exclude_pk).order_by("index"))
    if not others:
        IssueMention.objects.filter(pk=m.pk).update(is_active=False)
        return
    k = next((s for s in others if s.accepted_evidence_start is not None and s.accepted_evidence_end), None)
    if k is None:
        IssueMention.objects.filter(pk=m.pk).update(is_active=True)
        return
    IssueMention.objects.filter(pk=m.pk).update(
        is_active=True, evidence_text=k.accepted_evidence_text[:500], evidence_start=k.accepted_evidence_start,
        evidence_end=k.accepted_evidence_end, summary=k.description[:300] or m.summary,
        sentiment=k.sentiment or m.sentiment)


def _release(o: ExtractionObservation) -> None:
    """`o` stops supporting its mention. The mention stays active while another accepted observation of the same
    message and bucket still supports it (it then shows that observation's own accepted quote); otherwise it becomes
    inactive history. An independent accepted observation is therefore never switched off by this one."""
    if o.mention is not None:
        _sync_mention(o.mention, exclude_pk=o.pk)


def _activate(o: ExtractionObservation, analysis: MessageAnalysis, issue, sentiment: str, summary: str,
              evidence: str, start: int, end: int) -> IssueMention:
    """Give an accepted observation the bucket mention of its message. A root counts once per bucket: a second
    independent accepted observation in the same bucket SHARES the existing active mention instead of creating
    another one (decide then re-derives the shared mention's representative evidence with _sync_mention)."""
    if o.mention_id and o.mention.issue_id != issue.pk:
        _release(o)  # moved to another bucket: the old mention keeps only its other supporters
    active = IssueMention.objects.filter(message_id=analysis.message_id, issue=issue, is_active=True).first()
    if active is not None:
        if active.analysis_id != analysis.pk:
            raise ActionError(f"An active {issue.key} mention of another analysis exists for this message.")
        if active.pk == o.mention_id and not _supporters(active, o.pk).exists():
            active.sentiment, active.summary = sentiment or active.sentiment, summary[:300]
            active.evidence_text, active.evidence_start, active.evidence_end = evidence[:500], start, end
            active.save()
        return active
    existing = IssueMention.objects.filter(analysis=analysis, issue=issue).first()
    if existing is not None:  # an inactive mention of this analysis for that bucket (earlier decision): reuse it
        existing.is_active, existing.sentiment, existing.summary = True, sentiment or existing.sentiment, summary[:300]
        existing.evidence_text, existing.evidence_start, existing.evidence_end = evidence[:500], start, end
        existing.save()
        return existing
    return IssueMention.objects.create(
        issue=issue, analysis=analysis, message_id=analysis.message_id,
        message_created_at=analysis.message.created_at, sentiment=sentiment or "negative", summary=summary[:300],
        evidence_text=evidence[:500], evidence_start=start, evidence_end=end, source=analysis.source)


def persist_observations(analysis: MessageAnalysis, validated: extraction.ValidatedExtraction) -> list[int]:
    """Store every observation with its automatic decision; accepted ones get a mention. Returns new mention ids.
    Must run inside the caller's transaction (the analysis is being created/updated there)."""
    analysis.observations.all().delete()
    new_ids = []
    for v in validated.observations:
        o = ExtractionObservation.objects.create(
            analysis=analysis, message_id=analysis.message_id, index=v.index, description=v.description[:300],
            evidence_text=v.evidence[:500], evidence_start=v.start, evidence_end=v.end, basis=v.basis,
            mapping=v.mapping, category=v.category, subtype=v.subtype, sentiment=v.sentiment, reasons=v.reasons,
            auto_decision=v.decision, decision=v.decision)
        if v.decision == O.ACCEPTED:
            o.accepted_evidence_text, o.accepted_evidence_start, o.accepted_evidence_end = v.evidence[:500], v.start, v.end
            issue = get_or_create_issue(v.category, v.subtype)
            o.mention = _activate(o, analysis, issue, v.sentiment, v.description, v.evidence, v.start, v.end)
            o.issue = issue
            o.save(update_fields=["mention", "issue", "accepted_evidence_text", "accepted_evidence_start",
                                  "accepted_evidence_end"])
            new_ids.append(o.mention_id)
    return new_ids


def message_level_reasons(analysis: MessageAnalysis) -> list[str]:
    return [r for r in analysis.review_reasons if not r.startswith("observation_")]


def refresh_review_state(analysis: MessageAnalysis) -> None:
    """Keep review_state and the message's analysis_status consistent with the observation decisions."""
    if not analysis.is_policy_tracked or analysis.status == MessageAnalysis.Status.FAILED:
        return
    pending = analysis.observations.filter(decision=O.PENDING).exists()
    if analysis.status == MessageAnalysis.Status.SUCCEEDED and not pending:
        state = MessageAnalysis.ReviewState.NONE
    elif pending:
        state = MessageAnalysis.ReviewState.OPEN
    elif message_level_reasons(analysis) and analysis.review_closed_at is None:
        state = MessageAnalysis.ReviewState.OPEN  # observations decided, message-level reasons still unresolved
    else:
        state = MessageAnalysis.ReviewState.COMPLETE
    MessageAnalysis.objects.filter(pk=analysis.pk).update(review_state=state)
    analysis.review_state = state
    if analysis.is_current:
        S = CustomerMessage.AnalysisStatus
        status = S.NEEDS_REVIEW if state == MessageAnalysis.ReviewState.OPEN else S.COMPLETED
        CustomerMessage.objects.filter(pk=analysis.message_id).update(analysis_status=status)


def _locked_current(observation: ExtractionObservation) -> tuple[ExtractionObservation, MessageAnalysis]:
    # lock only the rows themselves (PostgreSQL cannot lock the nullable side of the mention/issue joins)
    o = (ExtractionObservation.objects.select_for_update(of=("self",)).select_related("mention", "issue")
         .get(pk=observation.pk))
    a = MessageAnalysis.objects.select_for_update(of=("self",)).select_related("message").get(pk=o.analysis_id)
    if not a.is_current:
        raise ActionError("This analysis is no longer current; decisions on superseded analyses are kept as history.")
    if a.status == MessageAnalysis.Status.FAILED:
        raise ActionError("A failed analysis has no observations to decide.")
    return o, a


def decide(observation: ExtractionObservation, user, decision: str, reason: str, *, issue_key: str = "",
           evidence: str = "") -> ExtractionObservation:
    """Accept or reject one observation. Accepting needs a valid taxonomy key (default: the model's proposal) and
    evidence found verbatim in the message with a letter or digit (default: the model's quote). A reviewer may
    deliberately accept a broad `.other` bucket with real evidence; that is recorded as such in the log."""
    if not can_review(user):
        raise PermissionDenied("Reviewing observations needs the run_pipeline permission.")
    if decision not in (O.ACCEPTED, O.REJECTED):
        raise ActionError("Decision must be 'accepted' or 'rejected'.")
    reason = " ".join((reason or "").split())
    if not reason:
        raise ActionError("A reason is required for every review decision.")
    with transaction.atomic():
        o, a = _locked_current(observation)
        before = _snapshot(o)
        after_extra = {}
        if decision == O.ACCEPTED:
            # Blank fields keep the observation's EFFECTIVE state (its accepted issue and evidence) when it is
            # accepted; only otherwise do they default to the model's proposal. A repeated confirmation therefore
            # never silently reverts a reviewer's correction.
            accepted = o.decision == O.ACCEPTED
            key = (issue_key or (o.issue.key if accepted and o.issue_id else o.proposed_key)).strip()
            cat, _, sub = key.partition(".")
            if not taxonomy.is_valid(cat, sub):
                raise ActionError("Choose a valid issue (category.subtype) from the taxonomy; nothing is remapped.")
            if evidence.strip():
                span = extraction.locate_evidence(evidence.strip(), a.message.text)
            elif accepted and o.accepted_evidence_start is not None and o.accepted_evidence_end:
                span = (o.accepted_evidence_start, o.accepted_evidence_end)
            else:
                span = extraction.locate_evidence(o.evidence_text, a.message.text)
            if span is None or not extraction.has_text(a.message.text[span[0]:span[1]]):
                raise ActionError("Evidence must be copied exactly from the message and contain a letter or digit.")
            issue = get_or_create_issue(cat, sub)
            text = a.message.text[span[0]:span[1]]
            previous_issue = o.issue_id
            o.mention = _activate(o, a, issue, o.sentiment, o.description or "Accepted by a reviewer.", text, *span)
            o.issue = issue
            o.accepted_evidence_text, (o.accepted_evidence_start, o.accepted_evidence_end) = text[:500], span
            after_extra = {"broad_bucket": sub == "other", "changed_from_proposal": key != o.proposed_key,
                           "original_mapping": o.mapping}
            # A changed bucket ends problem-group memberships of the old bucket in this same transaction.
            from .clusters import end_incompatible_memberships
            ended = end_incompatible_memberships(o, issue, user, f"observation reviewed into {issue.key}")
            if ended or (previous_issue and previous_issue != issue.pk):
                after_extra["ended_memberships"] = ended
        else:
            _release(o)
            o.issue = None
            o.accepted_evidence_text, o.accepted_evidence_start, o.accepted_evidence_end = "", None, None
        o.decision, o.decision_source = decision, ExtractionObservation.DecisionSource.HUMAN
        o.decided_by, o.decided_at, o.decision_note = user, timezone.now(), reason[:500]
        o.save()
        if decision == O.ACCEPTED:
            _sync_mention(o.mention)  # the shared mention shows its first supporter's CURRENT accepted quote
        o.refresh_from_db()
        ObservationDecision.objects.create(observation=o, actor=user, from_decision=before["decision"],
                                           to_decision=decision, before=before, after={**_snapshot(o), **after_extra},
                                           reason=reason[:500])
        refresh_review_state(a)
        transaction.on_commit(_refresh_derived)
    return o


def close_review(analysis: MessageAnalysis, user, reason: str) -> MessageAnalysis:
    """Resolve the message-level review reasons after every observation has been decided."""
    if not can_review(user):
        raise PermissionDenied("Reviewing analyses needs the run_pipeline permission.")
    reason = " ".join((reason or "").split())
    if not reason:
        raise ActionError("A reason is required to close a review.")
    with transaction.atomic():
        a = MessageAnalysis.objects.select_for_update().get(pk=analysis.pk)
        if not (a.is_current and a.is_policy_tracked) or a.status == MessageAnalysis.Status.FAILED:
            raise ActionError("Only the current, policy-tracked analysis of a message can be closed.")
        if a.observations.filter(decision=O.PENDING).exists():
            raise ActionError("Decide every pending observation first.")
        a.review_closed_by, a.review_closed_at, a.review_close_note = user, timezone.now(), reason[:500]
        a.save(update_fields=["review_closed_by", "review_closed_at", "review_close_note"])
        refresh_review_state(a)
        transaction.on_commit(_refresh_derived)
    return a


def _refresh_derived() -> None:
    from . import trends
    trends.refresh_alert_staleness()


def counts(analysis: MessageAnalysis) -> dict:
    """accepted / pending / rejected observation counts (zeros for legacy analyses)."""
    out = {"accepted": 0, "pending": 0, "rejected": 0}
    for d in analysis.observations.values_list("decision", flat=True):
        out[d] += 1
    return out
