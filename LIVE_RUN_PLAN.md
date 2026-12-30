# Live-run plan: OpenAI evaluation and real trend detection

Status on 2026-10-15 (re-verified read-only against `echovance_live`): **stage 1, reserve R1 and the extract-v4
pilot executed; extract-v4 / validator-3 frozen; nothing further authorised.**
- Stage 1, the 10-message development pilot with `extract-v2`, ran as job #1.
- Reserve R1, 20 development messages with `extract-v3` / `validator-2`, ran as job #2.
- The 7-message `extract-v4` / `validator-3` pilot ran as job #3 (record below). All 37 development messages are
  now used.
- Ledger: used 37 of 37 authorised (lifetime ceiling 37, remaining 0, not halted); $0.012891 recorded this month
  under the $0.05 ceiling. `echovance_live` is at migration 0010.
- `extract-v4` / `validator-3` is frozen as the candidate for independent held-out evaluation (private freeze
  manifest `data/live_pilot/freeze_extract-v4_validator-3.json`, frozen 2026-10-15T13:02:38Z).
- A separate offline candidate, `extract-v5` / `validator-5` / `acceptance-v3` (corrected after two independent
  review), is implemented and tested in an isolated worktree only (see "Candidate extract-v5"). It has made **no**
  request, its migrations 0011–0013 are **not**
  applied anywhere persistent, and it does not replace the frozen configuration unless the owner decides so.
- No held-out request has been made, no human evaluation label exists (0 of 200), and no live metric or real
  trend alert exists.

Every request number below
is a cap the owner may authorise; every dollar figure is the code's **admission estimate** (estimated tokens ×
configured price), not a measurement and not a guarantee about the OpenAI bill. Each stage and each
contingency reserve needs the owner's explicit go-ahead; nothing here runs automatically, and this plan never
raises a configured limit, clears a halt or resets a log.

## How to run the commands (Windows PowerShell)

Every snippet is Windows PowerShell, run from the repository root. Define these once in each new PowerShell
window (they are plain variables and functions, no `Invoke-Expression`):

