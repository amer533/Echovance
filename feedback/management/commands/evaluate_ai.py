import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from feedback.ai import extraction
from feedback.services import split_guard, splits
from feedback.services.evaluation import (KAPPA_REASONS, EvalConfig, GoldFileError, evaluate, gold_from_db,
                                          load_gold, membership_problems, sanitized_summary, usage_summary)


class Command(BaseCommand):
    help = ("Compare the analyses of ONE explicit provider/model/prompt-version with independent human labels for "
            "the held-out split; writes results JSON (+ error CSV with message text, kept out of git). Sends nothing.")

    def add_arguments(self, parser):
        parser.add_argument("--provider", required=True, help="Provider of the predictions, e.g. openai")
        parser.add_argument("--model", required=True, help="Model name exactly as stored, e.g. gpt-4o-mini")
        parser.add_argument("--prompt-version", required=True, help="Prompt version, e.g. extract-v2")
        parser.add_argument("--extraction-config", default="", metavar="HASH",
                            help="Extraction-configuration identity hash (required when several identities share "
                                 "provider/model/prompt; see /api/extraction-configs/)")
        parser.add_argument("--gold-source", choices=["db", "csv"], default="db",
                            help="db = blind-labelling UI labels (default); csv = --gold file")
        parser.add_argument("--min-annotators", type=int, default=1,
                            help="DB gold: identical independent labels needed when there is no adjudication")
        parser.add_argument("--kappa-annotators", metavar="USER_A,USER_B",
                            help="Annotator pair for Cohen's kappa (default: the pair with most common messages)")
        parser.add_argument("--gold", default="data/eval/eval_labels.csv")
        parser.add_argument("--custom-cohort", action="store_true",
                            help="Allow split sizes/ids other than the published 200/50 (synthetic tests); "
                                 "the report is marked official=false")
        parser.add_argument("--out", default="docs/results/evaluation_results.json")
        parser.add_argument("--summary-out", help="Also write an aggregate-only summary (no ids, text or names)")
        parser.add_argument("--errors", default="data/eval/evaluation_errors.csv",
                            help="Disagreements incl. message text (kept out of git)")
        parser.add_argument("--allow-mock", action="store_true",
                            help="Pipeline smoke test only; output is labelled NOT AI EVALUATION")

    def handle(self, provider, model, prompt_version, gold_source, min_annotators, kappa_annotators, gold,
               custom_cohort, out, summary_out, errors, allow_mock, extraction_config="", **opts):
        config = EvalConfig(provider.strip(), model.strip(), prompt_version.strip(), extraction_config.strip())
        from feedback.ai import identity
        current = EvalConfig(settings.LLM["PROVIDER"], settings.LLM["OPENAI_MODEL"], extraction.PROMPT_VERSION,
                             identity.config_hash(identity.definition(settings.LLM["PROVIDER"],
                                                                      settings.LLM["OPENAI_MODEL"])))
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        base = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "configuration": config.as_dict(),
                "is_current_configuration": (
                    (config.provider, config.model_name, config.prompt_version)
                    == (current.provider, current.model_name, current.prompt_version)
                    and config.extraction_config_hash in ("", current.extraction_config_hash)),
                "current_configuration": current.as_dict(), "official": not custom_cohort and not allow_mock}

        def stop(status, reason, **extra):
            out_path.write_text(json.dumps({**base, "status": status, "reason": reason, **extra}, indent=2),
                                encoding="utf-8")
            raise CommandError(f"{status}: {reason} (written to {out_path})")

        pair = None
        if kappa_annotators:
            pair = tuple(x.strip() for x in kappa_annotators.split(","))
            if len(pair) != 2 or not all(pair):
                raise CommandError("--kappa-annotators needs exactly two usernames: USER_A,USER_B")
        try:
            manifest = splits.official_manifest(custom=custom_cohort)
        except splits.SplitError as exc:
            stop("invalid", str(exc))
        base["splits"] = manifest
        target = splits.ids("eval", required=True)
        dev = set(splits.ids("dev", required=True))

        integrity = split_guard.integrity_report(split_guard.current_prompts())
        base["prompt_integrity"] = integrity
        if config.prompt_version == extraction.PROMPT_VERSION and not integrity["ok"]:
            stop("invalid", "The current prompt shares text with a dataset split (few-shot leakage).")

        if gold_source == "db":
            items, agreement = gold_from_db(min_annotators, target_ids=target, kappa_pair=pair)
            problems = []
            if agreement["labels_outside_held_out_split"]:
                problems.append(f"{agreement['labels_outside_held_out_split']} labelled message(s) are not in the "
                                "held-out split.")
            if agreement["dropped_dev_split_items"]:
                problems.append(f"{agreement['dropped_dev_split_items']} gold item(s) belong to the development split.")
        else:
            try:
                items = load_gold(Path(gold))
            except GoldFileError as exc:
                stop("pending", f"No usable human labels: {exc}")
            agreement = {"source_file": gold, "inter_annotator_agreement": {
                "status": "unavailable", "kappa": None, "n": 0, "reason_code": "csv_gold",
                "reason": KAPPA_REASONS["csv_gold"]}}
            problems = membership_problems(items, target, dev)
        if problems:
            stop("invalid", " ".join(problems), agreement=agreement)
        base.update(gold_source=gold_source if gold_source == "db" else gold, agreement=agreement)

        try:
            result = {**base, **evaluate(items, config, target_ids=target, allow_mock=allow_mock)}
        except ValueError as exc:  # unknown, inconsistent or ambiguous configuration identity
            stop("invalid", str(exc))
        if not items:
            result["lifetime_usage"] = usage_summary()
        err_rows = result.pop("errors", [])
        if err_rows:
            Path(errors).parent.mkdir(parents=True, exist_ok=True)
            with open(errors, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(err_rows[0]))
                w.writeheader()
                w.writerows(err_rows)
        result["disagreements"] = len(err_rows)
        out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        if summary_out:
            Path(summary_out).parent.mkdir(parents=True, exist_ok=True)
            Path(summary_out).write_text(json.dumps(sanitized_summary(result), indent=2), encoding="utf-8")
        brief = {k: result.get(k) for k in ("status", "status_reason", "official", "configuration", "counts")}
        brief["kappa"] = (agreement.get("inter_annotator_agreement") or {}).get("kappa")
        self.stdout.write(json.dumps(brief, indent=2))
        if result.get("status") == "refused":
            self.stdout.write(self.style.WARNING(result.get("reason", "")))
        self.stdout.write(f"Full results: {out_path}; disagreements: {errors if err_rows else 'none'}")
