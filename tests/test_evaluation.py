"""Evaluation correctness: configuration identity, coverage/status, F1 and macro policy, Cohen's kappa, gold rules.

All messages and labels are synthetic.
"""
from datetime import datetime, timezone

import pytest
from django.core.exceptions import PermissionDenied

from feedback.models import EvaluationLabel, MessageAnalysis
from feedback.services import evaluation
from feedback.services.evaluation import (EvalConfig, GoldFileError, GoldItem, cohen_kappa, evaluate, load_gold,
                                          macro_f1, prf)
from tests import factories

pytestmark = pytest.mark.django_db
T = datetime(2017, 10, 10, tzinfo=timezone.utc)
CHARGE, CRASH = "billing_subscription.unexpected_charge", "application_errors.app_crash"
CFG = EvalConfig("test", "t", "v")  # the configuration tests/factories.analysed_message stores


def test_prf_math_and_zero_division():
    assert prf(8, 2, 2) == {"precision": 0.8, "recall": 0.8, "f1": 0.8, "tp": 8, "fp": 2, "fn": 2, "support": 10}
    assert prf(0, 0, 0)["precision"] is None and prf(0, 0, 0)["f1"] is None
    assert prf(0, 3, 2)["f1"] == 0.0


def test_f1_is_zero_for_a_supported_class_that_was_never_predicted():
    r = prf(0, 0, 3)  # gold support, no predicted positives: precision undefined, F1 still 0
    assert r["precision"] is None and r["recall"] == 0.0 and r["f1"] == 0.0
    assert prf(2, 1, 0)["f1"] == 0.8  # 2*2 / (2*2 + 1 + 0)


def _predict(keys, mtype=None, mock=False, status=None, error_code=""):
    m = factories.analysed_message(factories.batch(), T, keys)
    a = m.analyses.get()
    a.is_mock = mock
    if mtype:
        a.message_type = mtype
    if status:
        a.status, a.error_code = status, error_code
    a.save()
    return m.source_message_id


def test_macro_f1_regression_gold_supported_universe():
    """gold [complaint, question], predictions [question, question] -> macro-F1 0.3333 (not 0.6667)."""
    a, b = _predict((), mtype="question"), _predict((), mtype="question")
    r = evaluate([GoldItem(a, "complaint", set()), GoldItem(b, "question", set())], CFG)
    mt = r["message_type"]
    assert mt["per_class"]["complaint"]["f1"] == 0.0 and mt["per_class"]["complaint"]["precision"] is None
    assert mt["per_class"]["question"]["f1"] == 0.6667
    assert mt["macro_f1_classes"] == ["complaint", "question"] and mt["macro_f1"] == 0.3333


def test_absent_and_prediction_only_classes_are_outside_the_macro_universe():
    per = {"complaint": prf(1, 0, 1), "praise": prf(0, 1, 0), "question": prf(0, 0, 0)}
    assert per["praise"]["f1"] == 0.0 and per["praise"]["recall"] is None  # prediction-only: reported
    assert per["question"]["f1"] is None                                    # absent: undefined
    assert macro_f1(per) == (0.6667, ["complaint"])
    assert macro_f1({"question": prf(0, 0, 0)}) == (None, [])


def test_evaluate_metrics_against_gold():
    a = _predict((CHARGE,))            # correct
    b = _predict((CHARGE, CRASH))      # one extra key
    c = _predict((), mtype="question")  # missed complaint
    d = _predict((CRASH,))             # gold says praise -> false positive complaint
    gold = [GoldItem(a, "complaint", {CHARGE}), GoldItem(b, "complaint", {CHARGE}),
            GoldItem(c, "complaint", {CRASH}), GoldItem(d, "praise", set()), GoldItem(999, "question", set())]
    r = evaluate(gold, CFG)
    assert r["counts"]["evaluated"] == 4 and r["counts"]["missing"] == 1 and r["status"] == "partial"
    assert r["complaint_detection"] == prf(2, 1, 1)
    assert r["message_type"]["confusion_matrix"]["rows_gold_cols_pred"]["complaint"]["question"] == 1
    assert r["issue_extraction"]["micro"] == prf(2, 2, 1)
    # pairs among a,b,c,d: gold-same = (a,b); pred-same = (a,b), (b,d)
    assert r["grouping_pairwise"]["tp"] == 1 and r["grouping_pairwise"]["fp"] == 1 and r["grouping_pairwise"]["fn"] == 0
    assert len(r["errors"]) == 3