```powershell
$Py = ".\.venv\Scripts\python.exe"     # the interpreter alone; arguments are passed separately: & $Py manage.py <command>

# Reads the persisted budget (JSON printed by `manage.py llm_budget`); nothing is changed.
function Get-LlmBudget { (& $Py manage.py llm_budget) | Out-String | ConvertFrom-Json }

# Runs `manage.py create_job` with the given arguments, prints its output and returns the new draft job id.
function New-DraftJob {
    $out = & $Py manage.py create_job @args
    $out | Write-Host
    if ($LASTEXITCODE -ne 0) { throw "create_job failed (exit code $LASTEXITCODE)" }
    $m = [regex]::Match(($out -join "`n"), 'Draft job #(\d+) created')
    if (-not $m.Success) { throw "create_job printed no draft job id" }
    [int]$m.Groups[1].Value
}
```

`$M = ".venv\Scripts\python manage.py"` followed by `$M migrate` (or `& $M migrate`) does **not** work:
PowerShell treats the whole string as one command name. After each command, check that it ended without an
error (`$LASTEXITCODE` is 0) before running the next one. Values the owner must fill in are PowerShell
variables set on their own line (e.g. `$AnnotatorA = "..."`), never `<placeholders>`, which PowerShell
rejects. Every command and flag below exists in this commit.

**Validated on 2026-10-14 with Windows PowerShell 5.1.26100.9549 (Desktop edition, `powershell.exe`) on
Windows 11 Pro 10.0.26200.** Every PowerShell snippet in this file parses without error with that version's
parser (the previous `$M` form failed on every block). The snippets were then pasted verbatim into a fresh
`powershell.exe` in an isolated copy of the repository with its own temporary PostgreSQL 16 database, a fake
key, `OPENAI_BASE_URL` pointing at an unused local port and a $0 monthly ceiling: migrate, seed_demo_users,
import (8,000 rows), import_llm_snapshot, check, `Get-LlmBudget`, the drafts of the pilot, R1 (20 dev),
`--eval-all`, the four temporal windows, one R3 expansion and an R2 retry (`--max-requests 3`) via
`New-DraftJob` (ids returned and printed), the R2 guard (refuses 0 and 21), `evaluate_ai` (`pending`, all 200
target messages counted), `detect_trends --dry-run`, `process_jobs --help`, `llm_budget --help`, and the
cohort regeneration (byte-identical files). The pilot draft held exactly the tweet ids listed in section 0. Lines
that authorise budget (`--authorize`), process jobs (`process_jobs --job`) or save alerts were **not** run;
afterwards the ledger still read used 0, authorised 3, 0 request-log rows, and every job was a draft. The
temporary database was dropped.

## 0. Fixed parameters

| | |
|---|---|
| Configuration under evaluation | provider `openai`, model `gpt-4o-mini` (`OPENAI_MODEL`), prompt `extract-v2` |
| Prompt fingerprint (frozen) | `feedback/ai/prompts/extract-v2.md`, rendered sha256 `7106db3603ef3e4d48c3653b5d5e1ae53ca85ffecf88c4350eed5e9c461c573d` (pinned in `tests/test_prompt_templates.py`) |
| Held-out split | `data/spotifycares_public/eval/eval_sample.csv`, 200 ids, file sha256 `c10e7145…8d65b`, id-set sha256 `b85952b1dffcc3d4504c35020c1c173848e41198dca1cec57c543193685ad284` |
| Development split | `data/spotifycares_public/eval/dev_examples.csv`, 50 ids, sha256 `c1a7b243…5d3d998`; all 13 Gemini snapshot analyses are dev-split |
| Pilot cohort (dev) | `create_job --dev-sample 10 --seed 20261011` on a database where only the 13 snapshot messages have LLM analyses selects tweet ids 152233, 371590, 1250744, 1530122, 1740082, 1902334, 1958845, 2283773, 2460091, 2912367 (37 candidates) |
| Temporal cohort | `cohorts/temporal-2017-12-01/`, window_end `2017-12-01T00:00:00Z`, seed `20171201`, 125 per window (500); expansions `expansion-1/`, `expansion-2/` (25 per window each) |
| Admission bound per extraction request | 3,075 input + 1,024 output tokens = **$0.00107565** at $0.15 / $0.60 per 1M (`jobs.per_message_estimate`) |
| Rate limit | `LLM_RATE_LIMIT_RPM=10` → at least 6 s between requests |

## 1. Pre-flight (owner; no requests)

1. **Use a fresh database** so the ledger starts at 0 and no mock/demo analyses mix in (the existing local
   `echovance` database has `used = 13` historical Gemini requests, `authorized = 13`, 3,987 mock analyses).
   In `psql` (not PowerShell), as a role allowed to create databases:
   ```sql
   CREATE DATABASE echovance_live OWNER echovance ENCODING 'UTF8';
   ```
2. **`.env`** (your current local `.env` still has `LLM_PROVIDER=gemini`, which is not a supported provider,
   and `LLM_MONTHLY_COST_CEILING_USD=0`, which blocks every request):
   ```
   DB_NAME=echovance_live
   ECHOVANCE_AI_MODE=real
   LLM_PROVIDER=openai
   OPENAI_API_KEY=<owner's key>
   OPENAI_MODEL=gpt-4o-mini
   OPENAI_PRICE_INPUT_PER_MTOK=<verified, step 3>
   OPENAI_PRICE_OUTPUT_PER_MTOK=<verified, step 3>
   LLM_MAX_RETRIES=0
   LLM_LIFETIME_REQUEST_CEILING=1000
   LLM_MONTHLY_COST_CEILING_USD=1.00
   EVAL_SPLITS_DIR=data/spotifycares_public/eval
   ```
   (This block is `.env` file content, not PowerShell; these are the owner's settings for the fresh database,
   and nothing later in this plan changes them.) Keep `OPENAI_MODEL=gpt-4o-mini` unless the owner decides
   otherwise; pinning the dated snapshot `gpt-4o-mini-2024-07-18` is only possible before its announced
   shutdown (see "Model and pricing handoff" below), and then that exact string is used everywhere below.
3. **Pricing procedure.** Open OpenAI's official API pricing page for the exact `OPENAI_MODEL` value, read the
   standard (non-batch) input and output USD per 1M tokens, write them into `.env`, and note the date and URL
   in the run log. The defaults shipped in `.env.example` ($0.15 / $0.60) match the official price reported on
   2026-10-14 (below), but prices are re-read on the day of each stage. After the pilot, compare `llm_budget --log` costs with the OpenAI usage dashboard for the
   same requests; stop if they disagree.
4. Set up and check (nothing is sent):
   ```powershell
   & $Py manage.py migrate
   & $Py manage.py seed_demo_users   # prints one password once; analyst, manager, viewer, agent1
   & $Py manage.py import_messages data\spotifycares_public\spotifycares_subset.csv --data-classification public
   & $Py manage.py import_llm_snapshot   # 13 genuine Gemini results; does not use this database's ledger
   & $Py manage.py check
   Get-LlmBudget   # expect used 0, authorized 3, lifetime_ceiling 1000, halted False
   ```

### Model and pricing handoff (recorded 2026-10-14)

* **Source and date.** The independent review of this branch read OpenAI's official documentation on
  2026-10-14: the gpt-4o-mini model / pricing pages (https://platform.openai.com/docs/models/gpt-4o-mini,
  https://platform.openai.com/docs/pricing) list **$0.15 input / $0.60 output per 1M tokens** (standard), equal
  to the `OPENAI_PRICE_*` defaults; the deprecations page (https://platform.openai.com/docs/deprecations) lists
  the dated snapshot **`gpt-4o-mini-2024-07-18` for shutdown on 2027-01-14 (announced 2026-10-14)**. These
  facts come from that review and were not re-fetched for this commit; the owner re-checks both pages before
  the pilot and records what they show.
* **Nothing switches now.** The configuration stays `openai` / `gpt-4o-mini` / `extract-v2`; the default model,
  the prices, the prompt and the provenance stored on existing analyses are unchanged.
* **Future migration.** Any stage run after 2027-01-14, or any change of `OPENAI_MODEL` (a successor model, or
  whatever the alias then resolves to), is a **new configuration**: re-verify prices, pilot it on unused
  development messages, and evaluate it as its own provider/model/prompt; analyses already stored keep the model
  name they were made with and are never relabelled. A model change mid-run invalidates stage 3 for the old
  configuration (section 4).
* **Account access** (key valid, model enabled, quota) is unverified until the authorised pilot.

### Budget envelope

`llm_budget --authorize TOTAL --confirm` sets the **cumulative** authorised total for the lifetime of the
database: `TOTAL = requests already used + requests newly allowed`. It is not a per-run allowance and it never
resets. `LLM_LIFETIME_REQUEST_CEILING` (configured in `.env`) is the maximum TOTAL may ever be set to; the
persisted authorised total is what admission actually enforces (`remaining = min(authorised, ceiling) - used`).
Independently, a request is admitted only if the month-to-date **recorded** cost (returned token counts ×
configured prices) plus this request's admission estimate stays within `LLM_MONTHLY_COST_CEILING_USD`.

**Baseline** — the planned stages:

| Stage | New requests (cap) | Admission estimate |
|---|---|---|
| 1 development pilot (`extract-v2`) | 10 | $0.0108 |
| 3 held-out evaluation | 200 | $0.2151 |
| 4 temporal windows (4 × 125) | 500 | $0.5378 |
| **Baseline total** | **710** | **$0.7637** |

**Contingency reserves** — not pre-authorised and not implied by the baseline. Each is a separate owner
decision, taken only after the outcome that triggers it is known, limited to its own cap and disclosed in the
report. Anything not in this table (a second prompt change, a second retry, more than 20 failed held-out
messages, more expansion) is outside this plan: stop, report, and write a new bounded plan first.

| Reserve | Only when | Cap | Admission estimate |
|---|---|---|---|
| R1 second development pilot | the stage-1 review shows the prompt must change (new `extract-v3`) | 20 unused development messages, once | $0.0215 |
| R2 held-out retry | stage 3 left 1–20 `failed` messages (privacy-blocked excluded; they use no request) | number failed, at most 20, once | ≤ $0.0215 |
| R3 temporal expansion | a window has fewer than 100 succeeded analyses after stage 4 | 25 per window per expansion, at most 2 expansions per window | ≤ $0.2151 (200) |
| R4 AI action proposals | an alert exists and a manager wants an AI proposal | 5 | ≤ $0.0061 (≤ 4,000 input + 1,024 output tokens each) |
| **Reserve total** | | **245** | **$0.2643** |

Baseline + every reserve = **955 requests, $1.0280 at the admission estimate — more than the $1.00 monthly
ceiling**, so not every permitted stage is promised to fit under $1.00. Baseline + R1 + R2 + R4 = 755
requests, $0.8128. Whether R3 fits depends on the recorded cost of the earlier stages (actual tokens are
expected to be below the estimate, but that is unmeasured until the pilot). If it does not fit, admission
refuses the next request with `cost_ceiling_reached` and the job stops (fail-stop: recorded cost never passes the configured ceiling; the bill itself is checked
against the OpenAI usage dashboard).
Raising `LLM_MONTHLY_COST_CEILING_USD` or `LLM_LIFETIME_REQUEST_CEILING`, or waiting for the next calendar
month, is a later explicit owner action outside this plan, recorded in the run log. With the pre-flight
`.env` above, the lifetime ceiling (1000) covers baseline + every reserve on a fresh database (955).

**Cumulative TOTAL from the observed `used`, never from the tables.** `used` counts every logged request
(succeeded, failed, interrupted); privacy-blocked messages and refused admissions add none. Before each stage
or reserve:

```powershell
$Used = (Get-LlmBudget).used   # observed, never assumed
$New = 10                      # the cap of the stage or reserve being started (tables above)
& $Py manage.py llm_budget --authorize ($Used + $New) --confirm
```

Per job, the default limits are exactly the admission estimate (`max_requests = messages`, cost limit rounded
up), e.g. 200 messages → $0.2152, 125 → $0.1345, 25 → $0.0269, 20 → $0.0216, 10 → $0.0108.

## 2. Stop, resume and failure behaviour (all stages)

* Jobs are drafts until a **manager** authorises them on `/jobs/<id>/` (or `POST /api/jobs/<id>/authorize/`);
  authorisation is refused if the job's `max_requests` exceeds the remaining global budget.
* `& $Py manage.py process_jobs --job $JobId` processes exactly that job, one message at a time; Ctrl+C is
  safe. Always pass `--job` with the id you intend: without it `process_jobs` takes every authorised job. A
  request in flight when the process dies is marked `interrupted` after 10 minutes and **still counts**
  towards the budget. A `running` job without heartbeat for `JOB_STALE_HEARTBEAT_MINUTES` (10) can be resumed
  by a manager; already analysed messages are skipped.
* Invalid key, `insufficient_quota`, rate limit or unknown model **halt all live calls** (no retry, no
  fallback to another provider or the mock). Fix the cause, then `& $Py manage.py llm_budget --clear-halt`
  and a manager resumes the stopped job. Budget exhaustion stops the job with `budget_exhausted`; raise TOTAL,
  then resume.
* A failed message is never retried inside the same job, and there is no blanket retry permission: the only
  retry is reserve R2 (section 6).

## 3. Stage 1 — development pilot (10 requests)

```powershell
& $Py manage.py llm_budget --authorize ((Get-LlmBudget).used + 10) --confirm   # fresh DB: 0 used + 10 new
$PilotJob = New-DraftJob --user analyst --dev-sample 10 --max-requests 10 --stop-on-error
#   prints the draft id, the 10 message ids and the bound ($0.0108); a manager authorises job $PilotJob, then:
& $Py manage.py process_jobs --job $PilotJob
& $Py manage.py llm_budget --log   # tokens, latency, cost of every request
```

Review the 10 results on the Messages pages (development data may be read). Record mean input/output tokens
and actual cost per request and recompute the budget tables with them. If the prompt must change, create
`extract-v3.md` (new version, new pinned hash) and, only as reserve R1, pilot it once on 20 further **unused
development** messages (27 remain); never on held-out messages:

```powershell
& $Py manage.py llm_budget --authorize ((Get-LlmBudget).used + 20) --confirm
$Pilot2Job = New-DraftJob --user analyst --dev-sample 20 --max-requests 20 --stop-on-error
# a manager authorises job $Pilot2Job, then:
& $Py manage.py process_jobs --job $Pilot2Job
```

The configuration evaluated in stage 3 is then `extract-v3`; use that version in every command below.

### Stage 1 record and the prepared `extract-v3` (2026-10-15)

* **Stage 1 ran as job #1** on `echovance_live` (`openai` / `gpt-4o-mini` / `extract-v2` / validator-1). Of
  the 10 development messages, 2 failed before credit existed (401 auth_error, 429 credit exhausted), 4
  succeeded and 4 need review. The 8 successful requests recorded $0.002602. Ledger: used 10 / authorised 10 /
  ceiling 10. The offline audit found an invalid generated pair, a context-only aspect, an emoji-only quote
  and unsupported symptoms. The model output that the validator rejected was not stored, so it cannot be
  recovered.
* **Prepared for reserve R1, not run:** `extract-v3` (prompt sha256 `9c25b525…54928f`, schema sha256
  `b8a38aed…390a621`, both pinned) with `validator-2` (see README "Extraction versions"). The taxonomy is
  unchanged. Admission bound per request: 3,873 input + 1,024 output tokens = **$0.00119535**; 20 requests =
  **$0.0239** (the R1 row below still shows the extract-v2 bound, $0.0215). That fits the existing
  `LLM_MAX_INPUT_TOKENS_PER_REQUEST=4000` and the $0.05 monthly ceiling ($0.002602 recorded + $0.0239).
* **Owner prerequisites, in order (none done):**
  1. Snapshot `echovance_live` (e.g. `pg_dump`) to preserve the extract-v2 pilot.
  2. `& $Py manage.py migrate` (migration 0010 adds the nullable `extraction_audit` column; no existing row
     changes).
  3. Raise `LLM_LIFETIME_REQUEST_CEILING` in `.env.live` from 10 to 30. This is an owner decision: the
     current ceiling admits no further request.
  4. `llm_budget --authorize 30 --confirm`.
  Then use the R1 commands above. On 2026-10-15, `--dev-sample 20` with the default seed 20261011 selected
  (of the 27 unused development messages): 1302227, 2050629, 785439, 1434287, 2083261, 744380, 1151488,
  1896348, 1241235, 343538, 1331381, 1968671, 2110158, 2139056, 2183039, 2557552, 2646384, 2707048, 2783485,
  80921.
* The 8 extract-v2 pilot messages are **not** in that selection. They were used to write extract-v3, so
  re-running them shows only whether the specific findings were fixed; it is no independent evidence, and
  any such run must be authorised and reported separately.

### R1 record (2026-10-15)

* **Before the run:** `echovance_live` was backed up to
  `backups\echovance_live_before_0010_20261015_140705.dump` (sha256 `22a56ce2…2be01fd`). Migration 0010 was
  then applied to `echovance_live` only, `LLM_LIFETIME_REQUEST_CEILING` was raised to 30 in `.env.live`, and
  `llm_budget --authorize 30 --confirm` was run.
* **Run:** job #2 (`extract-v3` / `validator-2`, stop-on-error) processed exactly the 20 IDs above. Results:
  17 succeeded, 3 needs_review, 0 failed. Tokens 42,211 in / 2,034 out; $0.007554 recorded. No halt.
* **Review findings:**
  - a question reporting a 504 error was classed as a question;
  - three counted aspects were unsupported: a request split in two, "Please fix!" as a support complaint,
    and a removal turned into an extra request;
  - feature_request.other was counted without review, because validator-2 exempted it;
  - symptoms contained invented emotions and requests for help.
  These are observations from one development batch, not metrics.

### extract-v4 pilot (prepared below; executed as job #3 on 2026-10-15)

Record: ceiling raised 30 → 37 in `.env.live`, `llm_budget --authorize 37 --confirm`, one job of exactly the 7 ids
below with stop-on-error: 7 requests, 6 succeeded, 1 needs review, 0 failed, $0.002735 recorded. Private export:
`data/live_pilot/v4_job3_review_export.json`. Developer observations on these development messages (not gold, not
metrics) are listed in the freeze manifest. The preparation as it was written before the run:

* **Configuration:** `openai` / `gpt-4o-mini` / `extract-v4` (prompt sha256 `6af567ea…bd28f22e6`; same
  valid-pair schema as v3, sha256 `b8a38aed…390a621`) / `validator-3`. Retries 0, stop-on-error, limits
  unchanged (input estimate cap 4000, 1000 characters, 1024 output tokens).
* **Cohort:** the 7 remaining unused development messages (`--dev-sample 7 --seed 20261011` selects all of
  them): 918050, 1130681, 1139909, 1695236, 1864441, 1889080, 2010972. None is held-out.
* **Admission:** input estimates 3,673–3,692 (worst case for a 1,000-character message: 3,981). Cost bound
  $0.00816765 for the 7; worst-case job limit $0.0085. That fits the $0.05 monthly ceiling ($0.010156
  already recorded).
* **Owner steps if authorised:**
  1. raise `LLM_LIFETIME_REQUEST_CEILING` in `.env.live` from 30 to 37;
  2. `llm_budget --authorize 37 --confirm`;
  3. `create_job --user manager --dev-sample 7 --seed 20261011 --max-requests 7 --stop-on-error`;
  4. a manager authorises the job;
  5. `process_jobs --job <id>`.
* **This is the last unused development data.** After it, any further prompt change can only be judged on
  messages already used to write the prompts. That is not independent evidence.

## 4. Stage 2 — freeze

Freeze model and prompt before any held-out request: record `OPENAI_MODEL`, `extraction.PROMPT_VERSION` and
its sha256 (above) in the run log. Changing either afterwards invalidates stage 3 for that configuration.
`extract-v4` / `validator-3` was frozen on 2026-10-15. If the owner instead adopts `extract-v5`, that is a new
configuration: it needs its own freeze record (its identity hash from `ExtractionConfig`, prompt sha256
`da46264b…1bde441`, schema sha256 `50be68a3…c3e91`) before any held-out request, and it has no development-pilot
evidence at all (see "Candidate extract-v5").

### Candidate extract-v5 — proposed rollout and rollback (NOT executed)

Code: the reviewed working tree of the isolated worktree (review archive, see `CANDIDATE_EXTRACT_V5.md`). The
owner commits it; nothing here commits, pushes or deploys. All steps use the `.env.live` overlay and change no
limit; the ledger stays at 37/37 with 0 remaining, so no extract-v5 request is possible without a new decision.

1. Backup: `pg_dump -Fc` of `echovance_live` to `backups/echovance_live_before_0011_<ts>.dump`; record sha256.
2. Stop the local server; check out the reviewed code in the serving checkout.
3. `& $Py manage.py migrate feedback 0013` (0011 adds tables, nullable columns and conditional constraints; 0012
   turns the observation→mention link into a shared foreign key and adds the alert fingerprint format; 0013 adds
   each observation's own accepted evidence; existing
   rows keep `extraction_config = NULL`, i.e. legacy; nothing is backfilled or relabelled).
4. Verify read-only: `showmigrations feedback` ends at 0013; `llm_budget` still 37/37/37, remaining 0, $0.012891;
   counts of analyses, mentions, labels, alerts and actions unchanged; `manage.py check` clean.
5. Restart the server. The frozen extract-v4 records, exports and freeze manifest stay as they are.

Rollback:
* before any extract-v5 analysis, observation, problem group or trend-v2 run exists: stop the server,
  `& $Py manage.py migrate feedback 0010`, restore the previous code. 0011–0013 only add structures, so legacy data is
  unaffected;
* afterwards, migrating back would delete those new records: restore the step-1 dump instead (after exporting
  anything that must be kept).

Smallest next validation (needs separate owner authorisation; not prepared as a job): extract-v5 has no unused
development data left. A bounded check would be about 20 NEW roots outside both splits and the temporal cohort,
labelled blind by a person BEFORE any model output exists, then 20 extract-v5 requests (worst-case admission
$0.00110175 each, about $0.022 in total, inside the existing $0.05 monthly ceiling once the owner raises the
lifetime ceiling 37 → 57). It would show only how extract-v5 behaves on those 20 messages; it is not held-out
evidence and does not replace the 200-message evaluation.

## 5. Human labels (people only; before stage 3)

* Two different people, each with their own analyst or manager account, label all 200 held-out messages on
  `/evaluation/label/`. The page never shows model output; doing this **before** stage 3 means no model output
  for these messages exists yet. Two accounts of one person are not independent annotators, and gold labels
  must never be generated by an LLM.
* A manager (ideally a third person) resolves disagreements on `/evaluation/adjudicate/`; it shows only the
  message and the human labels. Independent labels stay unchanged and feed Cohen's kappa.
* If only one person is available: label with one account, run evaluation with `--min-annotators 1`, and
  report kappa as unavailable and the single-annotator limitation.

## 6. Stage 3 — held-out evaluation (200 requests)

```powershell
$Used = (Get-LlmBudget).used   # observed, e.g. 10 after the pilot
& $Py manage.py llm_budget --authorize ($Used + 200) --confirm
$EvalJob = New-DraftJob --user analyst --eval-all   # fails unless all 200 are imported; no shrinking
#   a manager authorises job $EvalJob, then (>= 20 minutes at 10 requests/minute):
& $Py manage.py process_jobs --job $EvalJob
$AnnotatorA = "annotator-a-username"   # the two people who labelled independently
$AnnotatorB = "annotator-b-username"
& $Py manage.py evaluate_ai --provider openai --model gpt-4o-mini --prompt-version extract-v2 `
    --min-annotators 2 --kappa-annotators "$AnnotatorA,$AnnotatorB" `
    --summary-out docs\results\evaluation_summary.json
