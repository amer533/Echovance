from django.conf import settings
from django.db import models

from .issues import Issue, IssueMention
from .observations import ExtractionObservation


class ProblemCluster(models.Model):
    """An OPERATIONAL problem group inside one stable taxonomy bucket (Issue), e.g. two different crash problems in
    application_errors.app_crash. Created and accepted by managers only; suggestions never create or merge groups.

    candidate  proposed (e.g. from the discovery queue); visible, never counted as trusted
    accepted   reviewed by a manager; its accepted members are counted per distinct customer root
    merged     merged into `merged_into` (memberships moved, history kept)
    retired    no longer used (memberships ended, history kept)
    """

    class State(models.TextChoices):
        CANDIDATE = "candidate", "Candidate (not validated)"
        ACCEPTED = "accepted", "Accepted by a manager"
        MERGED = "merged", "Merged"
        RETIRED = "retired", "Retired"

    class Origin(models.TextChoices):
        MANUAL = "manual", "Created by a manager"
        DISCOVERY = "discovery", "Proposed from the discovery queue"

    issue = models.ForeignKey(Issue, on_delete=models.PROTECT, related_name="clusters",
                              help_text="Taxonomy bucket (category.subtype) this problem belongs to")
    title = models.CharField(max_length=160)
    description = models.TextField(max_length=1000, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.CANDIDATE, db_index=True)
    origin = models.CharField(max_length=10, choices=Origin.choices, default=Origin.MANUAL)
    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    provenance = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["issue__key", "id"]
        constraints = [
            models.CheckConstraint(condition=~models.Q(state="merged") | models.Q(merged_into__isnull=False),
                                   name="merged_cluster_has_target"),
        ]

    def __str__(self):
        return f"PC-{self.pk} {self.title}"

    @property
    def code(self) -> str:
        return f"PC-{self.pk}"


class ClusterMembership(models.Model):
    """One observation (or a legacy accepted mention) in one cluster. Never deleted: reassignment, removal and merge
    end the membership (is_active=False, who/when/why) and create a new one, so every assignment stays traceable."""

    class Method(models.TextChoices):
        MANUAL = "manual", "Manual assignment"
        SUGGESTION = "suggestion", "Accepted similarity suggestion"
        MERGE = "merge", "Moved by a cluster merge"

    cluster = models.ForeignKey(ProblemCluster, on_delete=models.PROTECT, related_name="memberships")
    observation = models.ForeignKey(ExtractionObservation, null=True, blank=True, on_delete=models.CASCADE,
                                    related_name="memberships")
    mention = models.ForeignKey(IssueMention, null=True, blank=True, on_delete=models.CASCADE,
                                related_name="memberships", help_text="Set for legacy mentions without observation")
    is_active = models.BooleanField(default=True)
    method = models.CharField(max_length=12, choices=Method.choices)
    score = models.FloatField(null=True, blank=True, help_text="Lexical similarity when assigned from a suggestion")
    policy_version = models.CharField(max_length=32, blank=True)
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    assigned_at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=300, blank=True)
    ended_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="+")
    ended_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-assigned_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=models.Q(observation__isnull=False) | models.Q(mention__isnull=False),
                                   name="membership_has_member"),
            models.UniqueConstraint(fields=["observation"],
                                    condition=models.Q(is_active=True, observation__isnull=False),
                                    name="one_active_membership_per_observation"),
            models.UniqueConstraint(fields=["mention"], condition=models.Q(is_active=True, mention__isnull=False),
                                    name="one_active_membership_per_mention"),
        ]


class ClusterEvent(models.Model):
    """Append-only audit of every grouping decision. The highest id is the grouping revision recorded by trend
    detection snapshots, so a grouping change marks exactly the snapshots that depended on it as stale."""

    cluster = models.ForeignKey(ProblemCluster, null=True, blank=True, on_delete=models.PROTECT, related_name="events")
    action = models.CharField(max_length=24)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
