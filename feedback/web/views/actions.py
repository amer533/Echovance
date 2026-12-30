"""Action items: proposals (manual / AI), detail with audit trail, transitions and assignment."""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from feedback.ai.client import LLMConfigError
from feedback.models import ActionItem, Issue, IssueAlert
from feedback.services import actions as action_service
from feedback.services.trends import TrendService

from .. import forms
from ._helpers import _page, _query_without_page, chart_bars


@login_required
def action_list(request):
    qs = ActionItem.objects.select_related("issue", "assignee", "created_by")
    st = request.GET.get("status", "")
    if st in ActionItem.Status.values:
        qs = qs.filter(status=st)
    if request.GET.get("mine"):
        qs = qs.filter(assignee=request.user)
    return render(request, "feedback/actions.html", {
        "page": _page(request, qs), "status": st, "statuses": ActionItem.Status.choices,
        "mine": request.GET.get("mine"), "query": _query_without_page(request)})


@login_required
@require_POST
def action_create(request, issue_pk):
    issue = get_object_or_404(Issue, pk=issue_pk)
    alert = None
    if request.POST.get("alert", "").isdigit():
        alert = get_object_or_404(IssueAlert, pk=int(request.POST["alert"]))
    form = forms.ActionCreateForm(request.POST)
    if not form.is_valid():
        flash.error(request, "Title and description are required.")
        return redirect("issue-detail", pk=issue.pk)
    try:
        act = action_service.create_manual(user=request.user, issue=issue, alert=alert, **form.cleaned_data)
    except action_service.ActionError as exc:
        flash.error(request, str(exc))
        return redirect("issue-detail", pk=issue.pk)
    flash.success(request, "Action proposed. It must be approved before work starts.")
    return redirect("action-detail", pk=act.pk)


@login_required
@require_POST
def action_suggest(request, issue_pk):
    issue = get_object_or_404(Issue, pk=issue_pk)
    alert = None
    if request.POST.get("alert", "").isdigit():
        alert = get_object_or_404(IssueAlert, pk=int(request.POST["alert"]))
    back = redirect("alert-detail", pk=alert.pk) if alert else redirect("issue-detail", pk=issue.pk)
    try:
        act = action_service.suggest_with_ai(user=request.user, issue=issue, alert=alert)
    except LLMConfigError as exc:
        flash.error(request, f"LLM is not configured: {exc.detail}")
        return back
    except action_service.SuggestionError as exc:
        flash.error(request, exc.detail)
        return back
    except action_service.ActionError as exc:
        flash.error(request, str(exc))
        return back
    flash.success(request, "AI proposal created with status 'Proposed'. Review it before approving.")
    return redirect("action-detail", pk=act.pk)


EVENT_LABELS = {"created": "Proposed", "ai_suggested": "AI proposal created", "status_changed": "Status changed",
                "assigned": "Assigned", "edited": "Proposal edited"}


def _label_event(event):
    event.event_label = EVENT_LABELS.get(event.event, event.event)
    return event


@login_required
def action_detail(request, pk):
    act = get_object_or_404(ActionItem.objects.select_related("issue", "alert", "assignee", "decided_by",
                                                              "created_by"), pk=pk)
    svc = TrendService()
    days = timedelta(days=svc.rules["WINDOW_DAYS"])
    end = svc.latest_window_end()
    series, hl = [], None
    if end:
        anchor_end = act.alert.window_end if act.alert else end
        start = (act.alert.baseline_start if act.alert else end - 8 * days)
        series = svc.weekly_series(act.issue, start, min(end, anchor_end + 4 * days) if act.alert else end)
        hl = (act.alert.window_start, act.alert.window_end) if act.alert else None
    return render(request, "feedback/action_detail.html", {
        "act": act, "events": [_label_event(e) for e in act.events.select_related("actor")],
        "evidence": act.evidence.select_related("message").order_by("-message_created_at"),
        "can_assign": act.status in (ActionItem.Status.APPROVED, ActionItem.Status.IN_PROGRESS),
        "allowed": action_service.allowed_transitions(act, request.user),
        "transition_form": forms.TransitionForm(), "assign_form": forms.AssignForm(
            initial={"assignee": act.assignee_id, "due_date": act.due_date}),
        "edit_form": forms.EditProposalForm(initial={"title": act.title, "description": act.description}),
        "trend": chart_bars(series, hl), "trend_rows": series,
        "status_labels": dict(ActionItem.Status.choices),
    })


@login_required
@require_POST
def action_update(request, pk):
    act = get_object_or_404(ActionItem, pk=pk)
    kind = request.POST.get("kind")
    try:
        if kind == "transition":
            form = forms.TransitionForm(request.POST)
            if form.is_valid():
                action_service.transition(act, form.cleaned_data["status"], request.user, form.cleaned_data["note"])
                flash.success(request, "Status updated.")
        elif kind == "assign":
            form = forms.AssignForm(request.POST)
            if form.is_valid():
                action_service.assign(act, request.user, form.cleaned_data["assignee"], form.cleaned_data["due_date"])
                flash.success(request, "Assignment saved.")
        elif kind == "edit":
            form = forms.EditProposalForm(request.POST)
            if form.is_valid():
                action_service.edit_proposal(act, request.user, **form.cleaned_data)
                flash.success(request, "Proposal updated.")
        else:
            flash.error(request, "Unknown update.")
            return redirect("action-detail", pk=pk)
        if not form.is_valid():
            flash.error(request, "Please correct the form: " + "; ".join(
                f"{k}: {' '.join(v)}" for k, v in form.errors.items()))
    except action_service.ActionError as exc:
        flash.error(request, str(exc))
    return redirect("action-detail", pk=pk)
