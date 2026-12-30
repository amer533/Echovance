"""Customer messages (filters, detail with analyses) and human corrections."""
from __future__ import annotations

import django_filters
from django.db.models import Prefetch
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from feedback.models import CustomerMessage, MessageAnalysis
from feedback.services import actions as action_service
from feedback.services import acceptance, corrections

from .. import serializers as s
from ..permissions import CanRunPipeline
from ._helpers import _error


class MessageFilter(django_filters.FilterSet):
    created_after = django_filters.IsoDateTimeFilter(field_name="created_at", lookup_expr="gte")
    created_before = django_filters.IsoDateTimeFilter(field_name="created_at", lookup_expr="lt")
    issue = django_filters.NumberFilter(method="filter_issue")
    q = django_filters.CharFilter(field_name="text", lookup_expr="icontains")

    class Meta:
        model = CustomerMessage
        fields = ["author_role", "analysis_status", "is_thread_root", "import_batch"]

    def filter_issue(self, qs, name, value):
        return qs.filter(mentions__issue_id=value, mentions__is_active=True).distinct()


class MessageViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = CustomerMessage.objects.all()
    filterset_class = MessageFilter
    ordering_fields = ["created_at", "source_message_id"]

    def get_serializer_class(self):
        return s.CustomerMessageDetailSerializer if self.action == "retrieve" else s.CustomerMessageSerializer

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def correct(self, request, pk=None):
        body = s.CorrectionSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        try:
            corrections.correct_analysis(self.get_object(), request.user, message_type=d["message_type"],
                                         aspects=[dict(a) for a in d["aspects"]], note=d["note"])
        except action_service.ActionError as exc:
            return _error(exc)
        msg = self.get_queryset().get(pk=pk)
        return Response(s.CustomerMessageDetailSerializer(msg).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="close-review",
            permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def close_review(self, request, pk=None):
        """Resolve the message-level review reasons of the current policy-tracked analysis (reason required)."""
        body = s.ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        current = MessageAnalysis.objects.filter(message=self.get_object(), is_current=True).first()
        if current is None:
            return _error("This message has no current analysis.")
        try:
            acceptance.close_review(current, request.user, body.validated_data["reason"])
        except action_service.ActionError as exc:
            return _error(exc)
        return Response(s.CustomerMessageDetailSerializer(self.get_queryset().get(pk=pk)).data)

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action in ("retrieve", "close_review", "correct"):
            qs = qs.prefetch_related(Prefetch("analyses", MessageAnalysis.objects.prefetch_related(
                "mentions__issue", "observations")))
        return qs
