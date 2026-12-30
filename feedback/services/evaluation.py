"""AI evaluation against independent human labels (labelling rules: README, "Evaluation").

Configuration. A report evaluates exactly ONE explicit configuration (provider, model, prompt version and, for
analyses with an extraction-configuration identity, that identity's hash). Several identities can share one
provider/model/prompt (e.g. two validators under extract-v5); selecting by the triple alone is then AMBIGUOUS and
refused (ValueError) instead of silently picking one row. Legacy analyses (no identity) are selected by the triple
as before. Every selection is refused if it would still hold two analyses of one message.
Predictions are the stored analyses of that configuration with source=llm; another model or prompt version
(e.g. the historical gemini/extract-v1 snapshot), the mock and human corrections are never substituted.
The mock is refused outright (allow_mock exists only for a pipeline smoke test and is labelled as such).

Gold. DB gold comes from the blind labelling UI (annotators never see model output):
  * adjudicated  a manager's adjudication label (role=adjudicator) for a message whose independent
                 labels disagree; conflicting adjudications leave the message unresolved;
  * agreed       independent labels (role=annotator) that are identical (message type and issue-key set)
                 and number at least `min_annotators`;
  everything else is an unresolved disagreement and not gold. Original independent labels are kept.
  Legacy CSV gold: tweet_id, message_type, issue_keys (';'-separated).

Inter-annotator agreement (human vs human, computed from the independent labels only, i.e. BEFORE
adjudication) is reported separately from model-vs-human metrics: Cohen's kappa on message_type for ONE
named pair of distinct annotator accounts, over the held-out messages both labelled, in tweet-id order.
Without such a pair, or when chance agreement is 1, kappa is unavailable / undefined with a reason; it is
never reported as perfect agreement. (Two accounts of one person are not independent annotators; the system
cannot detect that, so it is a labelling-process rule.)

Coverage. Analyses of the configuration are read for EVERY target message (the held-out split ids), whether
or not it has gold, so failed / privacy-blocked / needs-review predictions of unlabelled messages are never
hidden. Three groups of counts, each with its own denominator (COUNT_DEFINITIONS is copied into the report):
  cohort/gold   target, imported/not_imported, gold (adjudicated / agreed / csv), gold_missing;
  predictions   for all target messages: analysed = succeeded + needs_review + failed + privacy_blocked +
                other_unusable; missing = target - analysed; usable = succeeded + needs_review (valid type);
  scored        evaluated = gold AND usable prediction (the metric sample), split by status;
                usable_without_gold; gold_not_scored = gold_failed + gold_privacy_blocked +
                gold_other_unusable + gold_no_analysis.
  coverage_of_target = evaluated/target, coverage_of_gold = evaluated/gold,
  prediction_coverage_of_target = usable/target.
  status: pending  - no gold, or no scored message (prediction counts are still reported);
          partial  - some target message lacks gold or a usable prediction;
          complete - every target message has gold AND a usable prediction of the configuration.
  Metrics are computed on scored messages only and are conditional on that coverage; failed,
  privacy-blocked and missing predictions are counted, never turned into a predicted class.
  Issue keys of a prediction depend on its acceptance semantics, exactly as the product counts them:
    * legacy configurations (no per-observation policy, extract-v1..v4): needs_review predictions keep their
      validated message type and contribute NO issue keys (they created no issue mentions);
    * policy-tracked configurations (acceptance-v1, extract-v5): the keys of the observations ACCEPTED BY THE
      AUTOMATIC POLICY are scored even when the message still needs review (they created counted mentions); pending
      and rejected observations contribute no key and are counted separately (observations_* counts), so neither
      abstentions nor partially accepted messages disappear. Later human review decisions are NOT model output and
      never change these keys.

Metrics. P/R/F1 per class with F1 = 2tp / (2tp + fp + fn) (None only when tp = fp = fn = 0); precision is
None when nothing was predicted and recall None when the class has no gold support. Macro-F1 over message
types averages the classes WITH GOLD SUPPORT among the usable predictions (a supported class that was never
predicted counts as F1 = 0). Prediction-only classes are reported per class (F1 = 0) but are outside the
macro universe; their false positives already lower the recall of the gold classes they were taken from.
Complaint detection is binary P/R/F1; categories and issue keys use multi-label micro + per-label P/R/F1;
grouping uses pairwise P/R/F1 for the model's issues (baseline) and after accepted human regrouping (hybrid).
Usage: experiment_usage = requests behind the analyses of ALL target messages (request fingerprints);
experiment_usage_scored = those behind the scored messages only; both are separate from lifetime usage.
"""
from __future__ import annotations

import csv
import itertools
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from django.core.exceptions import PermissionDenied
from django.db.models import Count

from feedback import taxonomy
from feedback.models import CustomerMessage, EvaluationLabel, IssueMention, LLMRequestLog, MessageAnalysis

