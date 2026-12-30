"""Hybrid grouping review (accept / reject similarity suggestions)."""
from __future__ import annotations

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from feedback.models import GroupingSuggestion
from feedback.services import actions as action_service
from feedback.services import grouping

from .. import serializers as s
from ..permissions import CanRunPipeline
from ._helpers import _error


class GroupingSuggestionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GroupingSuggestion.objects.select_related("current_issue", "suggested_issue", "mention", "reviewed_by")
    serializer_class = s.GroupingSuggestionSerializer
    filterset_fields = ["status", "current_issue", "suggested_issue"]

    def _review(self, fn):
        body = s.ReviewNoteSerializer(data=self.request.data)
        body.is_valid(raise_exception=True)
        try:
            sugg = fn(self.get_object(), self.request.user, body.validated_data["note"])
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc))
        except action_service.ActionError as exc:
            return _error(exc, status.HTTP_409_CONFLICT)
        return Response(s.GroupingSuggestionSerializer(sugg).data)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def accept(self, request, pk=None):
        return self._review(grouping.accept_suggestion)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def reject(self, request, pk=None):
        return self._review(grouping.reject_suggestion)
