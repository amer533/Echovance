"""Dashboard page."""
from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from feedback.models import ActionItem, IssueAlert
from feedback.services import stats

from ._helpers import chart_bars


@login_required
def dashboard(request):
    scope = stats.clean_scope(request.GET.get("scope"))
    o = stats.overview(scope)
    trend = stats.overall_weekly_trend(scope=scope)
    peak_cat = max((c["count"] for c in o["categories"]), default=0)
    for c in o["categories"]:
        c["pct"] = c["count"] / peak_cat * 100 if peak_cat else 0
    return render(request, "feedback/dashboard.html", {
        "o": o, "trend": chart_bars(trend), "trend_rows": trend,
        "scope": scope,
        "open_alerts": IssueAlert.objects.filter(status=IssueAlert.Status.OPEN, data_scope=scope, is_stale=False)
                                         .select_related("issue")[:6],
        "proposed_actions": ActionItem.objects.filter(status=ActionItem.Status.PROPOSED).select_related("issue")[:6],
        "my_actions": (ActionItem.objects.filter(assignee=request.user, status__in=["approved", "in_progress"])
                       .select_related("issue")[:6]),
        "action_rows": [(v, label, o["actions"][v]) for v, label in ActionItem.Status.choices],
    })