def test_mock_predictions_are_refused():
    a = _predict((CHARGE,), mock=True)
    assert evaluate([GoldItem(a, "complaint", {CHARGE})], CFG)["status"] == "refused"
    assert "NOT_AI" in evaluate([GoldItem(a, "complaint", {CHARGE})], CFG, allow_mock=True)["status"]
    assert evaluate([GoldItem(a, "complaint", {CHARGE})], EvalConfig("mock", "keyword-rules", "v"))["status"] == "refused"


def test_gold_file_validation(tmp_path):
    p = tmp_path / "g.csv"
    p.write_text("tweet_id,message_type,issue_keys\n1,complaint,billing_subscription.refund_request\n2,,\n",
                 encoding="utf-8")
    assert [g.tweet_id for g in load_gold(p)] == [1]  # unlabeled rows skipped
    p.write_text("tweet_id,message_type,issue_keys\n1,complaint,made.up\n", encoding="utf-8")
    with pytest.raises(GoldFileError):
        load_gold(p)
    with pytest.raises(GoldFileError):
        load_gold(tmp_path / "missing.csv")


def test_needs_review_counts_as_no_aspects():
    a = _predict((CHARGE,))
    MessageAnalysis.objects.filter(message__source_message_id=a).update(status="needs_review")
    r = evaluate([GoldItem(a, "complaint", {CHARGE})], CFG)
    assert r["counts"]["needs_review"] == 1 and r["counts"]["evaluated"] == 1 and r["counts"]["succeeded"] == 0


# ------------------------------------------------------------------ configuration identity
def test_only_the_selected_configuration_is_evaluated():
    """Another model/prompt (e.g. a historical gemini/extract-v1 result) and human corrections never substitute."""
    tid = _predict((CHARGE,))
    msg = MessageAnalysis.objects.get(message__source_message_id=tid).message
    MessageAnalysis.objects.create(message=msg, provider="gemini", model_name="gemini-x", prompt_version="extract-v1",
                                   is_mock=False, source="llm", status="succeeded", message_type="question")
    MessageAnalysis.objects.create(message=msg, provider="human", model_name="user-1", prompt_version="v",
                                   is_mock=False, source="human", status="succeeded", message_type="praise")
    gold = [GoldItem(tid, "complaint", {CHARGE})]
    r = evaluate(gold, CFG)
    assert r["configuration"] == {"provider": "test", "model_name": "t", "prompt_version": "v",
                                  "extraction_config_hash": "", "identity_selection": "legacy (no identity)"}
    assert r["message_type"]["confusion_matrix"]["rows_gold_cols_pred"]["complaint"]["complaint"] == 1
    assert [p["tweet_id"] for p in r["predictions"]["provenance"]] == [tid]
    other = evaluate(gold, EvalConfig("openai", "gpt-4o-mini", "extract-v2"))
    assert other["status"] == "pending" and other["counts"]["missing"] == 1 and "message_type" not in other
    assert evaluate(gold, EvalConfig("human", "user-1", "v"))["status"] == "pending"  # corrections are not AI


# ------------------------------------------------------------------ coverage and status
def test_failures_are_counted_never_turned_into_a_class():
    ok = _predict((CHARGE,))
    failed = _predict((), status="failed", error_code="invalid_request")
    blocked = _predict((), status="failed", error_code="privacy_blocked")
    gold = [GoldItem(t, "complaint", {CHARGE}) for t in (ok, failed, blocked)] + [GoldItem(12345, "question", set())]
    r = evaluate(gold, CFG, target_ids=[ok, failed, blocked, 12345, 67890])
    c = r["counts"]
    assert (c["target"], c["gold"], c["gold_missing"], c["evaluated"]) == (5, 4, 1, 1)
    assert (c["failed"], c["privacy_blocked"], c["missing"], c["not_imported"]) == (1, 1, 2, 2)
    assert (c["gold_failed"], c["gold_privacy_blocked"], c["gold_no_analysis"], c["gold_not_scored"]) == (1, 1, 1, 3)
    assert c["coverage_of_target"] == 0.2 and c["coverage_of_gold"] == 0.25 and r["status"] == "partial"
    assert r["predictions"]["failed_error_codes"] == {"invalid_request": 1, "privacy_blocked": 1}
    matrix = r["message_type"]["confusion_matrix"]["rows_gold_cols_pred"]
    assert sum(sum(row.values()) for row in matrix.values()) == 1  # only the usable prediction


FIVE = ("succeeded", "succeeded", "needs_review", "failed", "privacy_blocked")


