"""Issue list/detail and the manager's issue status decision."""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from feedback import taxonomy
from feedback.models import GroupingSuggestion, Issue, IssueMention
from feedback.services import review, stats
from feedback.services.trends import SCOPE_SOURCES, TrendService

from .. import forms
from ._helpers import _page, chart_bars


@login_required
def issue_list(request):
    scope = stats.clean_scope(request.GET.get("scope"))
    qs = stats.issues_with_counts(scope)
    cat = request.GET.get("category")
    if cat in taxonomy.CATEGORIES:
        qs = qs.filter(category=cat)
    sort = request.GET.get("sort", "-mention_count")
    if sort not in ("-mention_count", "-last_seen", "key", "-open_alerts"):
        sort = "-mention_count"
    return render(request, "feedback/issues.html", {
        "issues": qs.order_by(sort, "key"), "categories": taxonomy.CATEGORIES, "category": cat, "sort": sort,
        "scope": scope})


@login_required
def issue_detail(request, pk):
    scope = stats.clean_scope(request.GET.get("scope"))
    issue = get_object_or_404(stats.issues_with_counts(scope, include_empty=True), pk=pk)
    svc = TrendService(scope=scope)
    end = svc.latest_window_end()
    series = []
    if end:
        series = svc.weekly_series(issue, end - timedelta(days=svc.rules["WINDOW_DAYS"] * 8), end)
    mentions = (IssueMention.objects.filter(issue=issue, is_active=True, source__in=SCOPE_SOURCES[scope])
                .select_related("message", "analysis").order_by("-message_created_at"))
    return render(request, "feedback/issue_detail.html", {
        "issue": issue, "trend": chart_bars(series), "trend_rows": series,
        "page": _page(request, mentions, 15),
        "alerts": issue.alerts.order_by("-window_end", "-revision")[:10], "scope": scope,
        "suggestions": GroupingSuggestion.objects.filter(status="pending").filter(
            models_q_current_or_suggested(issue)).select_related("current_issue", "suggested_issue", "mention")[:10],
        "actions": issue.actions.select_related("assignee")[:10],
        "status_form": forms.IssueStatusForm(initial={"status": issue.status}),
        "action_form": forms.ActionCreateForm(),
    })


@login_required
@require_POST
def issue_status(request, pk):
    issue = get_object_or_404(Issue, pk=pk)
    form = forms.IssueStatusForm(request.POST)
    if form.is_valid():
        review.set_issue_status(issue, request.user, form.cleaned_data["status"])
        flash.success(request, "Issue status updated. (This is a manager decision; it is not inferred from actions.)")
    return redirect("issue-detail", pk=pk)


def models_q_current_or_suggested(issue):
    return Q(current_issue=issue) | Q(suggested_issue=issue)
