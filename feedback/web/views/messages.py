"""Message list/detail, human corrections and the synchronous Analyse button."""
from __future__ import annotations

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required, permission_required
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from feedback.ai.client import LLMConfigError
from feedback.models import AnalysisRun, CustomerMessage, Issue, IssueMention
from feedback.services import actions as action_service
from feedback.services import acceptance, corrections
from feedback.services.analysis import AnalysisService

from .. import forms
from ._helpers import _page, _query_without_page


def highlight_segments(text: str, mentions) -> list[tuple[str, bool]]:
    """Split text into (segment, is_evidence) using verified evidence offsets; overlaps are merged."""
    spans = sorted((m.evidence_start, m.evidence_end) for m in mentions if m.evidence_end <= len(text))
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, cursor = [], 0
    for a, b in merged:
        if a > cursor:
            out.append((text[cursor:a], False))
        out.append((text[a:b], True))
        cursor = b
    if cursor < len(text):
        out.append((text[cursor:], False))
    return out


@login_required
def message_list(request):
    qs = CustomerMessage.objects.all()
    f = request.GET
    role = f.get("role", "root")
    if role == "root":
        qs = qs.filter(author_role="customer", is_thread_root=True)
    elif role in ("customer", "agent"):
        qs = qs.filter(author_role=role)
    if f.get("status") in CustomerMessage.AnalysisStatus.values:
        qs = qs.filter(analysis_status=f["status"])
    if f.get("issue", "").isdigit():
        qs = qs.filter(mentions__issue_id=int(f["issue"]), mentions__is_active=True).distinct()
    if f.get("q"):
        qs = qs.filter(text__icontains=f["q"][:100])
    if f.get("batch", "").isdigit():
        qs = qs.filter(import_batch_id=int(f["batch"]))
    qs = qs.prefetch_related(Prefetch("mentions", IssueMention.objects.filter(is_active=True).select_related("issue"),
                                      to_attr="active_mentions"))
    return render(request, "feedback/messages.html", {
        "page": _page(request, qs), "filters": f, "role": role, "query": _query_without_page(request),
        "statuses": CustomerMessage.AnalysisStatus.choices,
        "issues": Issue.objects.order_by("key"), "run_form": forms.RunAnalysisForm(),
        "runs": AnalysisRun.objects.all()[:5],
    })


@login_required
def message_detail(request, pk):
    msg = get_object_or_404(CustomerMessage, pk=pk)
    analyses = msg.analyses.prefetch_related("mentions__issue").order_by("-is_current", "-created_at")
    current = next((a for a in analyses if a.is_current), None)
    mentions = list(current.mentions.all()) if current else []
    # Accepted aspects that carry model-paraphrased symptoms (shown apart from the verbatim evidence quotes).
    symptom_aspects = [a for a in ((current.validated_output or {}).get("aspects", []) if current else [])
                       if a.get("related_symptoms")]
    # extract-v5: every observation with its decision (legacy analyses have none)
    observations = list(current.observations.select_related("issue", "decided_by", "analysis")) if current else []
    from .review import ISSUE_KEYS
    thread = []
    if msg.in_response_to_id:
        parent = CustomerMessage.objects.filter(source_message_id=msg.in_response_to_id).first()
        if parent:
            thread.append(("In response to", parent))
    for reply in CustomerMessage.objects.filter(in_response_to_id=msg.source_message_id).order_by("created_at")[:10]:
        thread.append(("Reply", reply))
    return render(request, "feedback/message_detail.html", {
        "msg": msg, "analyses": analyses, "current": current, "mentions": mentions, "thread": thread,
        "symptom_aspects": symptom_aspects, "observations": observations, "issue_keys": ISSUE_KEYS,
        "obs_counts": acceptance.counts(current) if current else None,
        "message_reasons": acceptance.message_level_reasons(current) if current else [],
        "segments": highlight_segments(msg.text, mentions),
        "correction_form": forms.CorrectionForm(initial={"message_type": current.message_type if current else ""})})


@login_required
@require_POST
def message_correct(request, pk):
    msg = get_object_or_404(CustomerMessage, pk=pk)
    form = forms.CorrectionForm(request.POST)
    if not form.is_valid():
        flash.error(request, "Please correct the form: " + "; ".join(
            f"{k}: {' '.join(v)}" for k, v in form.errors.items()))
        return redirect("message-detail", pk=pk)
    try:
        corrections.correct_analysis(msg, request.user, message_type=form.cleaned_data["message_type"],
                                     aspects=form.aspects(), note=form.cleaned_data["note"])
        flash.success(request, "Correction saved as a human analysis; the previous analysis is kept in history.")
    except action_service.ActionError as exc:
        flash.error(request, str(exc))
    return redirect("message-detail", pk=pk)


@login_required
@permission_required("feedback.run_pipeline", raise_exception=True)
@require_POST
def run_analysis(request):
    form = forms.RunAnalysisForm(request.POST)
    if not form.is_valid():
        flash.error(request, "Choose between 1 and the per-request limit of messages.")
        return redirect("messages")
    try:
        service = AnalysisService()
        limit = form.cleaned_data["limit"]
        if not service.client.is_mock:  # real provider: no bulk analysis from the UI
            limit = min(limit, settings.LLM["REAL_MAX_PER_REQUEST"])
        run = service.run(limit=limit, user=request.user)
    except LLMConfigError as exc:
        flash.error(request, f"LLM is not configured: {exc.detail}")
        return redirect("messages")
    label = "MOCK provider (not real AI)" if run.is_mock else f"{run.provider}/{run.model_name}"
    level = flash.warning if (run.failed or run.stopped_reason) else flash.success
    level(request, f"Analysis run #{run.pk} with {label}: {run.succeeded} succeeded, "
                   f"{run.needs_review} need review, {run.failed} failed of {run.requested}."
                   + (f" {run.stopped_reason}" if run.stopped_reason else ""))
    return redirect("messages")