def _five_targets():
    ids = []
    for st in FIVE:
        failed = st in ("failed", "privacy_blocked")
        ids.append(_predict((CHARGE,), status="failed" if failed else st,
                            error_code="privacy_blocked" if st == "privacy_blocked" else
                            ("invalid_request" if failed else "")))
    return ids


def _prediction_counts(c):
    return tuple(c[k] for k in ("analysed", "succeeded", "needs_review", "failed", "privacy_blocked", "missing",
                                "usable"))


def test_target_predictions_are_counted_without_gold():
    """Regression: predictions of unlabelled targets used to vanish (failed=0, privacy_blocked=0, needs_review=0)."""
    ids = _five_targets()
    r = evaluate([], CFG, target_ids=ids)  # zero gold
    c = r["counts"]
    assert r["status"] == "pending" and "no human gold" in r["status_reason"]
    assert _prediction_counts(c) == (5, 2, 1, 1, 1, 0, 3)
    assert (c["gold"], c["evaluated"], c["usable_without_gold"], c["coverage_of_target"]) == (0, 0, 3, 0.0)
    assert c["prediction_coverage_of_target"] == 0.6 and c["coverage_of_gold"] is None
    assert r["predictions"]["failed_error_codes"] == {"invalid_request": 1, "privacy_blocked": 1}
    assert [p["status"] for p in r["predictions"]["provenance"]] == ["succeeded", "succeeded", "needs_review",
                                                                     "failed", "failed"]
    assert "message_type" not in r


def test_partial_gold_scores_only_the_intersection_but_counts_every_target():
    ids = _five_targets()
    r = evaluate([GoldItem(ids[0], "complaint", {CHARGE})], CFG, target_ids=ids)
    c = r["counts"]
    assert r["status"] == "partial"
    assert _prediction_counts(c) == (5, 2, 1, 1, 1, 0, 3)  # not 0/0/0 for the unlabelled targets
    assert (c["gold"], c["gold_missing"], c["evaluated"], c["evaluated_succeeded"]) == (1, 4, 1, 1)
    assert (c["usable_without_gold"], c["gold_not_scored"], c["coverage_of_target"], c["coverage_of_gold"]) == (
        2, 0, 0.2, 1.0)
    matrix = r["message_type"]["confusion_matrix"]["rows_gold_cols_pred"]
    assert sum(sum(row.values()) for row in matrix.values()) == 1  # metrics on gold AND usable only
    assert [p["has_gold"] for p in r["predictions"]["provenance"]] == [True, False, False, False, False]


def test_complete_needs_all_gold_and_all_usable_predictions():
    ids = _five_targets()
    gold = [GoldItem(t, "complaint", {CHARGE}) for t in ids]
    r = evaluate(gold, CFG, target_ids=ids)
    c = r["counts"]
    assert r["status"] == "partial" and c["evaluated"] == 3 and c["evaluated_needs_review"] == 1
    assert (c["gold_failed"], c["gold_privacy_blocked"], c["gold_not_scored"], c["usable_without_gold"]) == (1, 1, 2, 0)
    MessageAnalysis.objects.update(status="succeeded", error_code="")
    assert evaluate(gold, CFG, target_ids=ids)["status"] == "complete"
    assert evaluate(gold[1:], CFG, target_ids=ids)["status"] == "partial"  # one target without gold
    extra = factories.message(text="target without analysis").source_message_id
    r = evaluate(gold, CFG, target_ids=ids + [extra])
    assert r["status"] == "partial" and r["counts"]["missing"] == 1


def test_status_pending_partial_complete():
    a, b = _predict((CHARGE,)), _predict((CHARGE,))
    gold = [GoldItem(a, "complaint", {CHARGE}), GoldItem(b, "complaint", {CHARGE})]
    assert evaluate([], CFG, target_ids=[a, b])["status"] == "pending"
    MessageAnalysis.objects.filter(message__source_message_id__in=[a, b]).update(status="failed")
    assert evaluate(gold, CFG, target_ids=[a, b])["status"] == "pending"  # zero usable predictions
    MessageAnalysis.objects.filter(message__source_message_id=a).update(status="succeeded")
    assert evaluate(gold, CFG, target_ids=[a, b])["status"] == "partial"
    MessageAnalysis.objects.update(status="succeeded")
    assert evaluate(gold, CFG, target_ids=[a, b])["status"] == "complete"
    assert evaluate(gold[:1], CFG, target_ids=[a, b])["status"] == "partial"  # gold missing for b


