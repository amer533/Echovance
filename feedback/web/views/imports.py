"""CSV import pages."""
from __future__ import annotations

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render

from feedback.models import ImportBatch
from feedback.services.imports import import_csv

from .. import forms
from ._helpers import _page


@login_required
def import_list(request):
    form = forms.ImportForm()
    if request.method == "POST":
        if not request.user.has_perm("feedback.run_pipeline"):
            raise PermissionDenied
        form = forms.ImportForm(request.POST, request.FILES)
        if form.is_valid():
            f = form.cleaned_data["file"]
            batch = import_csv(f, f.name, form.cleaned_data["brand_account"], user=request.user,
                               data_classification=form.cleaned_data["data_classification"])
            if batch.status == ImportBatch.Status.FAILED:
                flash.error(request, f"Import failed: {batch.failure_reason}")
            else:
                flash.success(request, f"Imported {batch.accepted_count} new rows "
                                       f"({batch.duplicate_count} duplicates, {batch.rejected_count} rejected).")
            return redirect("import-detail", pk=batch.pk)
    return render(request, "feedback/imports.html", {
        "form": form, "max_upload": settings.CSV_MAX_UPLOAD_BYTES, "max_rows": settings.CSV_MAX_ROWS, "page": _page(request, ImportBatch.objects.select_related("created_by"))})


@login_required
def import_detail(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    return render(request, "feedback/import_detail.html", {"batch": batch})