```

**Reserve R2 — one bounded retry.** Only if the stage-3 job left 1–20 `failed` messages (read
`counts.failed` of the evaluation report, which counts every target prediction even before gold exists, or the
job page; privacy-blocked are excluded because a retry would block them again without a request). Run
`evaluate_ai` again after the retry; its provenance lists the retry job. With more than 20 failures, do not retry: stop and investigate the error
codes. The retry job selects the same 200 messages; already succeeded / needs-review ones are skipped and
`--max-requests` caps it:

```powershell
$Failed = 0   # set to the observed number of failed held-out messages
if ($Failed -lt 1 -or $Failed -gt 20) { throw "R2 allows one retry of 1-20 failed messages; otherwise stop" }
& $Py manage.py llm_budget --authorize ((Get-LlmBudget).used + $Failed) --confirm
$RetryJob = New-DraftJob --user analyst --eval-all --max-requests $Failed
# a manager authorises job $RetryJob, then:
& $Py manage.py process_jobs --job $RetryJob
```

The report evaluates exactly that configuration and states `status` (`pending` / `partial` / `complete`),
the target cohort, the predictions of that configuration for every target message (succeeded, needs_review,
failed, privacy_blocked, missing) and the scored sample (gold and a usable prediction) with coverage, experiment
usage separately from lifetime usage, and inter-annotator agreement separately from model-vs-human metrics.
Metrics are conditional on coverage; failures are counted, not hidden. Full results
(`docs/results/evaluation_results.json`) and `data/eval/evaluation_errors.csv` contain ids/text/usernames and
stay local; only `docs/results/evaluation_summary.json` (aggregate only, no annotator names) may be committed.

## 7. Stage 4 — temporal windows for trend detection (500 requests, + bounded expansion)

Trend rules stay as configured (`trend-v1`): each of the four 7-day UTC half-open windows needs at least
**100 current succeeded** customer-root analyses in the real scope; `needs_review` does not count. The
window_end is the explicit historical date **2017-12-01**, never "today".

| Window (UTC) | Customer roots | Eligible (minus dev + held-out) | Initial file | sha256 |
|---|---|---|---|---|
| 2017-11-03 – 11-10 | 504 | 474 | `window-2017-11-03.json` | `10607c56ee88b451…` |
| 2017-11-10 – 11-17 | 550 | 527 | `window-2017-11-10.json` | `1bdaea6440a96b17…` |
| 2017-11-17 – 11-24 | 445 | 416 | `window-2017-11-17.json` | `d029cee5dbfadc2f…` |
| 2017-11-24 – 12-01 | 547 | 513 | `window-2017-11-24.json` | `ef9d35fe18f7c3ea…` |

Regenerate and compare: `& $Py scripts\temporal_cohort.py --window-end 2017-12-01 --per-window 125 --out $Dir`
with `$Dir` set to an empty folder of your choice.

```powershell
$Used = (Get-LlmBudget).used
& $Py manage.py llm_budget --authorize ($Used + 500) --confirm
$TemporalJobs = foreach ($w in "2017-11-03", "2017-11-10", "2017-11-17", "2017-11-24") {
    New-DraftJob --user analyst --message-ids-file "cohorts\temporal-2017-12-01\window-$w.json"
}
"Temporal draft jobs: $TemporalJobs"
# a manager authorises exactly these four drafts; then process exactly them (>= 50 minutes in total):
foreach ($j in $TemporalJobs) { & $Py manage.py process_jobs --job $j }
& $Py manage.py detect_trends --window-end 2017-12-01 --dry-run   # per-window volume; nothing saved
```

**Reserve R3 — bounded expansion** (decided only by the window volume, never by labels or alert outcomes): for
a window whose volume is below 100, authorise `((Get-LlmBudget).used + 25)` for that window and run
`$ExpJob = New-DraftJob --user analyst --message-ids-file "cohorts\temporal-2017-12-01\expansion-1\window-$w.json"`
with `$w` set to that window's start date, then `& $Py manage.py process_jobs --job $ExpJob`; if still below
100, the same with `expansion-2`. After that (maximum 175 cohort messages per window) stop and report the
window as insufficient. Record every window's succeeded / needs_review / failed / privacy-blocked counts.

Window volumes also include every other current succeeded real analysis whose message falls in the window: the 13
Gemini/extract-v1 snapshot analyses (1/1/1/3 per window), held-out evaluation analyses (22/19/25/28) and any
pilot or human-corrected analyses. Report that composition (provenance on the dashboard or
`GET /api/dashboard/summary/?scope=real`), including the number of human corrections, since the real scope is
LLM + human.

Then, once, for the chosen window:

```powershell
& $Py manage.py detect_trends --window-end 2017-12-01
```

Four sufficient windows only make detection possible; a surge or emerging alert still needs its thresholds
(surge: current ≥ 8, +5, ×1.5 growth, ×1.3 share growth; emerging: no baseline mentions and current ≥ 6).
Thresholds are not lowered and no alert is manufactured; "no alert" is a valid, reportable result.

## 8. Stage 5 — only if an alert was created

1. Alert page: check the evidence quotes (verbatim in the stored messages) and the counts/trend.
2. A manager acknowledges it (or dismisses it with a note) — human review.
3. Proposal: manual, or *Suggest an action with AI* (reserve R4: one request each, at most 5; authorise one
   request at a time:
   `& $Py manage.py llm_budget --authorize ((Get-LlmBudget).used + 1) --confirm`). The proposal stays
   **Proposed** and cites only supplied evidence.
4. Manager approves (or rejects with a reason), assigns it (e.g. `agent1`), the assignee starts and completes
   it; the audit trail lists every step. The issue status remains a separate manager decision.
5. Idempotency: re-running `detect_trends --window-end 2017-12-01` reports the alert as existing, not a new
   one. Staleness: if a later re-analysis or human correction changes the alert's inputs it is marked stale
   (review and actions kept) and re-detection creates a new revision — check `is_stale` before reporting.

## 9. What to report afterwards

Measured: request count, tokens, cost and latency (`llm_budget --log`, experiment usage in the report), the
evaluation report with its coverage status and kappa (or its unavailability), per-window volumes and the
detection result. Pending until done: human labels, live metrics, any alert. Disclose every reserve used
(R1–R4, with its trigger and request count), human corrections and the single-annotator limitation where they
apply; report recorded cost as token-based estimates and compare it with the OpenAI usage dashboard.
