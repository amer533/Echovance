"""extract-v5 review: observations (per-observation decisions), extraction configurations, problem clusters and
trend-v2 detection runs. Views only translate HTTP <-> services (acceptance, clusters, trends_v2)."""
from __future__ import annotations

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from feedback.models import ExtractionConfig, ExtractionObservation, ProblemCluster, TrendDetectionRun
from feedback.services import acceptance, clusters, trends_v2
from feedback.services import actions as action_service

from .. import serializers as s
from ..permissions import CanManage, CanRunPipeline
from ._helpers import _error


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs), None
    except DjangoPermissionDenied as exc:
        raise PermissionDenied(str(exc))
    except (action_service.ActionError, trends_v2.CohortError) as exc:
        return None, _error(exc)


class ExtractionConfigViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ExtractionConfig.objects.all()
    serializer_class = s.ExtractionConfigSerializer
    filterset_fields = ["prompt_version", "validator_version", "provider"]


class ObservationViewSet(viewsets.ReadOnlyModelViewSet):
    """Observations of policy-tracked analyses. ?decision=pending&mapping=taxonomy_gap filters the review queue."""
    queryset = ExtractionObservation.objects.select_related("issue", "decided_by", "message")
    filterset_fields = ["decision", "auto_decision", "mapping", "analysis", "message", "decision_source"]
    ordering_fields = ["created_at", "message__created_at"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("current", "1") == "1":
            qs = qs.filter(analysis__is_current=True)
        return qs

    def get_serializer_class(self):
        return s.ObservationDetailSerializer if self.action == "retrieve" else s.ObservationSerializer

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def decide(self, request, pk=None):
        body = s.ObservationDecideSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        obs, err = _call(acceptance.decide, self.get_object(), request.user, d["decision"], d["reason"],
                         issue_key=d["issue_key"], evidence=d["evidence"])
        return err or Response(s.ObservationDetailSerializer(ExtractionObservation.objects.get(pk=obs.pk)).data)

    @action(detail=True, methods=["get"])
    def suggestions(self, request, pk=None):
        return Response(clusters.suggest_for_observation(self.get_object()))


class ProblemClusterViewSet(viewsets.ReadOnlyModelViewSet):
    """Operational problem groups. Reading is open to every signed-in user; every change is manager-only."""
    queryset = ProblemCluster.objects.select_related("issue", "created_by", "accepted_by")
    filterset_fields = ["issue", "state"]

    def get_serializer_class(self):
        return s.ProblemClusterDetailSerializer if self.action == "retrieve" else s.ProblemClusterSerializer

    def _detail(self, cluster, code=status.HTTP_200_OK):
        return Response(s.ProblemClusterDetailSerializer(ProblemCluster.objects.get(pk=cluster.pk)).data, status=code)

    def create(self, request):
        if not (request.user.is_authenticated and request.user.has_perm("feedback.manage_actions")):
            raise PermissionDenied("Only managers can create problem groups.")
        body = s.ClusterCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        c, err = _call(clusters.create_cluster, request.user, issue=d["issue"], title=d["title"],
                       description=d["description"], accept=d["accept"], from_observation=d["observation"],
                       note=d["note"])
        return err or self._detail(c, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanManage])
    def accept(self, request, pk=None):
        body = s.ReviewNoteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        c, err = _call(clusters.accept_cluster, self.get_object(), request.user, body.validated_data["note"])
        return err or self._detail(c)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanManage])
    def assign(self, request, pk=None):
        body = s.ClusterAssignSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        cluster = self.get_object()
        _, err = _call(clusters.assign, cluster, request.user, observation=d["observation"], mention=d["mention"],
                       score=d["score"], note=d["note"])
        return err or self._detail(cluster)

    @action(detail=True, methods=["post"], url_path="remove-member",
            permission_classes=[permissions.IsAuthenticated, CanManage])
    def remove_member(self, request, pk=None):
        body = s.ClusterRemoveSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        cluster = self.get_object()
        if body.validated_data["membership"].cluster_id != cluster.pk:
            return _error("That membership belongs to another cluster.")
        _, err = _call(clusters.remove, body.validated_data["membership"], request.user,
                       body.validated_data["reason"])
        return err or self._detail(cluster)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanManage])
    def merge(self, request, pk=None):
        body = s.ClusterMergeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        c, err = _call(clusters.merge, self.get_object(), body.validated_data["target"], request.user,
                       body.validated_data["reason"])
        return err or self._detail(c)

    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanManage])
    def retire(self, request, pk=None):
        body = s.ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        c, err = _call(clusters.retire, self.get_object(), request.user, body.validated_data["reason"])
        return err or self._detail(c)

    @action(detail=False, methods=["get"])
    def discovery(self, request):
        """Unassigned accepted and taxonomy-gap observations, each with inspectable lexical candidates."""
        page = self.paginate_queryset(clusters.discovery_queue())
        rows = [{"observation": s.ObservationSerializer(o).data, "suggestions": clusters.suggest_for_observation(o)}
                for o in page]
        return self.get_paginated_response(rows)


class TrendRunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    queryset = TrendDetectionRun.objects.select_related("extraction_config").prefetch_related("alerts")
    serializer_class = s.TrendRunSerializer
    filterset_fields = ["rule_version", "data_scope", "extraction_config", "cohort_key", "is_stale"]

    @action(detail=False, methods=["post"], permission_classes=[permissions.IsAuthenticated, CanRunPipeline])
    def detect(self, request):
        """trend-v2: the configuration is required; the cohort and window are explicit (defaults: all, latest)."""
        body = s.TrendRunDetectSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        cohort, err = _call(trends_v2.cohort_by_name, d["cohort"])
        if err:
            return err
        svc = trends_v2.TrendServiceV2(d["extraction_config"], cohort, d["scope"])
        end = d.get("window_end") or svc.latest_window_end()
        if end is None:
            return _error("No eligible analyses of this configuration in the cohort yet.")
        res = svc.detect(end, user=request.user)
        return Response({**s.TrendRunSerializer(res.run).data,
                         "alerts_created": [a.pk for a in res.created], "alerts_existing": [a.pk for a in res.existing],
                         "alerts_marked_stale": [a.pk for a in res.staled],
                         "coverage_definitions": trends_v2.COVERAGE_DEFINITIONS}, status=status.HTTP_201_CREATED)
