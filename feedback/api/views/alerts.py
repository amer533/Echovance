"""Trend alerts: list/detail, detection and review."""
from __future__ import annotations

from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from feedback.models import IssueAlert
from feedback.services import actions as action_service
from feedback.services import review
from feedback.services.trends import TrendService

from .. import serializers as s
from ..permissions import CanManage, CanRunPipeline
from ._helpers import _error


class AlertViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = IssueAlert.objects.select_related("issue", "reviewed_by")
    filterset_fields = ["status", "rule", "issue", "data_scope", "is_stale"]
    ordering_fields = ["window_end", "current_count", "created_at"]

    def get_serializer_class(self):
        return s.IssueAlertDetailSerializer if self.action == "retrieve" else s.IssueAlertSerializer

    @action(detail=False, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def detect(self, request):
        body = s.DetectSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        svc = TrendService(scope=body.validated_data["scope"])
        if body.validated_data["all_windows"]:
            results = svc.detect_all()
        else:
            end = body.validated_data.get("window_end") or svc.latest_window_end()
            if end is None:
                return _error("No analysed issue mentions yet; run analysis first.")
            results = [svc.detect(end)]
        return Response({"windows": [{
            "window_start": r.current.start, "window_end": r.current.end,
            "sufficient_data": r.sufficient_data, "insufficient_reason": r.insufficient_reason,
            "current_volume": r.current_volume, "baseline_volumes": r.baseline_volumes,
            "alerts_created": [a.pk for a in r.created], "alerts_existing": [a.pk for a in r.existing],
            "alerts_marked_stale": [a.pk for a in r.staled], "scope": r.scope,
        } for r in results]}, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanManage])
    def review(self, request, pk=None):
        body = s.AlertReviewSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            alert = review.review_alert(self.get_object(), request.user, body.validated_data["status"],
                                        body.validated_data["note"])
        except action_service.ActionError as exc:
            return _error(exc)
        return Response(s.IssueAlertSerializer(alert).data)
