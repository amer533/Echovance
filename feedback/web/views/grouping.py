"""Hybrid grouping review (accept / reject similarity suggestions)."""
from __future__ import annotations

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from feedback.models import GroupingSuggestion, IssueMention
from feedback.services import actions as action_service
from feedback.services import grouping

from ._helpers import _page


@login_required
def grouping_review(request):
    st = request.GET.get("status", "pending")
    qs = GroupingSuggestion.objects.select_related("current_issue", "suggested_issue", "mention", "mention__message",
                                                   "reviewed_by")
    if st in GroupingSuggestion.Status.values:
        qs = qs.filter(status=st)
    page = _page(request, qs)
    nearest_ids = {i for sgg in page for i in sgg.nearest_mentions}
    nearest = IssueMention.objects.in_bulk(list(nearest_ids))
    for sgg in page:
        sgg.nearest = [nearest[i] for i in sgg.nearest_mentions if i in nearest]
    return render(request, "feedback/grouping.html", {"page": page, "status": st,
                                                       "statuses": GroupingSuggestion.Status.choices,
                                                       "method": settings.GROUPING["SIMILARITY"]})


@login_required
@require_POST
def grouping_decide(request, pk):
    sugg = get_object_or_404(GroupingSuggestion, pk=pk)
    fn = grouping.accept_suggestion if request.POST.get("decision") == "accept" else grouping.reject_suggestion
    try:
        fn(sugg, request.user, request.POST.get("note", ""))
        flash.success(request, "Grouping decision recorded.")
    except action_service.ActionError as exc:
        flash.error(request, str(exc))
    return redirect("grouping")