VALID_KEYS = {taxonomy.issue_key(c, s) for c, d in taxonomy.CATEGORIES.items() for s in d["subtypes"]}
MACRO_POLICY = ("macro-F1 = mean F1 over message types with gold support among usable predictions; "
                "F1 = 2tp/(2tp+fp+fn); a supported class never predicted has F1 = 0; prediction-only and "
                "absent classes are excluded from the macro universe")


@dataclass
class GoldItem:
    tweet_id: int
    message_type: str
    issue_keys: set[str]
    basis: str = "csv"  # adjudicated | agreed | csv


@dataclass(frozen=True)
class EvalConfig:
    provider: str
    model_name: str
    prompt_version: str
    extraction_config_hash: str = ""  # required when several identities share provider/model/prompt

    def as_dict(self) -> dict:
        return {"provider": self.provider, "model_name": self.model_name, "prompt_version": self.prompt_version,
                "extraction_config_hash": self.extraction_config_hash}


class GoldFileError(ValueError):
    pass


# ------------------------------------------------------------------ gold sources
def load_gold(path: Path) -> list[GoldItem]:
    if not path.exists():
        raise GoldFileError(f"{path} not found")
    items = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for n, r in enumerate(csv.DictReader(f), start=2):
            mtype = (r.get("message_type") or "").strip()
            if not mtype:
                continue  # unlabeled row
            if mtype not in taxonomy.MESSAGE_TYPES:
                raise GoldFileError(f"line {n}: unknown message_type '{mtype}'")
            keys = {k.strip() for k in (r.get("issue_keys") or "").split(";") if k.strip()}
            bad = keys - VALID_KEYS
            if bad:
                raise GoldFileError(f"line {n}: unknown issue keys {sorted(bad)}")
            items.append(GoldItem(int(r["tweet_id"]), mtype, keys))
    return items


def eval_sample_ids() -> list[int]:
    """tweet_ids of the held-out evaluation sample (location: services/splits.py)."""
    from . import splits
    return splits.ids("eval")


def _drop_dev_split(items: list[GoldItem]) -> tuple[list[GoldItem], int]:
    """Developer-reviewed (development split) messages are never evaluation gold."""
    from .split_guard import dev_ids
    dev = dev_ids()
    kept = [g for g in items if g.tweet_id not in dev]
    return kept, len(items) - len(kept)


def membership_problems(items: list[GoldItem], target_ids, dev) -> list[str]:
    """Official evaluation refuses gold outside the held-out split or inside the development split."""
    target, problems = set(target_ids), []
    outside = sorted(g.tweet_id for g in items if g.tweet_id not in target)
    in_dev = sorted(g.tweet_id for g in items if g.tweet_id in dev)
    dupes = [t for t, n in Counter(g.tweet_id for g in items).items() if n > 1]
    if outside:
        problems.append(f"{len(outside)} gold item(s) are not in the held-out split (e.g. {outside[:3]}).")
    if in_dev:
        problems.append(f"{len(in_dev)} gold item(s) belong to the development split (contamination).")
    if dupes:
        problems.append(f"{len(dupes)} message(s) have more than one gold item.")
    return problems


# ------------------------------------------------------------------ labelling & adjudication
def can_label(user) -> bool:
    return bool(user and user.is_authenticated and user.has_perm("feedback.run_pipeline"))


def can_adjudicate(user) -> bool:
    return can_label(user) and user.has_perm("feedback.manage_actions")


def next_for_labelling(user) -> CustomerMessage | None:
    """Next held-out message this user has not labelled (blind: no model output is exposed)."""
    ids = eval_sample_ids()
    done = set(EvaluationLabel.objects.filter(annotator=user, role="annotator").values_list(
        "message__source_message_id", flat=True))
    for tid in ids:
        if tid not in done:
            msg = CustomerMessage.objects.filter(source_message_id=tid).first()
            if msg is not None:
                return msg
    return None


def _label_value(lab: EvaluationLabel) -> tuple[str, tuple[str, ...]]:
    return lab.message_type, tuple(sorted(lab.issue_keys))


def needs_adjudication(message: CustomerMessage) -> bool:
    """At least two independent labels from different people that disagree."""
    labs = list(EvaluationLabel.objects.filter(message=message, role="annotator"))
    return len({x.annotator_id for x in labs}) >= 2 and len({_label_value(x) for x in labs}) > 1


def adjudication_queue() -> list[CustomerMessage]:
    """Held-out messages with disagreeing independent labels and no adjudication yet (tweet-id order)."""
    from .split_guard import dev_ids
    target, dev = set(eval_sample_ids()), dev_ids()
    by_msg = defaultdict(list)
    for lab in EvaluationLabel.objects.select_related("message"):
        by_msg[lab.message_id].append(lab)
    out = []
    for labs in by_msg.values():
        msg = labs[0].message
        if msg.source_message_id not in target or msg.source_message_id in dev:
            continue
        ann = [x for x in labs if x.role == "annotator"]
        if any(x.role == "adjudicator" for x in labs) or len({x.annotator_id for x in ann}) < 2:
            continue
        if len({_label_value(x) for x in ann}) > 1:
            out.append(msg)
    return sorted(out, key=lambda m: m.source_message_id)


