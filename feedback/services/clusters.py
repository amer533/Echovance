"""Operational problem groups (ProblemCluster) inside the stable taxonomy buckets (Issue).

A taxonomy bucket such as application_errors.app_crash is a broad, stable category; a cluster is ONE operational
problem a manager has recognised inside it ("crash when opening a shared playlist on Android"). The same subtype does
not prove the same problem and different wording does not prove different problems, so:

* only managers (feedback.manage_actions) create, accept, assign, reassign, merge or retire clusters;
* suggestions are local TF-IDF lexical matches (policy SUGGESTION_POLICY) returned with their scores for a person to
  inspect. They never assign, create or merge anything, and a lexical score does not certify semantic equivalence;
* an intelligible observation that matches no cluster goes to the proposed-new-group (discovery) queue, including
  taxonomy-gap observations that are not counted in any bucket;
* candidate clusters are never counted as trusted; accepted clusters count DISTINCT customer roots of their accepted
  members (a root counts once per cluster; a real multi-problem root may count in two different clusters);
* memberships are never deleted: every reassignment/removal/merge ends the old row and creates a new one, and every
  decision is a ClusterEvent whose highest id is the grouping revision recorded by trend snapshots;
* legacy mentions (no observation) stay unassigned unless a manager assigns them; nothing is backfilled.
Semantic (embedding) similarity would need a bounded experiment comparing grouping quality first; `score_candidates`
is the single place another scorer would plug in.
"""
from __future__ import annotations

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.utils import timezone

from feedback.ai.similarity import TfidfSimilarity
from feedback.models import (ClusterEvent, ClusterMembership, ExtractionObservation, Issue, IssueMention,
                             ProblemCluster)

from .actions import ActionError, is_manager

SUGGESTION_POLICY = "cluster-tfidf-v1"
MIN_SCORE = 0.20  # below this a candidate is not shown; NOT an empirically validated threshold (offline fixtures only)
MAX_CANDIDATES = 3
EXEMPLARS_PER_CLUSTER = 5
O = ExtractionObservation.Decision
C = ProblemCluster.State


def grouping_revision() -> int:
    return ClusterEvent.objects.aggregate(m=Max("id"))["m"] or 0


def _require_manager(user):
    if not is_manager(user):
        raise PermissionDenied("Only managers can change problem groups.")


def _event(cluster, action, user, **details):
    """Audit row; also schedules the re-check that marks trend snapshots of an older grouping revision stale."""
    from .trends import refresh_alert_staleness
    transaction.on_commit(refresh_alert_staleness)
    return ClusterEvent.objects.create(cluster=cluster, action=action, actor=user, details=details)


# ------------------------------------------------------------------ members and their text
def _doc_for_observation(o: ExtractionObservation) -> str:
    # an accepted observation is described by its own accepted (automatic or reviewed) quote, otherwise the proposal
    accepted = o.decision == ExtractionObservation.Decision.ACCEPTED and o.accepted_evidence_text
    return f"{o.description} {o.accepted_evidence_text if accepted else o.evidence_text}"


def _member_text(ms: ClusterMembership) -> str:
    if ms.observation_id:
        return _doc_for_observation(ms.observation)
    return f"{ms.mention.summary} {ms.mention.evidence_text}"


def bucket_for(o: ExtractionObservation) -> Issue | None:
    """The taxonomy bucket an observation belongs to: its accepted issue, else the model's proposed key."""
    if o.issue_id:
        return o.issue
    if o.category:
        return Issue.objects.filter(key=o.proposed_key).first()
    return None


# ------------------------------------------------------------------ suggestions (inspectable, never applied)
@dataclass
class Candidate:
    cluster_id: int
    title: str
    state: str
    score: float
    exemplar_ids: list[int]


