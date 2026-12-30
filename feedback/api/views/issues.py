"""Issues in one data scope, weekly trend, mentions and the manager's status decision."""
from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from feedback.models import IssueMention
from feedback.services import review, stats
from feedback.services.trends import SCOPE_SOURCES, TrendService

from .. import serializers as s


class IssueViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin,
                   viewsets.GenericViewSet):
    serializer_class = s.IssueSerializer
    filterset_fields = ["category", "status"]
    ordering_fields = ["mention_count", "last_seen", "key"]
    ordering = ["-mention_count"]
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        # lists hide issues without mentions in the scope; detail/update must still find every issue
        return stats.issues_with_counts(stats.clean_scope(self.request.query_params.get("scope")),
                                        include_empty=self.action != "list")

    def retrieve(self, request, *args, **kwargs):
        scope = stats.clean_scope(request.query_params.get("scope"))
        issue = self.get_object()
        data = self.get_serializer(issue).data
        data["scope"] = scope
        svc = TrendService(scope=scope)
        end = svc.latest_window_end()
        if end is not None:
            start = end - timedelta(days=svc.rules["WINDOW_DAYS"] * 8)
            data["weekly_trend"] = [{"start": w["start"], "end": w["end"], "count": w["count"],
                                     "analysed_volume": w["volume"]} for w in svc.weekly_series(issue, start, end)]
        else:
            data["weekly_trend"] = []
        recent = (IssueMention.objects.filter(issue=issue, is_active=True, source__in=SCOPE_SOURCES[scope])
                  .select_related("message", "issue")[:20])
        data["recent_mentions"] = s.IssueMentionSerializer(recent, many=True).data
        return Response(data)

    def partial_update(self, request, *args, **kwargs):
        body = s.IssueStatusSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        issue = self.get_object()
        try:
            review.set_issue_status(issue, request.user, body.validated_data["status"])
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc))
        return Response(self.get_serializer(self.get_queryset().get(pk=issue.pk)).data)

    @action(detail=True, methods=["get"])
    def mentions(self, request, pk=None):
        issue = self.get_object()
        scope = stats.clean_scope(request.query_params.get("scope"))
        qs = IssueMention.objects.filter(issue=issue, is_active=True, source__in=SCOPE_SOURCES[scope]) \
            .select_related("message", "issue")
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(s.IssueMentionSerializer(page, many=True).data)