def save_label(user, message: CustomerMessage, message_type: str, issue_keys: list[str], notes: str = "",
               role: str = "annotator") -> EvaluationLabel:
    if not can_label(user):
        raise PermissionDenied("Labelling needs the run_pipeline permission.")
    if role not in EvaluationLabel.Role.values:
        raise ValueError("Unknown label role.")
    if role == "adjudicator" and not user.has_perm("feedback.manage_actions"):
        raise PermissionDenied("Only managers can adjudicate.")
    if message.source_message_id not in set(eval_sample_ids()):
        raise ValueError("Only messages of the held-out evaluation sample can be labelled.")
    from .split_guard import dev_ids
    if message.source_message_id in dev_ids():
        raise ValueError("Development-split messages were reviewed by developers and cannot be evaluation labels.")
    if message_type not in taxonomy.MESSAGE_TYPES:
        raise ValueError("Unknown message type.")
    keys = sorted({k for k in issue_keys if k})
    if set(keys) - VALID_KEYS:
        raise ValueError("Unknown issue key.")
    if message_type not in ("complaint", "feature_request") and keys:
        raise ValueError("Only complaints and feature requests carry issue keys.")
    if role == "adjudicator" and not needs_adjudication(message):
        raise ValueError("Adjudication is only for messages with disagreeing labels from two or more annotators.")
    label, _ = EvaluationLabel.objects.update_or_create(
        message=message, annotator=user, role=role,
        defaults={"message_type": message_type, "issue_keys": keys, "notes": notes[:500]})
    return label


# ------------------------------------------------------------------ inter-annotator agreement (human vs human)
# Stable reason codes with generic, name-free text. The full local report may add detail (e.g. which username
# has no labels) in `reason`; the publishable summary carries only `reason_code` and this text.
KAPPA_REASONS = {
    "": "",
    "no_common_messages": "the two annotators have no commonly labelled held-out messages",
    "chance_agreement_one": "chance agreement is 1 (both annotators used one identical class on every message)",
    "same_account": "the two annotators of a pair must be different accounts",
    "annotator_without_labels": "a requested annotator has no held-out labels",
    "fewer_than_two_annotators": "fewer than two independent annotators have labelled held-out messages",
    "csv_gold": "a CSV gold file holds one label per message; kappa needs independent DB labels",
}


def cohen_kappa(pairs: list[tuple[str, str]]) -> dict:
    """Cohen's kappa for paired labels. Undefined (None, with a reason) when there are no pairs or pe = 1."""
    if not pairs:
        return {"kappa": None, "status": "unavailable", "reason_code": "no_common_messages",
                "reason": KAPPA_REASONS["no_common_messages"], "n": 0}
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    out = {"n": n, "observed_agreement": round(po, 4), "expected_agreement": round(pe, 4)}
    if pe >= 1:
        return {**out, "kappa": None, "status": "undefined", "reason_code": "chance_agreement_one",
                "reason": KAPPA_REASONS["chance_agreement_one"]}
    return {**out, "kappa": round((po - pe) / (1 - pe), 4), "status": "measured", "reason_code": "", "reason": ""}


def inter_annotator_agreement(target_ids, pair: tuple[str, str] | None = None) -> dict:
    """Kappa on message_type for one pair of distinct annotators, before adjudication.

    The pair is `pair` (usernames) when given; otherwise the two annotators with the most commonly labelled
    held-out messages (ties broken by username), so the choice is deterministic and reported."""
    target = set(target_ids)
    by_user: dict[str, dict[int, str]] = defaultdict(dict)
    for lab in EvaluationLabel.objects.filter(role="annotator").select_related("annotator", "message"):
        tid = lab.message.source_message_id
        if tid in target:
            by_user[lab.annotator.username][tid] = lab.message_type
    users = sorted(by_user)
    base = {"annotators_with_labels": len(users), "pair": None}
    if pair is not None:
        a, b = pair
        if a == b:
            return {**base, "kappa": None, "status": "unavailable", "n": 0, "reason_code": "same_account",
                    "reason": KAPPA_REASONS["same_account"]}
        missing = [u for u in (a, b) if u not in by_user]
        if missing:  # usernames appear only in this local detail, never in the sanitized summary
            return {**base, "kappa": None, "status": "unavailable", "n": 0, "reason_code": "annotator_without_labels",
                    "reason": f"no held-out labels from {', '.join(missing)}"}
    elif len(users) < 2:
        return {**base, "kappa": None, "status": "unavailable", "n": 0, "reason_code": "fewer_than_two_annotators",
                "reason": KAPPA_REASONS["fewer_than_two_annotators"]}
    else:
        # combinations of the sorted names come in lexicographic order and max() keeps the first maximum
        a, b = max(itertools.combinations(users, 2), key=lambda p: len(by_user[p[0]].keys() & by_user[p[1]].keys()))
    common = sorted(by_user[a].keys() & by_user[b].keys())
    result = cohen_kappa([(by_user[a][t], by_user[b][t]) for t in common])
    return {**base, **result, "pair": [a, b], "pair_selected": "explicit" if pair else "most_common_messages"}


