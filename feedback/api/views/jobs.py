"""Analysis jobs: create (draft), estimate, authorise / pause / resume / cancel."""
from __future__ import annotations

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from feedback.ai.client import LLMConfigError
from feedback.models import AnalysisJob
from feedback.services import actions as action_service
from feedback.services import jobs

from .. import serializers as s
from ..permissions import CanManage, CanRunPipeline
from ._helpers import _error


class AnalysisJobViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                         viewsets.GenericViewSet):
    queryset = AnalysisJob.objects.select_related("created_by", "authorized_by")
    serializer_class = s.AnalysisJobSerializer
    filterset_fields = ["status", "selection"]

    def get_permissions(self):
        if self.action in ("create", "cancel", "pause"):
            return [permissions.IsAuthenticated(), CanRunPipeline()]
        if self.action in ("authorize", "resume"):
            return [permissions.IsAuthenticated(), CanManage()]
        return super().get_permissions()

    def create(self, request, *args, **kwargs):
        body = s.JobCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            job = jobs.create_job(user=request.user, **body.validated_data)
        except LLMConfigError as exc:
            return _error(exc.detail, status.HTTP_503_SERVICE_UNAVAILABLE)
        except action_service.ActionError as exc:
            return _error(exc)
        return Response(s.AnalysisJobSerializer(job).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def estimate(self, request, pk=None):
        job = self.get_object()
        est = jobs.estimate(job.provider, job.max_requests)
        est["cost_usd"] = None if est["cost_usd"] is None else str(est["cost_usd"])
        return Response(est)

    def _transition(self, fn):
        try:
            job = fn(self.get_object(), self.request.user)
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc))
        except action_service.ActionError as exc:
            return _error(exc, status.HTTP_409_CONFLICT)
        return Response(s.AnalysisJobSerializer(job).data)

    @action(detail=True, methods=["post"])
    def authorize(self, request, pk=None):
        return self._transition(jobs.authorize)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._transition(jobs.cancel)

    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        return self._transition(jobs.pause)

    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        return self._transition(jobs.resume)
