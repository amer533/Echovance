from django.conf import settings
from django.db import models

from .analysis import ExtractionConfig


class TrendDetectionRun(models.Model):
    """Immutable snapshot of one trend-v2 detection: explicit extraction configuration, cohort, grouping revision,
    windows, per-window coverage and the counts behind every alert. When reviewed decisions, re-analysis or grouping
    change its inputs it is marked stale (never rewritten); a new run creates a new snapshot."""

    rule_version = models.CharField(max_length=32)
    data_scope = models.CharField(max_length=16)
    extraction_config = models.ForeignKey(ExtractionConfig, on_delete=models.PROTECT, related_name="trend_runs")
    cohort_key = models.CharField(max_length=120, help_text="'all' or 'temporal:<name>:<id-set sha256 prefix>'")
    cohort_definition = models.JSONField(default=dict)
    grouping_revision = models.PositiveIntegerField(help_text="Highest ClusterEvent id when the run was made")
    window_start = models.DateTimeField()
    window_end = models.DateTimeField()
    baseline_start = models.DateTimeField()
    baseline_end = models.DateTimeField()
    sufficient_data = models.BooleanField()
    insufficient_reason = models.CharField(max_length=500, blank=True)
    coverage = models.JSONField(default=list, help_text="Per window: received/attempted/usable/eligible/... counts")
    issue_counts = models.JSONField(default=list, help_text="Per issue: current and baseline counts, rule, reasons")
    cluster_counts = models.JSONField(default=list, help_text="Accepted clusters: distinct roots per window")
    thresholds = models.JSONField(default=dict)
    input_fingerprint = models.CharField(max_length=64)
    is_stale = models.BooleanField(default=False, db_index=True)
    stale_reason = models.CharField(max_length=300, blank=True)
    stale_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Trend run #{self.pk} {self.rule_version} {self.window_start:%Y-%m-%d}"