def test_experiment_usage_is_scoped_to_the_selected_analyses():
    from feedback.models import LLMRequestLog
    a = _predict((CHARGE,))
    MessageAnalysis.objects.filter(message__source_message_id=a).update(input_fingerprint="f" * 64)
    for fp in ("f" * 64, "0" * 64):  # one request of this experiment, one unrelated
        LLMRequestLog.objects.create(provider="test", model_name="t", purpose="message_extraction",
                                     request_fingerprint=fp, status="succeeded", input_tokens=10, output_tokens=5)
    r = evaluate([GoldItem(a, "complaint", {CHARGE})], CFG)
    assert r["experiment_usage"]["requests"] == 1 and r["lifetime_usage"]["requests"] == 2
    b = _predict((CHARGE,))  # an unlabelled target: its request is target usage, not scored usage
    MessageAnalysis.objects.filter(message__source_message_id=b).update(input_fingerprint="0" * 64)
    r = evaluate([GoldItem(a, "complaint", {CHARGE})], CFG, target_ids=[a, b])
    assert r["experiment_usage"]["requests"] == 2 and r["experiment_usage_scored"]["requests"] == 1


def test_sanitized_summary_has_no_text_ids_or_names():
    a = _predict((), mtype="question")
    r = evaluate([GoldItem(a, "complaint", set())], CFG)
    r["agreement"] = {"inter_annotator_agreement": {"status": "measured", "kappa": 0.5, "n": 4, "pair": ["x", "y"],
                                                    "reason": "", "observed_agreement": 0.75}}
    text = str(evaluation.sanitized_summary(r))
    assert "synthetic complaint text" not in text and str(a) not in text and "'x'" not in text
    assert "macro_f1" in text and "provenance" not in text and "confusion_matrix" not in text


def test_sanitized_summary_never_leaks_annotator_names_from_an_unavailable_reason(labelled, analyst):
    """Regression: a missing named annotator's username was copied from `reason` into the public summary."""
    _labels(analyst, labelled, ["complaint", "question", "praise", "other"])
    a = _predict((), mtype="question")
    _, info = evaluation.gold_from_db(kappa_pair=("ana", "carol.secret-annotator"))
    k = info["inter_annotator_agreement"]
    assert k["reason_code"] == "annotator_without_labels" and "carol.secret-annotator" in k["reason"]  # local only
    r = {**evaluate([GoldItem(a, "complaint", set())], CFG), "agreement": info}
    summary = evaluation.sanitized_summary(r)
    text = str(summary)
    assert "carol.secret-annotator" not in text and "'ana'" not in text
    assert summary["inter_annotator_agreement"] == {
        "status": "unavailable", "kappa": None, "n": 0, "observed_agreement": None,
        "reason_code": "annotator_without_labels", "reason": "a requested annotator has no held-out labels"}
    # an unrecognised code is never echoed through
    r["agreement"] = {"inter_annotator_agreement": {"status": "unavailable", "reason_code": "x by bob",
                                                    "reason": "bob"}}
    assert evaluation.sanitized_summary(r)["inter_annotator_agreement"]["reason_code"] == "unknown"
    assert "bob" not in str(evaluation.sanitized_summary(r))


# ------------------------------------------------------------------ Cohen's kappa (human vs human)
def test_kappa_undefined_when_chance_agreement_is_one():
    r = cohen_kappa([("complaint", "complaint")] * 3)
    assert r["kappa"] is None and r["status"] == "undefined" and r["observed_agreement"] == 1.0
    assert cohen_kappa([])["status"] == "unavailable"
    assert cohen_kappa([("complaint", "complaint"), ("question", "question")])["kappa"] == 1.0


@pytest.fixture
def labelled(monkeypatch):
    msgs = [factories.message(text=f"held-out {i}") for i in range(4)]
    ids = [m.source_message_id for m in msgs]
    monkeypatch.setattr(evaluation, "eval_sample_ids", lambda: ids)
    return msgs


def _labels(user, msgs, types):
    for m, t in zip(msgs, types):
        if t:
            evaluation.save_label(user, m, t, [])


def test_kappa_unavailable_with_one_annotator(labelled, analyst):
    _labels(analyst, labelled, ["complaint", "question", "praise", "other"])
    _, info = evaluation.gold_from_db()
    k = info["inter_annotator_agreement"]
    assert k["kappa"] is None and k["status"] == "unavailable" and "fewer than two" in k["reason"]
    assert info["gold_items"] == 4 and info["gold_agreed"] == 4  # one annotator, min_annotators=1


