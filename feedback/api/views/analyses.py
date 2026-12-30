"""Analysis runs and the bounded synchronous run endpoint."""
from __future__ import annotations

from django.conf import settings
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from feedback.ai.client import LLMConfigError
from feedback.models import AnalysisRun
from feedback.services.analysis import AnalysisService

from .. import serializers as s
from ..permissions import CanRunPipeline
from ._helpers import _error


class AnalysisRunViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AnalysisRun.objects.all()
    serializer_class = s.AnalysisRunSerializer

    @action(detail=False, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def run(self, request):
        body = s.RunAnalysisSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        cap = settings.ANALYSIS_MAX_BATCH_PER_REQUEST
        limit = body.validated_data["limit"]
        if limit > cap:
            return _error(f"limit may not exceed {cap} per request; use `manage.py run_analysis` for bulk runs.")
        try:
            service = AnalysisService()
        except LLMConfigError as exc:
            return _error(exc.detail, status.HTTP_503_SERVICE_UNAVAILABLE)
        if not service.client.is_mock:  # real provider: no bulk analysis through the API
            limit = min(limit, settings.LLM["REAL_MAX_PER_REQUEST"])
        run = service.run(limit=limit, message_ids=body.validated_data.get("message_ids"), user=request.user,
                          retry_failed=body.validated_data["retry_failed"])
        return Response(s.AnalysisRunSerializer(run).data, status=status.HTTP_201_CREATED)
