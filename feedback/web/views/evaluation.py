"""Blind labelling of the held-out evaluation sample and manager adjudication (no model output is ever shown)."""
from __future__ import annotations

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from feedback import taxonomy
from feedback.models import CustomerMessage, EvaluationLabel
from feedback.services import evaluation
from feedback.services.splits import SplitError

from .. import forms


def _form_errors(form) -> str:
    return "Please correct the form: " + "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items())


@login_required
def label_next(request):
    if not evaluation.can_label(request.user):
        raise PermissionDenied
    if request.method == "POST":
        message_id = request.POST.get("message", "")
        if not message_id.isdigit():
            raise Http404("Unknown message.")
        msg = get_object_or_404(CustomerMessage, pk=int(message_id))
        form = forms.LabelForm(request.POST)
        if form.is_valid():
            try:
                evaluation.save_label(request.user, msg, form.cleaned_data["message_type"],
                                      form.cleaned_data["issue_keys"], form.cleaned_data["notes"])
                flash.success(request, "Label saved.")
            except ValueError as exc:
                flash.error(request, str(exc))
        else:
            flash.error(request, _form_errors(form))
        return redirect("label")
    try:
        msg = evaluation.next_for_labelling(request.user)
        total = len(evaluation.eval_sample_ids())
    except SplitError as exc:
        flash.error(request, str(exc))
        msg, total = None, 0
    mine = request.user and evaluation.EvaluationLabel.objects.filter(annotator=request.user, role="annotator").count()
    return render(request, "feedback/label.html", {"msg": msg, "form": forms.LabelForm(), "total": total,
                                                    "mine": mine, "taxonomy": taxonomy.CATEGORIES,
                                                    "can_adjudicate": evaluation.can_adjudicate(request.user)})


@login_required
def adjudicate(request):
    """Managers resolve disagreeing independent labels. Shows the message and the HUMAN labels only."""
    if not evaluation.can_adjudicate(request.user):
        raise PermissionDenied
    if request.method == "POST":
        message_id = request.POST.get("message", "")
        if not message_id.isdigit():
            raise Http404("Unknown message.")
        msg = get_object_or_404(CustomerMessage, pk=int(message_id))
        form = forms.LabelForm(request.POST)
        if form.is_valid():
            try:
                evaluation.save_label(request.user, msg, form.cleaned_data["message_type"],
                                      form.cleaned_data["issue_keys"], form.cleaned_data["notes"],
                                      role="adjudicator")
                flash.success(request, "Adjudication saved. The independent labels are kept unchanged.")
            except ValueError as exc:
                flash.error(request, str(exc))
        else:
            flash.error(request, _form_errors(form))
        return redirect("adjudicate")
    try:
        queue = evaluation.adjudication_queue()
    except SplitError as exc:
        flash.error(request, str(exc))
        queue = []
    msg = queue[0] if queue else None
    labels = []
    if msg is not None:
        # Annotators are shown as "Annotator 1, 2, ..." so the decision is about the labels, not the people.
        anns = EvaluationLabel.objects.filter(message=msg, role="annotator").order_by("created_at", "pk")
        labels = [{"n": i, "message_type": x.message_type, "issue_keys": x.issue_keys, "notes": x.notes}
                  for i, x in enumerate(anns, start=1)]
    return render(request, "feedback/adjudicate.html", {"msg": msg, "labels": labels, "remaining": len(queue),
                                                         "form": forms.LabelForm(), "taxonomy": taxonomy.CATEGORIES})