def score_candidates(text: str, clusters: list[ProblemCluster]) -> list[Candidate]:
    """Lexical TF-IDF cosine against each cluster's most recent active member texts (mean of the top 3)."""
    exemplars: dict[int, list[tuple[int, str]]] = {}
    for c in clusters:
        rows = (c.memberships.filter(is_active=True).select_related("observation", "mention")
                .order_by("-assigned_at", "-id")[:EXEMPLARS_PER_CLUSTER])
        exemplars[c.pk] = [(ms.pk, _member_text(ms)) for ms in rows]
    docs = [text] + [t for c in clusters for _, t in exemplars[c.pk]]
    if len(docs) == 1:
        return []
    tf = TfidfSimilarity()
    vecs = tf.vectors(docs)
    out, i = [], 1
    for c in clusters:
        sims = []
        for ms_id, _ in exemplars[c.pk]:
            sims.append((tf.cosine(vecs[0], vecs[i]), ms_id))
            i += 1
        if not sims:
            continue
        top = sorted(sims, reverse=True)[:3]
        score = round(sum(s for s, _ in top) / len(top), 4)
        if score >= MIN_SCORE:
            out.append(Candidate(c.pk, c.title, c.state, score, [m for _, m in top]))
    return sorted(out, key=lambda x: (-x.score, x.cluster_id))[:MAX_CANDIDATES]


def suggest_for_observation(o: ExtractionObservation) -> dict:
    """Candidate clusters of the observation's bucket with scores and the policy version. Unmatched -> propose new."""
    issue = bucket_for(o)
    clusters = list(ProblemCluster.objects.filter(issue=issue, state__in=[C.CANDIDATE, C.ACCEPTED])) if issue else []
    cands = score_candidates(_doc_for_observation(o), clusters)
    return {"policy": SUGGESTION_POLICY, "min_score": MIN_SCORE, "bucket": issue.key if issue else "",
            "candidates": [c.__dict__ for c in cands],
            "recommendation": "assign_or_review" if cands else "propose_new_group",
            "note": "Lexical similarity only; it does not show that two reports describe the same problem."}


def discovery_queue():
    """Observations that a person may want to group: accepted observations of current analyses without an active
    membership, and intelligible taxonomy-gap observations (pending, not counted). Invalid and insufficient-context
    observations are excluded (nothing reliable to group)."""
    active = ClusterMembership.objects.filter(is_active=True, observation__isnull=False).values("observation_id")
    return (ExtractionObservation.objects.filter(analysis__is_current=True)
            .filter(Q(decision=O.ACCEPTED) | Q(decision=O.PENDING, mapping=ExtractionObservation.Mapping.GAP))
            .exclude(pk__in=active).select_related("analysis", "message", "issue").order_by("-message__created_at"))


# ------------------------------------------------------------------ manager decisions
@transaction.atomic
def create_cluster(user, *, issue: Issue, title: str, description: str = "", accept: bool = False,
                   from_observation: ExtractionObservation | None = None, note: str = "") -> ProblemCluster:
    _require_manager(user)
    title = " ".join((title or "").split())[:160]
    if not title:
        raise ActionError("A cluster needs a title.")
    c = ProblemCluster.objects.create(
        issue=issue, title=title, description=(description or "")[:1000], created_by=user,
        origin=ProblemCluster.Origin.DISCOVERY if from_observation else ProblemCluster.Origin.MANUAL,
        provenance={"from_observation": from_observation.pk if from_observation else None,
                    "suggestion_policy": SUGGESTION_POLICY})
    _event(c, "create", user, issue=issue.key, title=title)
    if from_observation is not None:
        _assign(c, user, observation=from_observation, method=ClusterMembership.Method.MANUAL, note=note)
    if accept:
        accept_cluster(c, user, note or "created as accepted")
    return c


@transaction.atomic
def accept_cluster(cluster: ProblemCluster, user, note: str = "") -> ProblemCluster:
    _require_manager(user)
    c = ProblemCluster.objects.select_for_update().get(pk=cluster.pk)
    if c.state != C.CANDIDATE:
        raise ActionError(f"Only candidate clusters can be accepted (this one is {c.state}).")
    c.state, c.accepted_by, c.accepted_at = C.ACCEPTED, user, timezone.now()
    c.save()
    _event(c, "accept", user, note=note[:300])
    return c


def _end(ms: ClusterMembership, user, reason: str):
    ms.is_active, ms.ended_by, ms.ended_at, ms.end_reason = False, user, timezone.now(), reason[:300]
    ms.save()


