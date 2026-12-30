"""CSV import batches."""
from __future__ import annotations

from rest_framework import mixins, permissions, status, viewsets
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from feedback.models import ImportBatch
from feedback.services.imports import import_csv

from .. import serializers as s
from ..permissions import CanRunPipeline


class ImportBatchViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                         viewsets.GenericViewSet):
    queryset = ImportBatch.objects.select_related("created_by")
    serializer_class = s.ImportBatchSerializer
    parser_classes = [MultiPartParser, FormParser]
    filterset_fields = ["status", "source"]

    def get_permissions(self):
        if self.action == "create":
            return [permissions.IsAuthenticated(), CanRunPipeline()]
        return super().get_permissions()

    def create(self, request, *args, **kwargs):
        upload = s.ImportUploadSerializer(data=request.data)
        upload.is_valid(raise_exception=True)
        f = upload.validated_data["file"]
        batch = import_csv(f, f.name, upload.validated_data["brand_account"], user=request.user,
                           data_classification=upload.validated_data["data_classification"])
        code = status.HTTP_400_BAD_REQUEST if batch.status == ImportBatch.Status.FAILED else status.HTTP_201_CREATED
        return Response(s.ImportBatchSerializer(batch).data, status=code)