def test_kappa_uses_one_consistent_pair_in_tweet_order(labelled, analyst, manager):
    third = factories.user("zed", "Analysts")
    _labels(analyst, labelled, ["complaint", "question", "complaint", "praise"])
    _labels(manager, labelled, ["complaint", "question", "question", None])   # 3 common with ana
    _labels(third, labelled, ["complaint", None, None, None])                 # 1 common with each
    _, info = evaluation.gold_from_db()
    k = info["inter_annotator_agreement"]
    assert k["pair"] == ["ana", "mgr"] and k["n"] == 3 and k["pair_selected"] == "most_common_messages"
    # pairs (complaint,complaint), (question,question), (complaint,question): po=2/3, pe=(2*1+1*2)/9
    assert k["kappa"] == round((2 / 3 - 4 / 9) / (1 - 4 / 9), 4)
    k2 = evaluation.inter_annotator_agreement([m.source_message_id for m in labelled], ("ana", "zed"))
    assert k2["pair"] == ["ana", "zed"] and k2["n"] == 1 and k2["status"] == "undefined"
    bad = evaluation.inter_annotator_agreement([m.source_message_id for m in labelled], ("ana", "nobody"))
    assert bad["status"] == "unavailable" and "nobody" in bad["reason"]
    assert bad["reason_code"] == "annotator_without_labels" and k["reason_code"] == ""
    assert k2["reason_code"] == "chance_agreement_one"


def test_kappa_is_computed_before_adjudication(labelled, analyst, manager):
    _labels(analyst, labelled[:2], ["complaint", "question"])
    _labels(manager, labelled[:2], ["question", "question"])
    before = evaluation.gold_from_db()[1]["inter_annotator_agreement"]
    evaluation.save_label(manager, labelled[0], "complaint", [], role="adjudicator")
    gold, info = evaluation.gold_from_db()
    assert info["inter_annotator_agreement"] == before and info["gold_adjudicated"] == 1
    assert info["adjudications_by_an_original_annotator"] == 1


# ------------------------------------------------------------------ adjudication rules
def test_adjudication_only_for_disagreements_and_by_managers(labelled, analyst, manager):
    with pytest.raises(ValueError, match="disagreeing labels"):
        evaluation.save_label(manager, labelled[0], "complaint", [], role="adjudicator")
    _labels(analyst, labelled[:2], ["complaint", "question"])
    _labels(manager, labelled[:2], ["complaint", "praise"])
    assert evaluation.adjudication_queue() == [labelled[1]]
    with pytest.raises(ValueError, match="disagreeing labels"):  # agreed message needs no adjudication
        evaluation.save_label(manager, labelled[0], "question", [], role="adjudicator")
    with pytest.raises(PermissionDenied):
        evaluation.save_label(analyst, labelled[1], "question", [], role="adjudicator")
    with pytest.raises(ValueError, match="role"):
        evaluation.save_label(manager, labelled[1], "question", [], role="boss")
    evaluation.save_label(manager, labelled[1], "question", [], role="adjudicator")
    assert evaluation.adjudication_queue() == []
    assert EvaluationLabel.objects.filter(message=labelled[1], role="annotator").count() == 2


def test_conflicting_adjudications_leave_the_message_unresolved(labelled, analyst, manager):
    other_mgr = factories.user("mgr2", "Managers")
    _labels(analyst, labelled[:1], ["complaint"])
    _labels(manager, labelled[:1], ["question"])
    evaluation.save_label(manager, labelled[0], "complaint", [], role="adjudicator")
    evaluation.save_label(other_mgr, labelled[0], "question", [], role="adjudicator")
    gold, info = evaluation.gold_from_db()
    assert gold == [] and info["conflicting_adjudications"] == 1


def test_labels_outside_the_held_out_split_are_reported(labelled, analyst, monkeypatch):
    _labels(analyst, labelled[:2], ["complaint", "question"])
    monkeypatch.setattr(evaluation, "eval_sample_ids", lambda: [labelled[0].source_message_id])
    gold, info = evaluation.gold_from_db()
    assert [g.tweet_id for g in gold] == [labelled[0].source_message_id]
    assert info["labels_outside_held_out_split"] == 1


def test_membership_problems():
    items = [GoldItem(1, "question", set()), GoldItem(2, "question", set()), GoldItem(2, "praise", set()),
             GoldItem(9, "question", set())]
    problems = " ".join(evaluation.membership_problems(items, target_ids=[1, 2], dev={1}))
    assert "not in the held-out split" in problems and "development split" in problems and "more than one" in problems
    assert evaluation.membership_problems(items[:2], target_ids=[1, 2], dev=set()) == []