def _assign(cluster, user, *, observation=None, mention=None, method, score=None, note=""):
    if cluster.state not in (C.CANDIDATE, C.ACCEPTED):
        raise ActionError("Members can only be added to candidate or accepted clusters.")
    if observation is not None:
        if not observation.analysis.is_current:
            raise ActionError("Only observations of current analyses can be grouped.")
        # The EFFECTIVE reviewed state decides, not the immutable model proposal: an observation a reviewer
        # corrected and accepted is groupable even if the model's mapping was invalid_output/insufficient_context.
        unreviewed_unusable = observation.decision == O.PENDING and observation.mapping in (
            ExtractionObservation.Mapping.INVALID, ExtractionObservation.Mapping.CONTEXT)
        if observation.decision == O.REJECTED or unreviewed_unusable:
            raise ActionError("Rejected, or unreviewed invalid / insufficient-context observations cannot be grouped.")
        bucket = bucket_for(observation)
        if bucket is None or bucket.pk != cluster.issue_id:
            raise ActionError("A cluster only holds observations of its own taxonomy bucket.")
        current = ClusterMembership.objects.filter(observation=observation, is_active=True).first()
    else:
        if not mention.is_active or mention.issue_id != cluster.issue_id:
            raise ActionError("Only active mentions of the cluster's bucket can be grouped.")
        current = ClusterMembership.objects.filter(mention=mention, is_active=True).first()
    if current is not None:
        if current.cluster_id == cluster.pk:
            return current  # idempotent
        _end(current, user, f"reassigned to {cluster.code}")
        _event(current.cluster, "remove_member", user, membership=current.pk, reason="reassigned", to=cluster.pk)
    ms = ClusterMembership.objects.create(cluster=cluster, observation=observation, mention=mention, method=method,
                                          score=score, assigned_by=user, note=note[:300],
                                          policy_version=SUGGESTION_POLICY if score is not None else "")
    _event(cluster, "assign", user, membership=ms.pk, observation=getattr(observation, "pk", None),
           mention=getattr(mention, "pk", None), method=method, score=score,
           previous_cluster=current.cluster_id if current else None)
    return ms


@transaction.atomic
def assign(cluster: ProblemCluster, user, *, observation=None, mention=None, score=None, note="") -> ClusterMembership:
    """Assign (or reassign) one observation / legacy mention. `score` is recorded when taken from a suggestion."""
    _require_manager(user)
    if (observation is None) == (mention is None):
        raise ActionError("Assign exactly one observation or one mention.")
    cluster = ProblemCluster.objects.select_for_update().get(pk=cluster.pk)
    method = ClusterMembership.Method.SUGGESTION if score is not None else ClusterMembership.Method.MANUAL
    return _assign(cluster, user, observation=observation, mention=mention, method=method, score=score, note=note)


@transaction.atomic
def remove(membership: ClusterMembership, user, reason: str) -> ClusterMembership:
    _require_manager(user)
    if not (reason or "").strip():
        raise ActionError("A reason is required to remove a member.")
    ms = ClusterMembership.objects.select_for_update().get(pk=membership.pk)
    if not ms.is_active:
        raise ActionError("This membership has already ended.")
    _end(ms, user, reason)
    _event(ms.cluster, "remove_member", user, membership=ms.pk, reason=reason[:300])
    return ms


@transaction.atomic
def merge(source: ProblemCluster, target: ProblemCluster, user, reason: str) -> ProblemCluster:
    """Move every active member of `source` into `target` (same bucket); `source` becomes merged, history kept."""
    _require_manager(user)
    if not (reason or "").strip():
        raise ActionError("A reason is required to merge clusters.")
    src = ProblemCluster.objects.select_for_update().get(pk=source.pk)
    dst = ProblemCluster.objects.select_for_update().get(pk=target.pk)
    if src.pk == dst.pk or src.issue_id != dst.issue_id:
        raise ActionError("Only two different clusters of the same taxonomy bucket can be merged.")
    if src.state not in (C.CANDIDATE, C.ACCEPTED) or dst.state not in (C.CANDIDATE, C.ACCEPTED):
        raise ActionError("Merged or retired clusters cannot be merged again.")
    moved = []
    for ms in src.memberships.filter(is_active=True):
        _end(ms, user, f"merged into {dst.code}")
        new = ClusterMembership.objects.create(cluster=dst, observation_id=ms.observation_id, mention_id=ms.mention_id,
                                               method=ClusterMembership.Method.MERGE, assigned_by=user,
                                               note=f"from {src.code}")
        moved.append([ms.pk, new.pk])
    src.state, src.merged_into = C.MERGED, dst
    src.save()
    _event(src, "merge", user, into=dst.pk, moved=moved, reason=reason[:300])
    _event(dst, "absorb", user, source=src.pk, moved=len(moved))
    return src