def gold_from_db(min_annotators: int = 1, target_ids=None, kappa_pair: tuple[str, str] | None = None
                 ) -> tuple[list[GoldItem], dict]:
    target = set(eval_sample_ids() if target_ids is None else target_ids)
    labels = defaultdict(list)
    for lab in EvaluationLabel.objects.select_related("message").order_by("created_at", "pk"):
        labels[lab.message.source_message_id].append(lab)
    items, unresolved, conflicting, adj_by_annotator, outside = [], 0, 0, 0, 0
    for tid, labs in sorted(labels.items()):
        if tid not in target:
            outside += 1
            continue
        adj = [x for x in labs if x.role == "adjudicator"]
        ann = [x for x in labs if x.role == "annotator"]
        if adj:
            if len({_label_value(x) for x in adj}) > 1:
                conflicting += 1
                continue
            adj_by_annotator += any(x.annotator_id in {y.annotator_id for y in ann} for x in adj)
            items.append(GoldItem(tid, adj[0].message_type, set(adj[0].issue_keys), "adjudicated"))
            continue
        votes = Counter(_label_value(x) for x in ann)
        if not votes:
            continue
        (mtype, keys), n = votes.most_common(1)[0]
        if len(votes) == 1 and n >= min_annotators:
            items.append(GoldItem(tid, mtype, set(keys), "agreed"))
        else:
            unresolved += 1
    items, dropped = _drop_dev_split(items)
    basis = Counter(g.basis for g in items)
    annotators = EvaluationLabel.objects.filter(role="annotator").values("annotator").distinct().count()
    return items, {
        "labelled_messages": len(labels), "labels_outside_held_out_split": outside,
        "dropped_dev_split_items": dropped, "annotators": annotators, "gold_items": len(items),
        "gold_adjudicated": basis["adjudicated"], "gold_agreed": basis["agreed"],
        "unresolved_disagreements": unresolved, "conflicting_adjudications": conflicting,
        "adjudications_by_an_original_annotator": adj_by_annotator, "min_annotators": min_annotators,
        "inter_annotator_agreement": inter_annotator_agreement(target, kappa_pair),
    }


# ------------------------------------------------------------------ metrics
def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return {"precision": _r(p), "recall": _r(r), "f1": _r(f), "tp": tp, "fp": fp, "fn": fn, "support": tp + fn}


def _r(x):
    return None if x is None else round(x, 4)


def macro_f1(per_class: dict[str, dict]) -> tuple[float | None, list[str]]:
    universe = [c for c, v in per_class.items() if v["support"] > 0]
    if not universe:
        return None, []
    return _r(sum(per_class[c]["f1"] for c in universe) / len(universe)), universe


def multilabel(gold: dict[int, set], pred: dict[int, set]) -> dict:
    per = defaultdict(lambda: [0, 0, 0])
    for tid in gold:
        g, p = gold[tid], pred.get(tid, set())
        for k in g & p:
            per[k][0] += 1
        for k in p - g:
            per[k][1] += 1
        for k in g - p:
            per[k][2] += 1
    tp, fp, fn = (sum(v[i] for v in per.values()) for i in range(3))
    return {"micro": prf(tp, fp, fn), "per_label": {k: prf(*v) for k, v in sorted(per.items())}}


def pairwise(ids: list[int], gold: dict[int, set], pred: dict[int, set]) -> dict:
    tp = fp = fn = 0
    for a, b in itertools.combinations(ids, 2):
        same_gold, same_pred = bool(gold[a] & gold[b]), bool(pred[a] & pred[b])
        tp += same_gold and same_pred
        fp += same_pred and not same_gold
        fn += same_gold and not same_pred
    return {**prf(tp, fp, fn), "messages_in_pairs": len(ids)}


