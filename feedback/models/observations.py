from django.conf import settings
from django.db import models

from .analysis import MessageAnalysis
from .issues import Issue, IssueMention
from .messages import CustomerMessage


class ExtractionObservation(models.Model):
    """One problem/request observation of a policy-tracked analysis (extract-v5 and later), with its decision.

    category/subtype/evidence are what the MODEL proposed (kept unchanged). `auto_decision` is the automatic
    acceptance-policy outcome and never changes; `decision` is the current one (a reviewer may change it, every
    change is logged in ObservationDecision). `mapping` is the model's proposal and is never rewritten; the effective
    reviewed result is `decision` + `issue`. A counted IssueMention exists only while at least one accepted
    observation supports it and is created/deactivated exclusively by feedback.services.acceptance. Several
    independent accepted observations of one message in the same bucket share that bucket's single mention, so the
    root still counts once per bucket while each observation can join its own problem group. "Accepted" automatically means "passed the
    configured automatic policy", not human-verified and not proven semantically correct.
    """

    class Decision(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        PENDING = "pending", "Pending review"
        REJECTED = "rejected", "Rejected"

    class Mapping(models.TextChoices):
        KNOWN = "known_mapping", "Known taxonomy mapping"
        GAP = "taxonomy_gap", "Taxonomy gap (no specific subtype fits)"
        CONTEXT = "insufficient_context", "Insufficient context"
        INVALID = "invalid_output", "Invalid model output"

    class DecisionSource(models.TextChoices):
        AUTO = "auto", "Automatic policy"
        HUMAN = "human", "Human reviewer"

    analysis = models.ForeignKey(MessageAnalysis, on_delete=models.CASCADE, related_name="observations")
    message = models.ForeignKey(CustomerMessage, on_delete=models.CASCADE, related_name="observations")
    index = models.PositiveSmallIntegerField(help_text="Original position in the model output")
    description = models.CharField(max_length=300)
    evidence_text = models.CharField(max_length=500, blank=True)
    evidence_start = models.PositiveIntegerField(null=True, blank=True, help_text="NULL = quote not found")
    evidence_end = models.PositiveIntegerField(null=True, blank=True)
    basis = models.CharField(max_length=16, blank=True)
    mapping = models.CharField(max_length=24, choices=Mapping.choices)
    category = models.CharField(max_length=50, blank=True, help_text="Proposed by the model ('' = invalid key)")
    subtype = models.CharField(max_length=50, blank=True)
    sentiment = models.CharField(max_length=16, blank=True)
    reasons = models.JSONField(default=list, blank=True)
    auto_decision = models.CharField(max_length=10, choices=Decision.choices)
    decision = models.CharField(max_length=10, choices=Decision.choices, db_index=True)
    decision_source = models.CharField(max_length=8, choices=DecisionSource.choices, default=DecisionSource.AUTO)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=500, blank=True)
    issue = models.ForeignKey(Issue, null=True, blank=True, on_delete=models.PROTECT, related_name="observations",
                              help_text="Issue bucket of the accepted mention (NULL unless accepted)")
    mention = models.ForeignKey(IssueMention, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="observations",
                                help_text="The bucket mention this observation supports (shared within one bucket)")
    # This observation's OWN effective evidence while accepted, independent of the shared mention (which shows one
    # representative supporter's quote): the model quote for an automatic accept, the reviewer's quote for a human
    # accept. Cleared on rejection (the decision log keeps it). '' / NULL also = unknown for rows reviewed before
    # migration 0013, which are never reconstructed.
    accepted_evidence_text = models.CharField(max_length=500, blank=True)
    accepted_evidence_start = models.PositiveIntegerField(null=True, blank=True)
    accepted_evidence_end = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["analysis_id", "index"]
        constraints = [
            models.UniqueConstraint(fields=["analysis", "index"], name="uniq_observation_index_per_analysis"),
            models.CheckConstraint(condition=models.Q(decision__in=["accepted", "pending", "rejected"]),
                                   name="observation_decision_valid"),
            models.CheckConstraint(condition=models.Q(auto_decision__in=["accepted", "pending", "rejected"]),
                                   name="observation_auto_decision_valid"),
        ]
        indexes = [models.Index(fields=["decision", "mapping"], name="observation_queue_idx")]

    def __str__(self):
        return f"Observation {self.index} of analysis {self.analysis_id} ({self.decision})"

    @property
    def proposed_key(self) -> str:
        return f"{self.category}.{self.subtype}" if self.category else ""


class ObservationDecision(models.Model):
    """Append-only log of human decisions on observations: actor, time, reason, before/after values."""

    observation = models.ForeignKey(ExtractionObservation, on_delete=models.CASCADE, related_name="decisions")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")
    from_decision = models.CharField(max_length=10)
    to_decision = models.CharField(max_length=10)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