@transaction.atomic
def retire(cluster: ProblemCluster, user, reason: str) -> ProblemCluster:
    _require_manager(user)
    if not (reason or "").strip():
        raise ActionError("A reason is required to retire a cluster.")
    c = ProblemCluster.objects.select_for_update().get(pk=cluster.pk)
    if c.state in (C.MERGED, C.RETIRED):
        raise ActionError(f"This cluster is already {c.state}.")
    for ms in c.memberships.filter(is_active=True):
        _end(ms, user, "cluster retired")
    c.state = C.RETIRED
    c.save()
    _event(c, "retire", user, reason=reason[:300])
    return c


# ------------------------------------------------------------------ counting (trusted = accepted clusters only)
def counted_members(cluster_qs=None):
    """Active memberships whose member is an ACTIVE accepted mention of a current analysis IN THE CLUSTER'S OWN
    BUCKET (defensive: a member whose effective accepted issue differs from the cluster's bucket never counts)."""
    qs = ClusterMembership.objects.filter(is_active=True)
    if cluster_qs is not None:
        qs = qs.filter(cluster__in=cluster_qs)
    return qs.filter(Q(observation__decision=O.ACCEPTED, observation__mention__is_active=True,
                       observation__analysis__is_current=True, observation__issue_id=F("cluster__issue_id"))
                     | Q(observation__isnull=True, mention__is_active=True, mention__issue_id=F("cluster__issue_id")))


def end_incompatible_memberships(observation: ExtractionObservation, issue: Issue, user, reason: str) -> list[int]:
    """Called by acceptance.decide inside its transaction when a reviewer changes an observation's bucket: end every
    active membership in a cluster of ANOTHER bucket (history kept, audited). The observation then reappears in the
    discovery queue for reassignment. Returns the ended membership ids."""
    ended = []
    for ms in (ClusterMembership.objects.select_for_update().filter(observation=observation, is_active=True)
               .exclude(cluster__issue=issue).select_related("cluster__issue")):
        _end(ms, user, reason)
        _event(ms.cluster, "remove_member", user, membership=ms.pk, reason=reason[:300],
               before_bucket=ms.cluster.issue.key, after_bucket=issue.key)
        ended.append(ms.pk)
    return ended


def cluster_rows(issue: Issue | None = None) -> list[dict]:
    """Per cluster: distinct counted roots (accepted clusters only), all active members, state."""
    clusters = ProblemCluster.objects.filter(state__in=[C.CANDIDATE, C.ACCEPTED])
    if issue is not None:
        clusters = clusters.filter(issue=issue)
    clusters = clusters.select_related("issue").annotate(
        active_members=Count("memberships", filter=Q(memberships__is_active=True)))
    rows = []
    for c in clusters:
        roots = set()
        for ms in counted_members(ProblemCluster.objects.filter(pk=c.pk)).select_related("observation", "mention"):
            roots.add(ms.observation.message_id if ms.observation_id else ms.mention.message_id)
        rows.append({"cluster": c, "state": c.state, "active_members": c.active_members,
                     "counted_roots": len(roots) if c.state == C.ACCEPTED else None,
                     "trusted": c.state == C.ACCEPTED})
    return rows


def unassigned_counts(issue: Issue) -> dict:
    """Accepted mentions of the bucket without an active cluster membership (legacy or not yet grouped)."""
    active_obs = ClusterMembership.objects.filter(is_active=True, observation__isnull=False).values("observation_id")
    active_mentions = ClusterMembership.objects.filter(is_active=True, mention__isnull=False).values("mention_id")
    with_obs = (ExtractionObservation.objects.filter(issue=issue, decision=O.ACCEPTED, mention__is_active=True,
                                                     analysis__is_current=True).exclude(pk__in=active_obs))
    legacy = (IssueMention.objects.filter(issue=issue, is_active=True, observations__isnull=True)
              .exclude(pk__in=active_mentions))
    return {"unassigned_with_observation": with_obs.count(), "legacy_unassigned": legacy.count()}