def _usage(logs) -> dict:
    ok = [x for x in logs.filter(status="succeeded").values_list("latency_ms", flat=True) if x is not None]
    lat = {"n": len(ok)}
    if ok:
        lat.update(mean_ms=round(statistics.fmean(ok), 1), min_ms=min(ok), max_ms=max(ok))
    if len(ok) >= 20:
        q = statistics.quantiles(ok, n=100, method="inclusive")
        lat.update(p50_ms=round(q[49], 1), p95_ms=round(q[94], 1))
    tok = logs.filter(status="succeeded").exclude(input_tokens=None)
    cost = sum((x or 0) for x in logs.values_list("cost_usd", flat=True))
    return {"requests": logs.count(), "by_status": dict(logs.values_list("status").annotate(n=Count("id"))),
            "by_purpose": dict(logs.values_list("purpose").annotate(n=Count("id"))), "latency": lat,
            "cost_usd": str(cost),
            "mean_input_tokens": round(statistics.fmean(tok.values_list("input_tokens", flat=True)), 1) if tok else None,
            "mean_output_tokens": round(statistics.fmean([x or 0 for x in tok.values_list("output_tokens", flat=True)]), 1) if tok else None}


def usage_summary() -> dict:
    """Lifetime usage of this database (every real request ever logged), not one experiment."""
    return _usage(LLMRequestLog.objects.all())


def experiment_usage(analyses: list[MessageAnalysis], config: EvalConfig) -> dict:
    """Requests behind the selected analyses: same provider/model and request fingerprint (all attempts)."""
    fps = {a.input_fingerprint for a in analyses if a.input_fingerprint}
    logs = LLMRequestLog.objects.filter(provider=config.provider, model_name=config.model_name,
                                        request_fingerprint__in=fps)
    return {**_usage(logs), "analyses_reusing_an_earlier_result": sum(1 for a in analyses if a.reused_from_id),
            "jobs": sorted({a.job_id for a in analyses if a.job_id}),
            "imported_or_unlogged_analyses": sum(1 for a in analyses if not a.input_fingerprint)}


# ------------------------------------------------------------------ predictions of one configuration
def resolve_identity(config: EvalConfig, tweet_ids, *, allow_mock: bool = False) -> str:
    """The identity hash the selection uses ('' = legacy rows without identity). Raises ValueError for an unknown or
    inconsistent explicit identity, or for an ambiguous triple-only selection."""
    from feedback.models import ExtractionConfig
    qs = _triple_rows(config, tweet_ids, allow_mock)
    if config.extraction_config_hash:
        cfg = ExtractionConfig.objects.filter(config_hash=config.extraction_config_hash).first()
        if cfg is None:
            raise ValueError(f"Unknown extraction configuration identity {config.extraction_config_hash[:12]}.")
        if (cfg.provider, cfg.model_name, cfg.prompt_version) != (config.provider, config.model_name,
                                                                  config.prompt_version):
            raise ValueError("The extraction configuration identity does not match the requested provider/model/"
                             f"prompt ({cfg.provider}/{cfg.model_name}/{cfg.prompt_version}).")
        return cfg.config_hash
    hashes = set(qs.exclude(extraction_config=None).values_list("extraction_config__config_hash", flat=True))
    if len(hashes) > 1 or (hashes and qs.filter(extraction_config=None).exists()):
        raise ValueError(f"Ambiguous selection: {len(hashes)} extraction configuration identities"
                         f"{' and legacy rows' if qs.filter(extraction_config=None).exists() else ''} share "
                         f"{config.provider}/{config.model_name}/{config.prompt_version}; name one identity "
                         "(--extraction-config HASH).")
    return next(iter(hashes), "")


def _triple_rows(config: EvalConfig, tweet_ids, allow_mock: bool):
    qs = MessageAnalysis.objects.filter(message__source_message_id__in=list(tweet_ids), provider=config.provider,
                                        model_name=config.model_name, prompt_version=config.prompt_version)
    qs = qs if allow_mock else qs.filter(source=MessageAnalysis.Source.LLM, is_mock=False)
    return qs.exclude(source=MessageAnalysis.Source.HUMAN)


def select_predictions(config: EvalConfig, tweet_ids, *, allow_mock: bool = False) -> dict[int, MessageAnalysis]:
    """The analysis of exactly this configuration per message: legacy rows by provider/model/prompt, identity rows
    by their identity (explicit, or the single one present). Never silently collapses two rows of one message."""
    identity_hash = resolve_identity(config, tweet_ids, allow_mock=allow_mock)
    qs = _triple_rows(config, tweet_ids, allow_mock).select_related("message", "extraction_config")
    qs = qs.filter(extraction_config__config_hash=identity_hash) if identity_hash else \
        qs.filter(extraction_config=None)
    out: dict[int, MessageAnalysis] = {}
    for a in qs:
        tid = a.message.source_message_id
        if tid in out:
            raise ValueError(f"Two analyses of message {tid} match this configuration; refusing to choose one.")
        out[tid] = a
    return out


