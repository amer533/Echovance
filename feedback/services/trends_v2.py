"""trend-v2: deterministic trend detection over ONE explicit extraction configuration and cohort.

trend-v1 (services/trends.py) is unchanged and stays the rule of every existing alert: it counts every current
analysis of a data scope, whatever its configuration, and only fully `succeeded` ones in the denominator. trend-v2
keeps every numeric threshold and changes only the population, so it is a NEW rule version:

Every run names: extraction configuration (identity hash), data scope, cohort ('all' or an explicit temporal
cohort with its id-set hash; development/held-out split ids are refused), grouping revision, windows.

ELIGIBLE population of a window (defined once, `eligible_roots`): customer thread roots of the cohort, created in
the window, whose CURRENT analysis has the configuration, is in the scope, is not failed, has a valid message
type, and is RESOLVED ENOUGH to be counted:
    status succeeded (nothing unresolved), or review complete, or at least one accepted observation.
An entirely unresolved or invalid result is NOT treated as a confirmed non-complaint: it is outside the
denominator and shown as pending coverage. An accepted non-issue message (a question) is in the denominator.
NUMERATOR for an issue: eligible roots with an ACTIVE mention of that issue from their current analysis. Every
counted root is therefore inside the denominator by construction (partially accepted roots included).
Counting unit: distinct roots, never raw observations or support replies.

Coverage per window (COVERAGE_DEFINITIONS) is stored on the TrendDetectionRun snapshot with the counts behind every
alert, cluster counts for ACCEPTED clusters (candidate clusters are never counted), and an input fingerprint over
the eligible roots, contributing mentions and grouping revision. Review decisions, re-analysis or regrouping that
change these inputs mark the run (and the affected alerts) stale; nothing is rewritten.

Limits stated in every explanation: counts describe the analysed public-dataset sample (no population prevalence,
no causal claim); `emerging` = a rise from ZERO accepted baseline mentions; fewer accepted mentions while pending
review grows is not evidence of improvement.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q

from feedback import taxonomy
from feedback.models import (CustomerMessage, ExtractionConfig, ExtractionObservation, Issue, IssueAlert,
                             IssueMention, MessageAnalysis, ProblemCluster, TrendDetectionRun)

from . import clusters
from .trends import SCOPE_SOURCES, DETECTION_SCOPES, Window, mark_stale, to_utc_midnight

RULE_VERSION = "trend-v2"
# Alert input fingerprint format. alert-fp-v2 covers everything the rule compared: the eligible roots AND the issue's
# counted mentions of the current and every baseline window, the configuration, cohort, scope, rule version and
# thresholds. Alerts with an older/empty format (the first trend-v2 format hashed the current window only) cannot be
# verified and are marked stale on the next check; their stored values, reviews and actions are kept.
ALERT_FINGERPRINT_FORMAT = "alert-fp-v2"
O = ExtractionObservation.Decision

COVERAGE_DEFINITIONS = {
    "received": "customer thread roots of the cohort created in the window",
    "attempted": "received roots with any analysis of this configuration (any status)",
    "usable": "received roots whose CURRENT analysis has this configuration, is in scope, not failed, valid type",
    "eligible": "usable roots resolved enough to count (succeeded, review complete, or >= 1 accepted observation); "
                "the denominator of every share",
    "unresolved": "usable roots with no accepted observation and an open review (not counted, not a non-complaint)",
    "accepted_observations / pending_observations / rejected_observations":
        "observation decisions of the current analyses of usable roots",
    "failed": "roots whose analysis of this configuration failed (privacy blocks excluded)",
    "privacy_blocked": "roots blocked by the privacy gate for this configuration",
    "other_configuration": "received roots whose current analysis has another configuration, is legacy (no "
                           "identity) or a human correction; excluded from this run",
    "not_attempted": "received roots without any analysis of this configuration",
}


class CohortError(ValueError):
    pass


@dataclass
class Cohort:
    key: str
    definition: dict
    ids: set[int] | None = None  # source tweet ids; None = every imported root

    @staticmethod
    def all() -> "Cohort":
        return Cohort("all", {"kind": "all"})

    @staticmethod
    def from_ids(name: str, tweet_ids, source: str = "") -> "Cohort":
        ids = sorted({int(t) for t in tweet_ids})
        if not ids:
            raise CohortError("A cohort needs at least one id.")
        from .split_guard import dev_ids, eval_ids
        leaked = set(ids) & (dev_ids() | eval_ids())
        if leaked:  # programmatic id check only; split texts are never read here
            raise CohortError(f"{len(leaked)} cohort id(s) belong to the development or held-out split; a temporal "
                              "cohort must exclude both.")
        digest = hashlib.sha256(",".join(map(str, ids)).encode()).hexdigest()
        return Cohort(f"temporal:{name}:{digest[:12]}",
                      {"kind": "temporal", "name": name, "source": source, "count": len(ids),
                       "ids_sha256": digest, "tweet_ids": ids}, set(ids))

    @staticmethod
    def from_directory(path: Path) -> "Cohort":
        """A cohorts/<name>/ directory: the tweet_ids of its top-level window-*.json files."""
        files = sorted(Path(path).glob("window-*.json"))
        if not files:
            raise CohortError(f"No window-*.json files in {path}.")
        ids = []
        for f in files:
            ids += json.loads(f.read_text(encoding="utf-8"))["tweet_ids"]
        return Cohort.from_ids(Path(path).name, ids, source=str(path))

    @staticmethod
    def from_definition(defn: dict) -> "Cohort":
        if defn.get("kind") == "all":
            return Cohort.all()
        return Cohort.from_ids(defn["name"], defn["tweet_ids"], defn.get("source", ""))


def available_cohorts() -> list[str]:
    base = Path(settings.BASE_DIR) / "cohorts"
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and any(p.glob("window-*.json")))


def cohort_by_name(name: str) -> Cohort:
    """'' = every imported root; otherwise exactly one directory directly under cohorts/ (never a path elsewhere)."""
    if not name:
        return Cohort.all()
    if name not in available_cohorts():
        raise CohortError(f"Unknown cohort '{name}'. Available: {', '.join(available_cohorts()) or 'none'}.")
    return Cohort.from_directory(Path(settings.BASE_DIR) / "cohorts" / name)


@dataclass
class IssueCount:
    issue: Issue
    current: int
    baseline_counts: list[int]
    baseline_mean: float
    growth_ratio: float | None
    current_share: float
    baseline_share: float
    pending_current: int
    pending_baseline: list[int]
    rule: str | None = None
    reasons: list[str] = field(default_factory=list)


@dataclass
class V2Result:
    current: Window
    baselines: list[Window]
    coverage: list[dict]
    sufficient_data: bool
    insufficient_reason: str = ""
    evaluations: list[IssueCount] = field(default_factory=list)
    cluster_counts: list[dict] = field(default_factory=list)
    run: TrendDetectionRun | None = None
    created: list[IssueAlert] = field(default_factory=list)
    existing: list[IssueAlert] = field(default_factory=list)
    staled: list[IssueAlert] = field(default_factory=list)


def _sha(parts) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


class TrendServiceV2:
    def __init__(self, config: ExtractionConfig, cohort: Cohort | None = None, scope: str = "real",
                 rules: dict | None = None):
        if scope not in DETECTION_SCOPES:
            raise ValueError("scope must be 'real' or 'demo'")
        if config is None:
            raise ValueError("trend-v2 needs an explicit extraction configuration")
        self.config, self.cohort, self.scope = config, cohort or Cohort.all(), scope
        self.rules = {**(rules or settings.TREND_RULES), "RULE_VERSION": RULE_VERSION}

    # ---------- windows ----------
    def windows(self, window_end: date | datetime) -> tuple[Window, list[Window]]:
        days = timedelta(days=self.rules["WINDOW_DAYS"])
        end = to_utc_midnight(window_end)
        current = Window(end - days, end)
        baselines, cursor = [], current.start
        for _ in range(self.rules["BASELINE_WINDOWS"]):
            baselines.append(Window(cursor - days, cursor))
            cursor -= days
        baselines.reverse()
        return current, baselines

    def latest_window_end(self) -> datetime | None:
        """Day after the newest usable root of this configuration in the cohort (UTC midnight), or None."""
        cur = self._current().exclude(status=MessageAnalysis.Status.FAILED)
        newest = (self._roots().filter(Exists(cur.filter(message=OuterRef("pk")))).order_by("-created_at")
                  .values_list("created_at", flat=True).first())
        return to_utc_midnight(newest) + timedelta(days=1) if newest else None

    # ---------- the population (defined once) ----------
    def _roots(self, w: Window | None = None):
        qs = CustomerMessage.objects.filter(author_role=CustomerMessage.AuthorRole.CUSTOMER, is_thread_root=True)
        if self.cohort.ids is not None:
            qs = qs.filter(source_message_id__in=self.cohort.ids)
        if w is not None:
            qs = qs.filter(created_at__gte=w.start, created_at__lt=w.end)
        return qs

    def _current(self):
        return MessageAnalysis.objects.filter(is_current=True, extraction_config=self.config,
                                              source__in=SCOPE_SOURCES[self.scope])

    def usable_roots(self, w: Window):
        cur = self._current().exclude(status=MessageAnalysis.Status.FAILED).filter(
            message_type__in=list(taxonomy.MESSAGE_TYPES))
        return self._roots(w).filter(Exists(cur.filter(message=OuterRef("pk"))))

    def eligible_roots(self, w: Window):
        resolved = self._current().exclude(status=MessageAnalysis.Status.FAILED).filter(
            message_type__in=list(taxonomy.MESSAGE_TYPES)).filter(
            Q(status=MessageAnalysis.Status.SUCCEEDED) | Q(review_state=MessageAnalysis.ReviewState.COMPLETE)
            | Exists(ExtractionObservation.objects.filter(analysis=OuterRef("pk"), decision=O.ACCEPTED)))
        return self._roots(w).filter(Exists(resolved.filter(message=OuterRef("pk"))))

    def mentions(self, w: Window):
        """Counted mentions: active, from the current analysis of this configuration, of an eligible root."""
        return IssueMention.objects.filter(
            is_active=True, source__in=SCOPE_SOURCES[self.scope], analysis__is_current=True,
            analysis__extraction_config=self.config, message__in=self.eligible_roots(w))

    def issue_counts(self, w: Window) -> dict[int, int]:
        rows = self.mentions(w).values("issue_id").annotate(n=Count("message_id", distinct=True))
        return {r["issue_id"]: r["n"] for r in rows}

    def pending_by_key(self, w: Window) -> dict[str, int]:
        rows = (ExtractionObservation.objects.filter(decision=O.PENDING, analysis__in=self._current(),
                                                     message__in=self._roots(w)).exclude(category="")
                .values("category", "subtype").annotate(n=Count("message_id", distinct=True)))
        return {taxonomy.issue_key(r["category"], r["subtype"]): r["n"] for r in rows}

    def coverage(self, w: Window) -> dict:
        roots = self._roots(w)
        any_cfg = MessageAnalysis.objects.filter(extraction_config=self.config, source__in=SCOPE_SOURCES[self.scope])
        received = roots.count()
        attempted = roots.filter(Exists(any_cfg.filter(message=OuterRef("pk")))).count()
        usable_qs = self.usable_roots(w)
        usable, eligible = usable_qs.count(), self.eligible_roots(w).count()
        obs = ExtractionObservation.objects.filter(analysis__in=self._current(), message__in=usable_qs)
        dec = dict(obs.values_list("decision").annotate(n=Count("id")))
        failed_cfg = any_cfg.filter(status=MessageAnalysis.Status.FAILED)
        blocked = roots.filter(Exists(failed_cfg.filter(message=OuterRef("pk"), error_code="privacy_blocked"))).count()
        failed = roots.filter(Exists(failed_cfg.filter(message=OuterRef("pk")).exclude(
            error_code="privacy_blocked"))).exclude(pk__in=usable_qs.values("pk")).count()
        other = roots.filter(Exists(MessageAnalysis.objects.filter(message=OuterRef("pk"), is_current=True).exclude(
            extraction_config=self.config))).count()
        return {"window_start": w.start.isoformat(), "window_end": w.end.isoformat(), "received": received,
                "attempted": attempted, "usable": usable, "eligible": eligible, "unresolved": usable - eligible,
                "accepted_observations": dec.get(O.ACCEPTED, 0), "pending_observations": dec.get(O.PENDING, 0),
                "rejected_observations": dec.get(O.REJECTED, 0), "failed": failed, "privacy_blocked": blocked,
                "other_configuration": other, "not_attempted": received - attempted,
                "eligible_share_of_received": round(eligible / received, 4) if received else None}

    # ---------- rules (thresholds unchanged from trend-v1) ----------
    def evaluate(self, window_end) -> V2Result:
        r = self.rules
        current, baselines = self.windows(window_end)
        windows = baselines + [current]
        cov = [self.coverage(w) for w in windows]
        res = V2Result(current, baselines, cov, sufficient_data=True)
        min_vol = r["MIN_WINDOW_ANALYZED_MESSAGES"]
        vols = [c["eligible"] for c in cov]
        if any(v < min_vol for v in vols):
            res.sufficient_data = False
            res.insufficient_reason = (f"Each window needs at least {min_vol} eligible customer roots for this "
                                       f"configuration and cohort (eligible per window, oldest first: {vols}; pending "
                                       f"or failed roots are not counted as analysed).")
            return res
        cur_counts = self.issue_counts(current)
        base_counts = [self.issue_counts(w) for w in baselines]
        cur_pending = self.pending_by_key(current)
        base_pending = [self.pending_by_key(w) for w in baselines]
        ids = set(cur_counts).union(*[set(b) for b in base_counts])
        issues = Issue.objects.in_bulk(ids)
        cur_vol, base_vol_total = vols[-1], sum(vols[:-1])
        for iid in sorted(ids):
            issue = issues[iid]
            c = cur_counts.get(iid, 0)
            bl = [b.get(iid, 0) for b in base_counts]
            mean = sum(bl) / len(bl)
            growth = (c / mean) if mean > 0 else None
            cur_share = c / cur_vol
            base_share = sum(bl) / base_vol_total if base_vol_total else 0.0
            ev = IssueCount(issue, c, bl, mean, growth, cur_share, base_share, cur_pending.get(issue.key, 0),
                            [p.get(issue.key, 0) for p in base_pending])
            if mean == 0:
                if c >= r["MIN_EMERGING_MENTIONS"]:
                    ev.rule = IssueAlert.Rule.EMERGING
                else:
                    ev.reasons.append(f"no accepted baseline mentions and current {c} < {r['MIN_EMERGING_MENTIONS']}")
            else:
                checks = [
                    (c >= r["MIN_CURRENT_MENTIONS"], f"current {c} < {r['MIN_CURRENT_MENTIONS']}"),
                    (c - mean >= r["MIN_ABSOLUTE_INCREASE"], f"increase {c - mean:.1f} < {r['MIN_ABSOLUTE_INCREASE']}"),
                    (growth >= r["MIN_GROWTH_RATIO"], f"growth x{growth:.2f} < x{r['MIN_GROWTH_RATIO']}"),
                    (base_share == 0 or cur_share / base_share >= r["MIN_SHARE_RATIO"],
                     f"share ratio x{(cur_share / base_share) if base_share else 0:.2f} < x{r['MIN_SHARE_RATIO']}"),
                ]
                failed = [m for ok, m in checks if not ok]
                ev.reasons.extend(failed)
                if not failed:
                    ev.rule = IssueAlert.Rule.SURGE
            if ev.pending_current or any(ev.pending_baseline):
                ev.reasons.append(f"unresolved: {ev.pending_current} root(s) with a PENDING observation proposed for "
                                  f"this issue in the current window, {ev.pending_baseline} in the baselines (not "
                                  "counted)")
            res.evaluations.append(ev)
        res.evaluations.sort(key=lambda e: (e.rule is None, -e.current))
        res.cluster_counts = self.cluster_counts(windows)
        return res

    def cluster_counts(self, windows: list[Window]) -> list[dict]:
        """Accepted clusters only: distinct eligible roots per window. Candidate clusters are never counted."""
        out = []
        for c in ProblemCluster.objects.filter(state=ProblemCluster.State.ACCEPTED).select_related("issue"):
            members = clusters.counted_members(ProblemCluster.objects.filter(pk=c.pk))
            per = []
            for w in windows:
                eligible = self.eligible_roots(w)
                msg_ids = set(members.filter(observation__message__in=eligible,
                                             observation__analysis__in=self._current())
                              .values_list("observation__message_id", flat=True))
                msg_ids |= set(members.filter(observation__isnull=True, mention__message__in=eligible,
                                              mention__analysis__in=self._current())
                               .values_list("mention__message_id", flat=True))
                per.append(len(msg_ids))
            if any(per):
                out.append({"cluster_id": c.pk, "code": c.code, "title": c.title, "issue": c.issue.key,
                            "counts_oldest_first": per})
        return out

    def explain(self, ev: IssueCount, res: V2Result) -> str:
        cov = res.coverage[-1]
        text = (f"{ev.current} eligible customer roots had an accepted observation of this issue in "
                f"{res.current.label()} ({ev.current_share:.1%} of {cov['eligible']} eligible roots; {cov['received']} "
                f"received, {cov['unresolved']} unresolved, {cov['failed']} failed, {cov['privacy_blocked']} "
                f"privacy-blocked, {cov['not_attempted']} not analysed with this configuration). The "
                f"{len(res.baselines)} preceding {self.rules['WINDOW_DAYS']}-day windows had "
                f"{', '.join(map(str, ev.baseline_counts))} (mean {ev.baseline_mean:.1f}, "
                f"share {ev.baseline_share:.1%}). ")
        if ev.rule == IssueAlert.Rule.SURGE:
            text += f"Accepted mentions are x{ev.growth_ratio:.2f} the baseline mean. "
        else:
            text += ("Emerging means a rise from ZERO accepted baseline mentions (pending or unanalysed reports may "
                     "exist); no growth percentage is reported. ")
        if ev.pending_current or any(ev.pending_baseline):
            text += (f"{ev.pending_current} current-window root(s) still have a pending observation proposed for this "
                     "issue; fewer accepted mentions while review is pending is not evidence of improvement. ")
        text += (f"Configuration {self.config.prompt_version}/{self.config.validator_version}/"
                 f"{self.config.acceptance_policy} ({self.config.short_hash}), cohort {self.cohort.key}, rule "
                 f"{RULE_VERSION}. Counts cover only analysed public support tweets in this cohort, not all customers, "
                 "and do not establish a cause.")
        return text

    # ---------- snapshot ----------
    def fingerprint(self, windows: list[Window], revision: int) -> str:
        parts = [self.config.config_hash, self.cohort.key, self.scope, str(revision)]
        for w in windows:
            parts.append(",".join(map(str, sorted(self.eligible_roots(w).values_list("pk", flat=True)))))
            parts.append(",".join(map(str, sorted(self.mentions(w).values_list("pk", flat=True)))))
        return _sha(parts)

    def alert_fingerprint(self, issue_id: int, w: Window) -> str:
        """alert-fp-v2 for the alert of `issue_id` whose CURRENT window is `w`: every comparison input."""
        current, baselines = self.windows(w.end)
        thresholds = {k: v for k, v in self.rules.items() if k != "RULE_VERSION"}
        parts = [ALERT_FINGERPRINT_FORMAT, RULE_VERSION, self.config.config_hash, self.cohort.key, self.scope,
                 json.dumps(thresholds, sort_keys=True, default=str), str(issue_id)]
        for win in baselines + [current]:
            parts.append(",".join(map(str, sorted(self.eligible_roots(win).values_list("pk", flat=True)))))
            parts.append(",".join(map(str, sorted(self.mentions(win).filter(issue_id=issue_id)
                                                  .values_list("pk", flat=True)))))
        return _sha(parts)

    def _still_valid(self, alert: IssueAlert) -> bool:
        return (alert.fingerprint_format == ALERT_FINGERPRINT_FORMAT
                and self.alert_fingerprint(alert.issue_id, Window(alert.window_start, alert.window_end))
                == alert.input_fingerprint)

    def detect(self, window_end, user=None) -> V2Result:
        res = self.evaluate(window_end)
        windows = res.baselines + [res.current]
        revision = clusters.grouping_revision()
        thresholds = {k: v for k, v in self.rules.items() if k != "RULE_VERSION"}
        with transaction.atomic():
            run = TrendDetectionRun.objects.create(
                rule_version=RULE_VERSION, data_scope=self.scope, extraction_config=self.config,
                cohort_key=self.cohort.key, cohort_definition=self.cohort.definition, grouping_revision=revision,
                window_start=res.current.start, window_end=res.current.end, baseline_start=res.baselines[0].start,
                baseline_end=res.baselines[-1].end, sufficient_data=res.sufficient_data,
                insufficient_reason=res.insufficient_reason[:500], coverage=res.coverage,
                issue_counts=[{"issue": e.issue.key, "current": e.current, "baseline": e.baseline_counts,
                               "pending_current": e.pending_current, "pending_baseline": e.pending_baseline,
                               "rule": e.rule or "", "reasons": e.reasons} for e in res.evaluations],
                cluster_counts=res.cluster_counts, thresholds=thresholds,
                input_fingerprint=self.fingerprint(windows, revision), created_by=user)
        res.run = run
        lookup = dict(window_start=res.current.start, window_end=res.current.end, rule_version=RULE_VERSION,
                      data_scope=self.scope, extraction_config=self.config, cohort_key=self.cohort.key)
        by_issue = {e.issue.pk: e for e in res.evaluations}
        # Check every fresh alert of this window BEFORE anything is reused, also when the new result is
        # insufficient: a prior alert whose current OR baseline inputs changed is never left trusted.
        for alert in IssueAlert.objects.filter(is_stale=False, **lookup):
            if self._still_valid(alert):
                continue
            ev = by_issue.get(alert.issue_id)
            if not res.sufficient_data:
                reason = "the windows no longer have sufficient eligible data; the rule cannot be evaluated"
            elif ev and ev.rule:
                reason = "inputs changed (current or baseline window); superseded by a new revision"
            else:
                reason = "inputs changed (current or baseline window); the rule no longer fires"
            mark_stale(alert, reason)
            res.staled.append(alert)
        if not res.sufficient_data:
            return res
        cov = res.coverage[-1]
        for ev in res.evaluations:
            if ev.rule is None:
                continue
            fresh = IssueAlert.objects.filter(issue=ev.issue, is_stale=False, **lookup).first()
            if fresh:
                res.existing.append(fresh)
                continue
            previous = IssueAlert.objects.filter(issue=ev.issue, **lookup).order_by("-revision").first()
            try:
                with transaction.atomic():
                    alert = IssueAlert.objects.create(
                        issue=ev.issue, **lookup, revision=(previous.revision + 1) if previous else 1,
                        detection_run=run, input_fingerprint=self.alert_fingerprint(ev.issue.pk, res.current),
                        fingerprint_format=ALERT_FINGERPRINT_FORMAT,
                        rule=ev.rule, baseline_start=res.baselines[0].start, baseline_end=res.baselines[-1].end,
                        current_count=ev.current, baseline_total=sum(ev.baseline_counts),
                        baseline_mean=ev.baseline_mean, growth_ratio=ev.growth_ratio, current_share=ev.current_share,
                        baseline_share=ev.baseline_share, current_window_volume=cov["eligible"],
                        baseline_window_volumes=[c["eligible"] for c in res.coverage[:-1]], thresholds=thresholds,
                        explanation=self.explain(ev, res))
                    evidence = (self.mentions(res.current).filter(issue=ev.issue)
                                .order_by("-message_created_at")[: self.rules["EVIDENCE_LIMIT"]])
                    alert.evidence.set(list(evidence))
                    if previous is not None and previous.is_stale and previous.superseded_by_id is None:
                        IssueAlert.objects.filter(pk=previous.pk).update(superseded_by=alert)
                res.created.append(alert)
            except IntegrityError:
                res.existing.append(IssueAlert.objects.get(issue=ev.issue, is_stale=False, **lookup))
        return res


def service_for_run(run: TrendDetectionRun) -> TrendServiceV2:
    return TrendServiceV2(run.extraction_config, Cohort.from_definition(run.cohort_definition), run.data_scope,
                          rules={**run.thresholds, "RULE_VERSION": RULE_VERSION})


def refresh_staleness() -> int:
    """Re-check fresh trend-v2 runs and alerts; mark those whose inputs changed. Returns the number marked."""
    from django.utils import timezone
    n = 0
    for run in TrendDetectionRun.objects.filter(is_stale=False).select_related("extraction_config"):
        svc = service_for_run(run)
        current, baselines = svc.windows(run.window_end)
        if svc.fingerprint(baselines + [current], run.grouping_revision) != run.input_fingerprint:
            TrendDetectionRun.objects.filter(pk=run.pk, is_stale=False).update(
                is_stale=True, stale_at=timezone.now(),
                stale_reason="inputs changed after this run (review decision, re-analysis or eligibility)")
            n += 1
        elif clusters.grouping_revision() != run.grouping_revision:  # only the run's cluster section is affected
            TrendDetectionRun.objects.filter(pk=run.pk, is_stale=False).update(
                is_stale=True, stale_at=timezone.now(), stale_reason="problem grouping changed after this run")
            n += 1
    for alert in IssueAlert.objects.filter(is_stale=False, extraction_config__isnull=False,
                                           detection_run__isnull=False).select_related("detection_run"):
        if alert.fingerprint_format != ALERT_FINGERPRINT_FORMAT:
            mark_stale(alert, "fingerprint format superseded (it covered only the current window); re-run detection")
            n += 1
            continue
        if not service_for_run(alert.detection_run)._still_valid(alert):
            mark_stale(alert, "current or baseline inputs (analyses, review decisions, eligibility) changed after "
                              "this alert was created")
            n += 1
    return n
