"""Trend alerts: list, detection, detail and review."""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required, permission_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from feedback.models import IssueAlert
from feedback.services import actions as action_service
from feedback.services import review
from feedback.services.trends import TrendService

from .. import forms
from ._helpers import _page, chart_bars


@login_required
def alert_list(request):
    scope = request.GET.get("scope", "real")
    if scope not in IssueAlert.Scope.values:
        scope = "real"
    qs = IssueAlert.objects.select_related("issue", "reviewed_by").filter(data_scope=scope)
    st = request.GET.get("status", "open")
    if st in IssueAlert.Status.values:
        qs = qs.filter(status=st)
    if request.GET.get("stale") != "1":
        qs = qs.filter(is_stale=False)
    svc = TrendService(scope="demo" if scope == "demo" else "real")
    return render(request, "feedback/alerts.html", {
        "page": _page(request, qs), "status": st, "statuses": IssueAlert.Status.choices, "scope": scope,
        "show_stale": request.GET.get("stale") == "1", "scopes": IssueAlert.Scope.choices,
        "detect_form": forms.DetectForm(initial={"scope": "demo" if scope == "demo" else "real"}),
        "rules": svc.rules, "latest_end": svc.latest_window_end(),
        "query": f"scope={scope}&status={st}" + ("&stale=1" if request.GET.get("stale") == "1" else "")})


@login_required
@permission_required("feedback.run_pipeline", raise_exception=True)
@require_POST
def detect_alerts(request):
    form = forms.DetectForm(request.POST)
    if not form.is_valid():
        flash.error(request, "Invalid date.")
        return redirect("alerts")
    svc = TrendService(scope=form.cleaned_data["scope"])
    if form.cleaned_data["all_windows"]:
        results = svc.detect_all()
    else:
        end = form.cleaned_data["window_end"] or svc.latest_window_end()
        if end is None:
            flash.error(request, "No analysed issue mentions yet — run analysis first.")
            return redirect("alerts")
        results = [svc.detect(end)]
    created = sum(len(r.created) for r in results)
    existing = sum(len(r.existing) for r in results)
    staled = sum(len(r.staled) for r in results)
    insufficient = [r.current.label() for r in results if not r.sufficient_data]
    msg = (f"[{svc.scope} data] Evaluated {len(results)} window(s): {created} new alert(s), {existing} already "
           f"existed, {staled} marked stale.")
    if insufficient:
        msg += f" Insufficient data for: {', '.join(insufficient)}."
    flash.info(request, msg)
    return redirect(f"{reverse('alerts')}?scope={svc.scope}")


@login_required
def alert_detail(request, pk):
    alert = get_object_or_404(IssueAlert.objects.select_related("issue", "reviewed_by", "superseded_by"), pk=pk)
    svc = TrendService(scope="demo" if alert.data_scope == "demo" else "real")
    days = timedelta(days=svc.rules["WINDOW_DAYS"])
    end = max(alert.window_end, svc.latest_window_end() or alert.window_end)
    series = svc.weekly_series(alert.issue, alert.baseline_start, min(end, alert.window_end + 3 * days))
    return render(request, "feedback/alert_detail.html", {
        "alert": alert, "evidence": alert.evidence.select_related("message").order_by("-message_created_at"),
        "trend": chart_bars(series, (alert.window_start, alert.window_end)), "trend_rows": series,
        "review_form": forms.AlertReviewForm(), "actions": alert.actions.all()})


@login_required
@require_POST
def alert_review(request, pk):
    alert = get_object_or_404(IssueAlert, pk=pk)
    form = forms.AlertReviewForm(request.POST)
    if form.is_valid():
        try:
            review.review_alert(alert, request.user, form.cleaned_data["status"], form.cleaned_data["note"])
            flash.success(request, "Alert review recorded.")
        except action_service.ActionError as exc:
            flash.error(request, str(exc))
    return redirect("alert-detail", pk=pk)