def _status(target: set[int], gold: set[int], scored: set[int]) -> tuple[str, str]:
    if not gold:
        return "pending", "no human gold labels for the target cohort yet"
    if not scored:
        return "pending", "no usable predictions of this configuration for the gold-labelled messages"
    if gold != target or scored != target:
        return "partial", (f"{len(scored)} scored messages (gold + usable prediction) of {len(target)} target "
                           "messages; metrics describe only those and are conditional on this coverage")
    return "complete", "every target message has gold and a usable prediction of this configuration"


COUNT_DEFINITIONS = {
    "target": "messages of the target cohort (held-out split ids); denominator of every *_of_target ratio",
    "imported / not_imported": "target messages present / absent as customer thread roots in this database",
    "gold": "target messages with a human gold label; gold_missing = target - gold",
    "gold_outside_target": "gold items whose message is not in the target (ignored; the command refuses them)",
    "analysed": "target messages with an analysis of exactly this configuration (with or without gold)",
    "succeeded / needs_review / failed / privacy_blocked / other_unusable":
        "status of those target analyses (failed excludes privacy_blocked; other_unusable = not failed but "
        "without a valid message type); they sum to analysed",
    "missing": "target messages without any analysis of this configuration (target - analysed)",
    "usable": "target analyses that can be scored: succeeded + needs_review with a valid message type",
    "evaluated": "scored messages = gold AND usable prediction; the sample all metrics are computed on",
    "evaluated_succeeded / evaluated_needs_review": "split of evaluated by analysis status",
    "usable_without_gold": "usable target predictions not scored because the message has no gold yet",
    "gold_not_scored": "gold - evaluated, split into gold_failed, gold_privacy_blocked, gold_other_unusable "
                       "and gold_no_analysis",
    "coverage_of_target": "evaluated / target",
    "coverage_of_gold": "evaluated / gold",
    "prediction_coverage_of_target": "usable / target",
    "complete": "every target message has gold and a usable prediction of this configuration",
    "observations_auto_accepted / _pending / _rejected": "policy-tracked configurations only: automatic observation "
        "decisions of the usable target predictions (accepted ones are the scored issue keys)",
    "messages_partially_accepted": "usable needs_review predictions with at least one automatically accepted "
                                   "observation (their accepted keys are scored)",
    "messages_unresolved_without_keys": "usable needs_review predictions with no accepted observation (scored "
                                        "with no keys; not a confirmed non-complaint)",
}


