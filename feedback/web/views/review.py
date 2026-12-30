"""extract-v5 review pages: observation queue and decisions, message review closure, problem clusters and the
discovery queue, trend-v2 detection runs. Every rule lives in services (acceptance, clusters, trends_v2)."""
from __future__ import annotations

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from feedback import decision_guide, taxonomy
from feedback.models import (ClusterMembership, ExtractionConfig, ExtractionObservation, Issue, IssueMention,
                             MessageAnalysis, ProblemCluster, TrendDetectionRun)
from feedback.services import acceptance, clusters, trends_v2
from feedback.services import actions as action_service

from ._helpers import _page

ISSUE_KEYS = [taxonomy.issue_key(c, s) for c, d in taxonomy.CATEGORIES.items() for s in d["subtypes"]]


def _back(request, default_name: str, **kwargs):
    """Redirect to a same-site `next` path when given (never to another host), else to the named page."""
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
        return redirect(nxt)
    return redirect(default_name, **kwargs)


# ------------------------------------------------------------------ observations
@login_required
def observation_queue(request):
    mapping = request.GET.get("mapping", "")
    decision = request.GET.get("decision", "pending")
    qs = ExtractionObservation.objects.filter(analysis__is_current=True).select_related("message", "issue",
                                                                                         "analysis")
    if decision in ExtractionObservation.Decision.values:
        qs = qs.filter(decision=decision)
    if mapping in ExtractionObservation.Mapping.values:
        qs = qs.filter(mapping=mapping)
    return render(request, "feedback/observation_queue.html", {
        "page": _page(request, qs.order_by("-message__created_at", "index")), "mapping": mapping,
        "decision": decision, "mappings": ExtractionObservation.Mapping.choices,
        "decisions": ExtractionObservation.Decision.choices, "issue_keys": ISSUE_KEYS,
        "guide": decision_guide.RULES, "guide_version": decision_guide.GUIDE_VERSION,
        "query": f"decision={decision}&mapping={mapping}"})


@login_required
@require_POST
def observation_decide(request, pk):
    o = get_object_or_404(ExtractionObservation, pk=pk)
    try:
        acceptance.decide(o, request.user, request.POST.get("decision", ""), request.POST.get("reason", ""),
                          issue_key=request.POST.get("issue_key", ""), evidence=request.POST.get("evidence", ""))
        flash.success(request, "Decision recorded with your reason; the change is kept in the observation's history.")
    except PermissionDenied as exc:
        flash.error(request, str(exc))
    except action_service.ActionError as exc:
        flash.error(request, str(exc))
    return _back(request, "message-detail", pk=o.message_id)


@login_required
@require_POST
def message_close_review(request, pk):
    a = get_object_or_404(MessageAnalysis, message_id=pk, is_current=True)
    try:
        acceptance.close_review(a, request.user, request.POST.get("reason", ""))
        flash.success(request, "Message review closed with your reason.")
    except (PermissionDenied, action_service.ActionError) as exc:
        flash.error(request, str(exc))
    return redirect("message-detail", pk=pk)


# ------------------------------------------------------------------ clusters
@login_required
def cluster_list(request):
    issue = None
    if request.GET.get("issue", "").isdigit():
        issue = Issue.objects.filter(pk=int(request.GET["issue"])).first()
    return render(request, "feedback/clusters.html", {
        "rows": clusters.cluster_rows(issue), "issue": issue, "policy": clusters.SUGGESTION_POLICY,
        "revision": clusters.grouping_revision(),
        "retired": ProblemCluster.objects.filter(state__in=["merged", "retired"]).select_related("issue")[:50]})


@login_required
def cluster_detail(request, pk):
    c = get_object_or_404(ProblemCluster.objects.select_related("issue", "merged_into"), pk=pk)
    members = c.memberships.select_related("observation__message", "mention__message", "assigned_by", "ended_by")
    row = next((r for r in clusters.cluster_rows(c.issue) if r["cluster"].pk == c.pk), None)
    return render(request, "feedback/cluster_detail.html", {
        "c": c, "members": members, "events": c.events.select_related("actor"), "row": row,
        "targets": ProblemCluster.objects.filter(issue=c.issue, state__in=["candidate", "accepted"]).exclude(pk=c.pk),
        "unassigned": clusters.unassigned_counts(c.issue)})


