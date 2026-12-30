"""Action items: proposals (manual / AI), transitions, assignment and edits."""
from __future__ import annotations

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from feedback.ai.client import LLMConfigError
from feedback.models import ActionItem
from feedback.services import actions as action_service

from .. import serializers as s
from ..permissions import CanManage
from ._helpers import _error


class ActionViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                    mixins.UpdateModelMixin, viewsets.GenericViewSet):
    queryset = ActionItem.objects.select_related("issue", "created_by", "assignee", "decided_by")
    filterset_fields = ["status", "origin", "issue", "assignee"]
    ordering_fields = ["created_at", "updated_at", "due_date"]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_serializer_class(self):
        return s.ActionDetailSerializer if self.action == "retrieve" else s.ActionItemSerializer

    def get_permissions(self):
        # check before body validation so non-managers learn nothing about which issues/alerts exist
        if self.action in ("create", "suggest"):
            return [permissions.IsAuthenticated(), CanManage()]
        return super().get_permissions()

    def create(self, request, *args, **kwargs):
        body = s.ActionCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            act = action_service.create_manual(user=request.user, **body.validated_data)
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc))
        except action_service.ActionError as exc:
            return _error(exc)
        return Response(s.ActionDetailSerializer(act).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"])
    def suggest(self, request):
        body = s.ActionSuggestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            act = action_service.suggest_with_ai(user=request.user, issue=body.validated_data["issue"],
                                                 alert=body.validated_data.get("alert"))
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc))
        except LLMConfigError as exc:
            return _error(exc.detail, status.HTTP_503_SERVICE_UNAVAILABLE)
        except action_service.SuggestionError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=status.HTTP_502_BAD_GATEWAY)
        except action_service.ActionError as exc:
            return _error(exc)
        return Response(s.ActionDetailSerializer(act).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        act = self.get_object()
        body = s.ActionUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        try:
            if "status" in d:
                act = action_service.transition(act, d["status"], request.user, d.get("note", ""))
            elif "assignee" in d:
                act = action_service.assign(act, request.user, d["assignee"], d.get("due_date"))
            else:
                act = action_service.edit_proposal(act, request.user, title=d.get("title"),
                                                   description=d.get("description"))
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc))
        except action_service.TransitionError as exc:
            return _error(exc, status.HTTP_409_CONFLICT)
        except action_service.ActionError as exc:
            return _error(exc)
        return Response(s.ActionDetailSerializer(act).data)

    def update(self, request, *args, **kwargs):
        if not kwargs.get("partial"):
            return _error("Use PATCH.", status.HTTP_405_METHOD_NOT_ALLOWED)
        return self.partial_update(request, *args, **kwargs)