def evaluate(gold_items: list[GoldItem], config: EvalConfig, *, target_ids=None, allow_mock: bool = False) -> dict:
    """Score ONE configuration on its target cohort (see the module docstring for every denominator).

    Predictions are read for ALL target messages, so failed / privacy-blocked / needs-review predictions of
    unlabelled messages are still counted; metrics use only scored messages (gold + usable prediction)."""
    gold_ids = [g.tweet_id for g in gold_items]
    target = sorted(set(target_ids) if target_ids is not None else set(gold_ids))
    target_set = set(target)
    in_target = [g for g in gold_items if g.tweet_id in target_set]
    gold_set = {g.tweet_id for g in in_target}
    roots = set(CustomerMessage.objects.filter(source_message_id__in=target, author_role="customer",
                                               is_thread_root=True).values_list("source_message_id", flat=True))
    resolved = resolve_identity(config, target, allow_mock=allow_mock)
    analyses = select_predictions(config, target, allow_mock=allow_mock)
    reported_config = {**config.as_dict(), "extraction_config_hash": resolved,
                       "identity_selection": "explicit" if config.extraction_config_hash else
                       ("single identity present" if resolved else "legacy (no identity)")}
    is_mock_config = any(a.is_mock or a.source == MessageAnalysis.Source.MOCK for a in analyses.values())
    if not allow_mock:
        mock_only = set(MessageAnalysis.objects.filter(message__source_message_id__in=target, is_mock=True)
                        .values_list("message__source_message_id", flat=True)) - set(analyses)
        if config.provider == "mock" or (not analyses and mock_only):
            return {"status": "refused", "configuration": reported_config,
                    "reason": f"{len(mock_only)} target messages only have MOCK analyses; mock output is not AI "
                    "evaluation evidence. Analyse the evaluation sample with the real provider."}

    S = MessageAnalysis.Status

    def kind(a: MessageAnalysis) -> str:
        if a.status == S.FAILED:
            return "privacy_blocked" if a.error_code == "privacy_blocked" else "failed"
        if a.message_type not in taxonomy.MESSAGE_TYPES:
            return "other_unusable"
        return "needs_review" if a.status == S.NEEDS_REVIEW else "succeeded"

    kinds = {t: kind(a) for t, a in analyses.items()}
    usable_ids = {t for t, k in kinds.items() if k in ("succeeded", "needs_review")}
    scored = [g for g in in_target if g.tweet_id in usable_ids]
    scored_ids = {g.tweet_id for g in scored}
    by_kind = Counter(kinds.values())
    gold_kinds = Counter(kinds.get(t, "no_analysis") for t in gold_set - scored_ids)
    review = sum(1 for t in scored_ids if kinds[t] == "needs_review")
    status, reason = _status(target_set, gold_set, scored_ids)
    from feedback.models import ExtractionObservation
    tracked = [analyses[t] for t in usable_ids if analyses[t].extraction_config_id]
    auto = Counter(ExtractionObservation.objects.filter(analysis__in=tracked).values_list("auto_decision", flat=True))
    accepted_by_analysis = set(ExtractionObservation.objects.filter(analysis__in=tracked, auto_decision="accepted")
                               .values_list("analysis_id", flat=True))
    review_tracked = [a for a in tracked if a.status == S.NEEDS_REVIEW]
    counts = {
        # cohort and gold
        "target": len(target), "imported": len(roots), "not_imported": len(target_set - roots),
        "gold": len(gold_set), "gold_by_basis": dict(Counter(g.basis for g in in_target)),
        "gold_missing": len(target_set - gold_set), "gold_outside_target": len(gold_items) - len(in_target),
        # predictions of this configuration for every target message, gold or not
        "analysed": len(analyses), **{k: by_kind[k] for k in ("succeeded", "needs_review", "failed",
                                                              "privacy_blocked", "other_unusable")},
        "missing": len(target_set - set(analyses)), "usable": len(usable_ids),
        # scored = gold AND usable prediction
        "evaluated": len(scored), "evaluated_succeeded": len(scored) - review, "evaluated_needs_review": review,
        "usable_without_gold": len(usable_ids - gold_set), "gold_not_scored": len(gold_set - scored_ids),
        "gold_failed": gold_kinds["failed"], "gold_privacy_blocked": gold_kinds["privacy_blocked"],
        "gold_other_unusable": gold_kinds["other_unusable"], "gold_no_analysis": gold_kinds["no_analysis"],
        "coverage_of_target": _r(len(scored) / len(target)) if target else None,
        "coverage_of_gold": _r(len(scored) / len(gold_set)) if gold_set else None,
        "prediction_coverage_of_target": _r(len(usable_ids) / len(target)) if target else None,
        # policy-tracked predictions (acceptance-v1): partial acceptance, never silently dropped
        "policy_tracked_predictions": len(tracked),
        "observations_auto_accepted": auto["accepted"], "observations_auto_pending": auto["pending"],
        "observations_auto_rejected": auto["rejected"],
        "messages_partially_accepted": sum(1 for a in review_tracked if a.pk in accepted_by_analysis),
        "messages_unresolved_without_keys": sum(1 for a in review_tracked if a.pk not in accepted_by_analysis),
    }
    selected = sorted(analyses.values(), key=lambda a: a.message.source_message_id)
    failed = [a for a in selected if a.status == S.FAILED]
    result = {
        "status": status if not is_mock_config else "measured_with_MOCK_provider_NOT_AI_EVALUATION",
        "status_reason": reason, "configuration": reported_config, "counts": counts,
        "count_definitions": COUNT_DEFINITIONS,
        "predictions": {
            "failed_error_codes": dict(Counter(a.error_code for a in failed)),
            "provenance": [{"tweet_id": a.message.source_message_id, "analysis_id": a.pk, "status": a.status,
                            "has_gold": a.message.source_message_id in gold_set, "job_id": a.job_id,
                            "extraction_config_hash": a.extraction_config.config_hash if a.extraction_config_id
                            else "",
                            "run_id": a.run_id, "reused_from": a.reused_from_id,
                            "created_at": a.created_at.isoformat()} for a in selected]},
        "metrics_conditional_on_coverage": True,
        # every request behind the target cohort's analyses vs only those behind the scored messages
        "experiment_usage": experiment_usage(selected, config),
        "experiment_usage_scored": experiment_usage([analyses[t] for t in sorted(scored_ids)], config),
        "lifetime_usage": usage_summary(),
        "errors": [],
    }
    if not scored:
        return result

    pred_type, pred_keys, hybrid_keys = {}, {}, {}
    for g in scored:
        a = analyses[g.tweet_id]
        pred_type[g.tweet_id] = a.message_type
        if a.extraction_config_id:  # policy-tracked: automatically accepted observations, whatever the status
            auto_obs = list(a.observations.filter(auto_decision="accepted").select_related(
                "mention__issue", "mention__original_issue"))
            pred_keys[g.tweet_id] = {o.proposed_key for o in auto_obs}
            # hybrid: after accepted regrouping; a mention deactivated by an accepted merge contributes no old key
            hybrid_keys[g.tweet_id] = {(o.mention.issue.key if o.mention else o.proposed_key) for o in auto_obs
                                       if not (o.mention and o.mention.regrouped_at and not o.mention.is_active)}
            continue
        mentions = list(IssueMention.objects.filter(analysis=a).select_related("issue", "original_issue"))
        # baseline = issue the model chose; hybrid = after accepted regrouping (active mentions only)
        pred_keys[g.tweet_id] = {(m.original_issue or m.issue).key for m in mentions}
        # a mention deactivated by an accepted merge no longer contributes its old key
        hybrid_keys[g.tweet_id] = {m.issue.key for m in mentions if not (m.regrouped_at and not m.is_active)}
    gold_type = {g.tweet_id: g.message_type for g in scored}
    gold_keys = {g.tweet_id: g.issue_keys for g in scored}

    tp = sum(1 for t in gold_type if gold_type[t] == "complaint" and pred_type[t] == "complaint")
    fp = sum(1 for t in gold_type if gold_type[t] != "complaint" and pred_type[t] == "complaint")
    fn = sum(1 for t in gold_type if gold_type[t] == "complaint" and pred_type[t] != "complaint")
    labels = list(taxonomy.MESSAGE_TYPES)
    confusion = {g: {p: 0 for p in labels} for g in labels}
    for t in gold_type:
        confusion[gold_type[t]][pred_type[t]] += 1
    per_type = {}
    for lab in labels:
        ltp = confusion[lab][lab]
        lfp = sum(confusion[g][lab] for g in labels if g != lab)
        lfn = sum(confusion[lab][p] for p in labels if p != lab)
        per_type[lab] = prf(ltp, lfp, lfn)
    macro, universe = macro_f1(per_type)
    accuracy = sum(confusion[lab][lab] for lab in labels) / len(scored)
    cat = lambda keys: {k.split(".")[0] for k in keys}  # noqa: E731
    gp = [g.tweet_id for g in scored if g.issue_keys or pred_keys[g.tweet_id] or hybrid_keys[g.tweet_id]]
    texts = dict(CustomerMessage.objects.filter(source_message_id__in=list(gold_type))
                 .values_list("source_message_id", "text"))
    for g in scored:
        t = g.tweet_id
        if gold_type[t] != pred_type[t] or gold_keys[t] != pred_keys[t]:
            result["errors"].append({
                "tweet_id": t, "gold_type": gold_type[t], "pred_type": pred_type[t],
                "gold_keys": ";".join(sorted(gold_keys[t])), "pred_keys": ";".join(sorted(pred_keys[t])),
                "analysis_status": analyses[t].status, "review_reasons": "; ".join(analyses[t].review_reasons),
                "text": texts.get(t, "")})
    result.update({
        "complaint_detection": prf(tp, fp, fn),
        "message_type": {"accuracy": _r(accuracy), "macro_f1": macro, "macro_f1_classes": universe,
                         "macro_f1_policy": MACRO_POLICY, "per_class": per_type,
                         "confusion_matrix": {"rows_gold_cols_pred": confusion}},
        "category_extraction": multilabel({t: cat(k) for t, k in gold_keys.items()},
                                          {t: cat(k) for t, k in pred_keys.items()}),
        "issue_extraction": multilabel(gold_keys, pred_keys),
        "grouping_pairwise": pairwise(gp, gold_keys, pred_keys),
        "grouping_pairwise_hybrid": pairwise(gp, gold_keys, hybrid_keys),
    })
    return result