@login_required
def discovery(request):
    page = _page(request, clusters.discovery_queue(), 15)
    rows = [{"o": o, "s": clusters.suggest_for_observation(o)} for o in page]
    return render(request, "feedback/discovery.html", {"page": page, "rows": rows, "policy": clusters.SUGGESTION_POLICY,
                                                       "min_score": clusters.MIN_SCORE})


@login_required
@require_POST
def cluster_create(request):
    try:
        o = None
        if request.POST.get("observation", "").isdigit():
            o = get_object_or_404(ExtractionObservation, pk=int(request.POST["observation"]))
        issue = get_object_or_404(Issue, key=request.POST.get("issue_key", "")) if request.POST.get("issue_key") \
            else (clusters.bucket_for(o) if o else None)
        if issue is None:
            raise action_service.ActionError("Choose the taxonomy bucket of the new cluster.")
        c = clusters.create_cluster(request.user, issue=issue, title=request.POST.get("title", ""),
                                    description=request.POST.get("description", ""), from_observation=o,
                                    note=request.POST.get("note", ""))
        flash.success(request, f"Candidate cluster {c.code} created; it is not counted until a manager accepts it.")
        return redirect("cluster-detail", pk=c.pk)
    except (PermissionDenied, action_service.ActionError) as exc:
        flash.error(request, str(exc))
    return redirect("cluster-discovery")


@login_required
@require_POST
def cluster_change(request, pk):
    c = get_object_or_404(ProblemCluster, pk=pk)
    op, user, post = request.POST.get("op"), request.user, request.POST
    try:
        if op == "accept":
            clusters.accept_cluster(c, user, post.get("note", ""))
        elif op == "assign":
            o = get_object_or_404(ExtractionObservation, pk=post.get("observation")) if post.get("observation") \
                else None
            m = get_object_or_404(IssueMention, pk=post.get("mention")) if post.get("mention") else None
            score = float(post["score"]) if post.get("score") else None
            clusters.assign(c, user, observation=o, mention=m, score=score, note=post.get("note", ""))
        elif op == "remove":
            clusters.remove(get_object_or_404(ClusterMembership, pk=post.get("membership"), cluster=c), user,
                            post.get("reason", ""))
        elif op == "merge":
            clusters.merge(c, get_object_or_404(ProblemCluster, pk=post.get("target")), user, post.get("reason", ""))
        elif op == "retire":
            clusters.retire(c, user, post.get("reason", ""))
        else:
            raise action_service.ActionError("Unknown cluster operation.")
        flash.success(request, "Grouping decision recorded (audited; trend snapshots of an older grouping revision "
                               "are marked stale).")
    except (PermissionDenied, action_service.ActionError, ValueError) as exc:
        flash.error(request, str(exc))
    return _back(request, "cluster-detail", pk=c.pk)


# ------------------------------------------------------------------ trend-v2 runs
@login_required
def trend_runs(request):
    return render(request, "feedback/trend_runs.html", {
        "page": _page(request, TrendDetectionRun.objects.select_related("extraction_config")),
        "configs": ExtractionConfig.objects.all(), "cohorts": trends_v2.available_cohorts(),
        "rule_version": trends_v2.RULE_VERSION})


@login_required
def trend_run_detail(request, pk):
    run = get_object_or_404(TrendDetectionRun.objects.select_related("extraction_config"), pk=pk)
    return render(request, "feedback/trend_run_detail.html", {
        "run": run, "alerts": run.alerts.select_related("issue"), "definitions": trends_v2.COVERAGE_DEFINITIONS})


@login_required
@require_POST
def trend_run_detect(request):
    if not request.user.has_perm("feedback.run_pipeline"):
        raise PermissionDenied
    config = get_object_or_404(ExtractionConfig, config_hash=request.POST.get("extraction_config", ""))
    try:
        cohort = trends_v2.cohort_by_name(request.POST.get("cohort", ""))
        scope = request.POST.get("scope", "real")
        svc = trends_v2.TrendServiceV2(config, cohort, scope if scope in ("real", "demo") else "real")
        end = svc.latest_window_end()
        if end is None:
            flash.error(request, "No usable analyses of this configuration in the cohort yet.")
            return redirect("trend-runs")
        res = svc.detect(end, user=request.user)
    except trends_v2.CohortError as exc:
        flash.error(request, str(exc))
        return redirect("trend-runs")
    flash.success(request, f"Trend run #{res.run.pk}: {len(res.created)} new alert(s)"
                           + ("" if res.sufficient_data else f" — {res.insufficient_reason}"))
    return redirect("trend-run-detail", pk=res.run.pk)
