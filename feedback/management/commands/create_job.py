import hashlib
import json
import random
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from feedback.ai.client import LLMConfigError
from feedback.services import jobs, splits
from feedback.services.actions import ActionError
from feedback.services.evaluation import eval_sample_ids


def read_cohort_file(path: Path) -> list[int]:
    """Tweet ids from a cohort manifest (JSON object with "tweet_ids", or a JSON list) or a text file with one
    id per line ('#' starts a comment)."""
    if not path.exists():
        raise CommandError(f"Cohort file {path} not found.")
    raw = path.read_text(encoding="utf-8")
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(raw)
            values = data["tweet_ids"] if isinstance(data, dict) else data
        else:
            values = [ln.split("#", 1)[0].strip() for ln in raw.splitlines()]
            values = [v for v in values if v]
        ids = [int(v) for v in values]
    except (ValueError, KeyError, TypeError) as exc:
        raise CommandError(f"Cohort file {path} is malformed: {exc}") from None
    if not ids:
        raise CommandError(f"Cohort file {path} lists no message ids.")
    return ids


class Command(BaseCommand):
    help = ("Create a DRAFT analysis job (sends nothing). A manager must authorise it in the UI/API before "
            "`process_jobs` runs it.")

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True, help="Username of the creator (needs run_pipeline)")
        parser.add_argument("--selection", choices=["pending", "promote_mock", "retry_failed", "message_ids"],
                            default="message_ids")
        parser.add_argument("--max-messages", type=int, default=20)
        sel = parser.add_mutually_exclusive_group()
        sel.add_argument("--eval-sample", type=int, metavar="N",
                         help="N messages of the held-out evaluation split (seeded random); fails if fewer exist")
        sel.add_argument("--eval-all", action="store_true",
                         help="All messages of the official held-out split (200); fails unless every one is imported")
        sel.add_argument("--dev-sample", type=int, metavar="N",
                         help="Use N previously unused messages from the 50-message DEVELOPMENT split")
        sel.add_argument("--message-ids-file", type=Path, metavar="PATH",
                         help="Explicit cohort: JSON manifest with \"tweet_ids\" or a text file of ids; held-out "
                              "ids are refused (use --eval-all / --eval-sample for those)")
        parser.add_argument("--max-requests", type=int, help="Hard request limit for this job (default: max messages)")
        parser.add_argument("--stop-on-error", action="store_true",
                            help="Stop the whole job at the first failed / privacy-blocked / provider-error message")
        parser.add_argument("--seed", type=int, default=20261011)

    def handle(self, user, selection, max_messages, eval_sample, seed, dev_sample=None, max_requests=None,
               stop_on_error=False, eval_all=False, message_ids_file=None, **opts):
        creator = get_user_model().objects.filter(username=user).first()
        if creator is None:
            raise CommandError(f"Unknown user '{user}'.")
        ids, cohort = None, None
        try:
            if dev_sample:
                ids = jobs.unused_dev_message_ids(dev_sample, seed)
                if len(ids) < dev_sample:
                    raise CommandError(f"Only {len(ids)} unused development-split messages are available.")
                cohort = {"kind": "dev_sample", "seed": seed}
            elif eval_all or eval_sample:
                if eval_all:
                    manifest = splits.official_manifest()
                    tweet_ids = sorted(eval_sample_ids())
                    cohort = {"kind": "eval_all", "split": manifest["files"]["eval"], "source": manifest["source"]}
                else:
                    pool = eval_sample_ids()
                    if not pool:
                        raise CommandError("No held-out evaluation split was found (see EVAL_SPLITS_DIR).")
                    if eval_sample > len(set(pool)):
                        raise CommandError(f"--eval-sample {eval_sample} exceeds the {len(set(pool))} held-out ids.")
                    tweet_ids = random.Random(seed).sample(pool, eval_sample)
                    cohort = {"kind": "eval_sample", "seed": seed, "n": eval_sample}
                ids = jobs.root_pks_for(tweet_ids)
            elif message_ids_file:
                tweet_ids = read_cohort_file(message_ids_file)
                held_out = set(tweet_ids) & set(eval_sample_ids())
                if held_out:
                    raise CommandError(f"{len(held_out)} id(s) in {message_ids_file} belong to the held-out "
                                       "evaluation split; select those only with --eval-all / --eval-sample.")
                ids = jobs.root_pks_for(tweet_ids)
                cohort = {"kind": "file", "path": str(message_ids_file), "count": len(tweet_ids),
                          "sha256": hashlib.sha256(message_ids_file.read_bytes()).hexdigest()}
            if ids is not None:
                selection, max_messages = "message_ids", len(ids)
            job = jobs.create_job(user=creator, selection=selection, max_messages=max_messages, message_ids=ids,
                                  max_requests=max_requests, stop_on_error=stop_on_error)
        except splits.SplitError as exc:
            raise CommandError(str(exc))
        except (LLMConfigError, ActionError) as exc:
            raise CommandError(str(exc))
        est = jobs.estimate(job.provider, job.max_requests)
        est["cost_usd"] = None if est["cost_usd"] is None else str(est["cost_usd"])
        self.stdout.write(f"Draft job #{job.pk} created ({job.provider}/{job.model_name}/{job.prompt_version}, "
                          f"{job.selection}, max {job.max_messages} messages, max {job.max_requests} requests, "
                          f"max cost ${job.max_cost_usd}, stop_on_error={job.stop_on_error}). Nothing was sent.")
        if cohort:
            self.stdout.write("Cohort: " + json.dumps(cohort))
        if ids:
            self.stdout.write(f"Message ids: {ids}")
        self.stdout.write("Admission estimate (conservative): " + json.dumps(est))
        self.stdout.write(f"Next: a manager authorises it at /jobs/{job.pk}/ ; then run "
                          f"`manage.py process_jobs --job {job.pk}`.")
