"""Analysis jobs: create (draft), detail, authorise / pause / resume / cancel."""
from __future__ import annotations

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from feedback.ai.client import LLMConfigError
from feedback.models import AnalysisJob
from feedback.services import actions as action_service
from feedback.services import jobs, llm_budget, stats

from .. import forms
from ._helpers import _page


@login_required
def job_list(request):
    form = forms.JobForm()
    if request.method == "POST":
        if not request.user.has_perm("feedback.run_pipeline"):
            raise PermissionDenied
        form = forms.JobForm(request.POST)
        if form.is_valid():
            try:
                job = jobs.create_job(user=request.user, selection=form.cleaned_data["selection"],
                                      max_messages=form.cleaned_data["max_messages"],
                                      message_ids=form.parsed_message_ids(),
                                      max_requests=form.cleaned_data.get("max_requests"),
                                      max_cost_usd=form.cleaned_data.get("max_cost_usd"))
                flash.success(request, f"Job #{job.pk} created as a draft. A manager must authorise it before it runs.")
                return redirect("job-detail", pk=job.pk)
            except LLMConfigError as exc:
                flash.error(request, f"LLM is not configured: {exc.detail}")
            except action_service.ActionError as exc:
                flash.error(request, str(exc))
    provider = settings.LLM["PROVIDER"]
    return render(request, "feedback/jobs.html", {
        "form": form, "page": _page(request, AnalysisJob.objects.select_related("created_by", "authorized_by")),
        "budget": llm_budget.status(), "per_message": jobs.per_message_estimate(provider),
        "provenance": stats.provenance()})


@login_required
def job_detail(request, pk):
    job = get_object_or_404(AnalysisJob.objects.select_related("created_by", "authorized_by"), pk=pk)
    return render(request, "feedback/job_detail.html", {
        "job": job, "estimate": jobs.estimate(job.provider, job.max_requests), "budget": llm_budget.status(),
        "requests": job.requests.order_by("-created_at")[:25],
        "auto_refresh": job.status in ("authorized", "running")})


@login_required
@require_POST
def job_update(request, pk):
    job = get_object_or_404(AnalysisJob, pk=pk)
    ops = {"authorize": jobs.authorize, "cancel": jobs.cancel, "pause": jobs.pause, "resume": jobs.resume}
    op = ops.get(request.POST.get("op"))
    if op is None:
        flash.error(request, "Unknown operation.")
    else:
        try:
            op(job, request.user)
            flash.success(request, f"Job #{job.pk}: {request.POST['op']} done.")
        except action_service.ActionError as exc:
            flash.error(request, str(exc))
    return redirect("job-detail", pk=pk)