SUMMARY_KEYS = ("status", "status_reason", "official", "configuration", "is_current_configuration", "counts",
                "count_definitions", "metrics_conditional_on_coverage", "complaint_detection", "category_extraction",
                "issue_extraction", "grouping_pairwise", "grouping_pairwise_hybrid", "generated_at")


def sanitized_summary(result: dict) -> dict:
    """Aggregate-only view safe to publish: no message text, ids, per-message rows or annotator names."""
    out = {k: result[k] for k in SUMMARY_KEYS if k in result}
    for k in ("issue_extraction", "category_extraction"):
        if k in out:
            out[k] = {"micro": out[k]["micro"]}
    if "message_type" in result:
        out["message_type"] = {k: v for k, v in result["message_type"].items() if k != "confusion_matrix"}
    usage = result.get("experiment_usage")
    if usage:
        out["experiment_usage"] = {k: usage[k] for k in ("requests", "by_status", "latency", "cost_usd",
                                                         "mean_input_tokens", "mean_output_tokens")}
    agreement = (result.get("agreement") or {}).get("inter_annotator_agreement")
    if agreement:
        # never copy `reason`: it may name annotators; publish the stable code and its generic text instead
        code = agreement.get("reason_code") or ""
        out["inter_annotator_agreement"] = {
            **{k: agreement.get(k) for k in ("status", "kappa", "n", "observed_agreement")},
            "reason_code": code if code in KAPPA_REASONS else "unknown",
            "reason": KAPPA_REASONS.get(code, "kappa unavailable")}
    if "splits" in result:
        out["splits"] = {k: {"sha256": v["sha256"], "count": v["count"], "ids_sha256": v["ids_sha256"]}
                         for k, v in result["splits"]["files"].items()}
    return out
