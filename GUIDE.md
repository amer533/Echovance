# Echovance — AI-Powered Customer Feedback Intelligence & Action Management

Echovance turns historical customer-support conversations into operational decisions:

**import → validate → detect complaints → extract issues with an LLM (verified evidence, per-observation
review) → group (taxonomy buckets + manager-reviewed problem groups) → weekly trends → deterministic alerts →
AI-proposed actions → manager approval → task tracking → observational monitoring**

It is a decision-support tool, not a chatbot, built as the final project for the Kernel CAIE Level 2 AI
Engineering program. It runs on **real customer-support data**: 4,000 SpotifyCares conversations and 4,000
brand replies (Oct–Nov 2017) from the public *Customer Support on Twitter* dataset, privacy-reviewed and
included in `data/spotifycares_public/` (CC BY-NC-SA 4.0). New AI operations use **OpenAI GPT**.

> Initial AI validation used Google Gemini. The 13 genuine historical analysis results are preserved for reproducibility. All new AI analysis uses OpenAI GPT.

**What exists today (honest status):** the published data carries **13** real AI analyses — the 13
historical Gemini results. The author's local evaluation database additionally holds the 37 OpenAI
development-split pilot requests recorded in [`LIVE_RUN_PLAN.md`](LIVE_RUN_PLAN.md) (private records, not
published). Everything else is imported but unanalysed. Real trend alerts need at least 100 analysed
conversations per weekly window, so the trend detector correctly reports *insufficient data*. No model-quality
metric has been measured yet. The current candidate configuration, **extract-v5 / validator-5 / acceptance-v3**,
is implemented and tested offline only; see [`CANDIDATE_EXTRACT_V5.md`](CANDIDATE_EXTRACT_V5.md).

| | |
|---|---|
| Stack | Python 3.12, Django 5.1, Django REST Framework, PostgreSQL 16, server-rendered HTML/CSS + minimal JS |
| AI | **OpenAI GPT** (`gpt-4o-mini`) via the official SDK with strict JSON-schema output, verified evidence, a persisted request/cost budget and a privacy gate |
| Data | 8,000 real SpotifyCares rows + 13 genuine historical AI analyses (reproducible snapshot) |
| Tests | 515 pytest tests (PostgreSQL, no network), incl. 5 real-browser tests and real-AI-path tests over mocked HTTP |

## Quick start (clean machine)

Requirements: Python 3.12, PostgreSQL 16 (14+ should work), Git. Commands are for Windows PowerShell;
on macOS/Linux use `.venv/bin/python` and `cp`.

```powershell
git clone https://github.com/amer533/Echovance.git
cd Echovance
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -c constraints.txt   # runtime only, tested versions
copy .env.example .env
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(50))"   # paste into DJANGO_SECRET_KEY
```

Edit `.env`: set `DJANGO_SECRET_KEY`, `DB_PASSWORD` and, for new AI analysis, your own `OPENAI_API_KEY`
(optional: without it everything below except new GPT requests works). Everything else is pre-configured for
OpenAI `gpt-4o-mini` with its prices and the request/cost limits.

### Database (fresh PostgreSQL database)

Create a role and an empty database once, as a PostgreSQL superuser (psql or pgAdmin):

```sql
CREATE ROLE echovance WITH LOGIN CREATEDB PASSWORD '<DB_PASSWORD from .env>';
CREATE DATABASE echovance OWNER echovance ENCODING 'UTF8';
```

`CREATEDB` lets pytest create its own temporary `test_<DB_NAME>` database. Alternatively, set
`POSTGRES_ADMIN_PASSWORD` in `.env` and run `.venv\Scripts\python scripts\setup_db.py` (creates the role and
database if missing; it never drops anything).

```powershell
.venv\Scripts\python manage.py migrate                    # creates all tables and the role groups
.venv\Scripts\python manage.py seed_demo_users            # manager, analyst, viewer, agent1
.venv\Scripts\python manage.py createsuperuser            # optional, for /admin
.venv\Scripts\python manage.py runserver                  # http://127.0.0.1:8000
```

`seed_demo_users` generates one random password and prints it **once** (pass `--password` to choose
your own; existing users are never changed). Roles: **Managers** approve/assign actions, review alerts,
authorise jobs (+ everything analysts can do) · **Analysts** import, analyse, detect, correct, label ·
**Viewers** read only (an assignee may still start/complete their own actions).

## Instructor walkthrough (real SpotifyCares data)

`data/spotifycares_public/` contains the real data used during development, prepared for redistribution:
4,000 SpotifyCares customer conversations + 4,000 brand replies (URLs, handles, names and number-like
identifiers redacted) and the **13 genuine historical AI analyses** made with Google Gemini during
development (kept as Gemini results, never relabelled). Source, licence (CC BY-NC-SA 4.0, non-commercial),
changes and residual privacy risk: [`data/spotifycares_public/README.md`](data/spotifycares_public/README.md).

**1. Import the real data and the 13 genuine AI results** (into the fresh database from the quick start;
no API key needed):

```powershell
.venv\Scripts\python manage.py import_messages data\spotifycares_public\spotifycares_subset.csv --data-classification public
#   -> total=8000 accepted=8000 customer_roots=4000 agent_replies=4000   (re-running it only finds duplicates)
.venv\Scripts\python manage.py import_llm_snapshot
#   -> imported=13 rejected=0; no API request is made and the AI budget of this database is not used
```

**2. Inspect the real AI results** (`runserver`, log in as `manager`; the dashboard shows *Real AI data*):

* **Dashboard**: provenance shows 13 conversations analysed by real AI and 3,987 unprocessed; 9 issues.
* **Messages** → filter *Status: completed* → open one: the AI analysis (provider `gemini`, model
  `gemini-3.5-flash-lite`, prompt `extract-v1`, tokens, latency) with the quoted evidence highlighted in the
  customer's message. Every quote is verified to appear verbatim in the stored text. The originating run is
  labelled "Imported snapshot of genuine gemini results" (`GET /api/analyses/`).
* **Issues**: the 9 issues found in those 13 conversations, each linked to its evidence messages.
* **Alerts** → *Run trend detection* → *Detect*: reports **insufficient data** — 13 analysed conversations are far below
  the 100 per week the trend rules require. This is the correct result, not a failure.

**3. Manager → approval → assignment → completion** (on a real issue; no API key needed):

1. As `manager`, open an issue (e.g. from **Issues**) → *Propose an action manually* → title and
   description → *Create proposal*. The action starts as **Proposed**.
2. On the action page: *Approve* (a manager decision; *Reject* requires a reason).
3. *Assign* it to `agent1` (optional due date).
4. Log in as `agent1` → **Actions** → the action → *Start work* → *Mark completed* (with a note).
5. Back as `manager`: the audit trail lists every step with actor and time. Completing an action does **not**
   resolve the issue; the issue status remains a separate manager decision (*Save status* on the issue).
   A `viewer` sees everything but gets no action buttons.

**4. New AI with your own OpenAI key** (optional; see [OpenAI integration](#openai-integration)):

Put your key in `OPENAI_API_KEY` and restart `runserver`. A fresh database allows **3** real requests
(raise with `manage.py llm_budget --authorize TOTAL --confirm`: TOTAL is cumulative, i.e. requests already used
plus the new ones you allow, and at most `LLM_LIFETIME_REQUEST_CEILING`, default 20). Then:

* **Messages → Analyse**: GPT analyses the next unprocessed conversation (one message per click); the result
  appears as provider `openai`, model `gpt-4o-mini`, with tokens and cost (`manage.py llm_budget --log`).
* On an issue page, **Suggest an action with AI**: GPT drafts a **Proposed** action citing the issue's real
  evidence; it then follows the same approval → assignment → completion workflow as step 3.
* Bulk analysis runs as manager-authorised **AI jobs** (see below). Real trend alerts appear only once
  enough conversations are analysed (≥ 100 per week, i.e. several hundred requests and a raised budget).

**5. Optional — blind labelling of the held-out evaluation sample:**

No copying is needed: unless `EVAL_SPLITS_DIR` is set, the splits are read from `data/eval/` if it exists and
otherwise from the published `data/spotifycares_public/eval/`. **Labelling** (`/evaluation/label/`) serves the
200 held-out messages without model output; managers resolve disagreements on `/evaluation/adjudicate/`, and
`manage.py evaluate_ai` reports metrics once independent labels and real predictions exist (see
[Evaluation](#evaluation)).

### What works without a key vs. what needs an OpenAI key

| Without a key (no cost) | Needs `OPENAI_API_KEY` + an owner-authorised budget |
|---|---|
| import the real data; inspect the 13 genuine historical AI results, their evidence and the 9 issues | analysing any further conversation with GPT (UI *Analyse*, AI jobs) |
| manual action proposals and the full approval → assignment → completion workflow, issue status, human corrections | AI action suggestions (*Suggest an action with AI*) |
| blind labelling, REST API, tests, benchmark | real trend alerts (need ≥ 100 analysed conversations per week) and AI quality metrics |

The REST API offers the same operations (see [REST API](#rest-api)); `manage.py detect_trends` evaluates
the real data scope.

## OpenAI integration

New AI analysis (issue extraction) and AI action suggestions use **OpenAI GPT** (`OPENAI_MODEL`, default
`gpt-4o-mini`) through Chat Completions with **strict JSON-schema structured output**; the returned JSON is
still validated by the application (taxonomy, verbatim evidence, consistency) and never trusted blindly.
Requirements:

1. `ECHOVANCE_AI_MODE=real`, `LLM_PROVIDER=openai` (both pre-set in `.env.example`) and a valid
   `OPENAI_API_KEY` from <https://platform.openai.com/api-keys> (an account with API credit).
2. An owner-authorised request budget. A new database allows `LLM_INITIAL_AUTHORIZED_REQUESTS` (default
   **3**); raising it is explicit and capped by `LLM_LIFETIME_REQUEST_CEILING` (default **20**):
   ```powershell
   .venv\Scripts\python manage.py llm_budget                           # used / authorised / remaining / cost / halted
   .venv\Scripts\python manage.py llm_budget --authorize 10 --confirm  # cumulative TOTAL = used + new (<= ceiling)
   ```
3. Prices and a cost ceiling. `.env.example` sets the gpt-4o-mini list prices (**$0.15 / 1M input,
   $0.60 / 1M output tokens**) and `LLM_MONTHLY_COST_CEILING_USD=1.00`. One analysis is admitted at a
   worst-case estimate of ~3,100 input + 1,024 output tokens (≈ $0.0011) and billed at its real token usage
   (typically ~$0.0003); 20 requests stay under $0.03. If you change `OPENAI_MODEL`, update both prices:
   empty prices refuse every request ("pricing unknown"), and a ceiling of 0 blocks every request.
4. The privacy gate sends only imports classified `public` or `internal` (`LLM_PAID_ALLOWED_DATA_CLASSES`);
   `confidential` data is never sent. The real subset is imported as `public`.

Run new analysis with **Messages → Analyse** (UI/API send at most `LLM_REAL_MAX_PER_REQUEST`, default **1**
message per click), or bulk work as **jobs**: *AI jobs → New job* (new conversations | re-analyse
mock-analysed | retry failed | specific ids) → a manager clicks *Authorise* (refused if the global budget
cannot cover it) → worker: `.venv\Scripts\python manage.py process_jobs --loop` (safe to stop and restart).
`run_analysis` refuses real providers without `--allow-real`. Afterwards run `manage.py detect_trends --all`
(real scope) and `manage.py llm_budget --log` (every real request with status, tokens, latency and cost).
New analyses use the current candidate configuration (`extract-v5`, `validator-5`, `acceptance-v3`; offline only,
never run against OpenAI). The frozen `extract-v4` / `validator-3` candidate, the 13 historical `extract-v1`
Gemini results and the `extract-v2`, `extract-v3` and `extract-v4` development-pilot results are kept as they
are and never relabelled.

**Extraction versions.** A result is identified by provider, model, `prompt_version` and validator version:
* `prompt_version` names the system prompt (`feedback/ai/prompts/<version>.md`) **and** the output schema sent
  with it; both are hash-pinned in `tests/test_prompt_templates.py`. `extract-v2` sent one global subtype list,
  so an invalid category/subtype pair could be generated. `extract-v3` nests the pair in `classification`,
  with one schema branch per category, so only valid pairs can be generated. It also clarifies context vs.
  problem, customer-reported outages, evidence choice and faithful symptom paraphrase. `extract-v4` keeps
  that schema and adds further clarifications:
  - a question that reports a failure is a complaint;
  - changing an existing setting is not a new-feature request;
  - "help me" / "please fix it" is not a support complaint;
  - no splitting of one request or one removal into several aspects;
  - evidence must support the specific classification;
  - an observed error is not an outage, and no guessing what a `[link]` points to;
  - no invented emotions or requests for help in symptoms;
  - `needs_review` for every "other" subtype.
* `validator-1` validated every `extract-v1`/`extract-v2` result up to commit `e15a95e`, including the
  2026-10-15 pilot. `validator-2` (`extraction.VALIDATOR_VERSION`) adds: an evidence quote must contain a
  letter or digit (emoji or punctuation alone is rejected), and the sanitised model output is kept in
  `MessageAnalysis.extraction_audit` with each aspect's original index and its accepted / rejected / flagged
  decision. The validator version is stored in that audit. The audit is passed through the outbound
  redaction and size-limited, and the sanitisation is disclosed in the audit itself. It is diagnostic only:
  never counted, and not exposed by the API or exports. Analyses made before `validator-2` have no audit
  (`NULL`), and their dropped aspects cannot be recovered. `validator-3` (with `extract-v4`) flags **every**
  "other" subtype for review; `validator-2` exempted `feature_request.other` and `other_unclear.other`, so
  those could be counted without review. A human correction may still choose an "other" subtype deliberately.
* `extract-v5` / `validator-5` / `acceptance-v3` (the current candidate) changes the contract to
  **observations**: one per independent problem or request, each with a neutral description, a verbatim
  evidence quote, `explicit`/`hedged` basis, a mapping status (`known_mapping`, `taxonomy_gap`,
  `insufficient_context`) and a proposed `issue_key` from one enum of the valid `category.subtype` keys.
  `invalid_output` and every decision are derived in code. Each observation is stored as an
  `ExtractionObservation` with an automatic decision (accepted / pending / rejected). **Accepted observations
  are counted even when another observation of the same message is pending** (partial acceptance), and
  reviewers decide pending ones individually with a reason (logged with before/after values). "Accepted
  automatically" means *passed the configured policy*, not human-verified or semantically correct. The prompt
  embeds the shared decision guide (`feedback/decision_guide.py`, `guide-v1`), which reviewers also see. The
  model-paraphrased `related_symptoms` field is no longer requested; stated consequences go into the
  description. Automatic evidence must occur in the message body actually transmitted (a quote found only in an
  unsent truncated tail goes to review). Two observations with the same `category.subtype` are duplicates only
  when their evidence overlaps or repeats or their descriptions are identical; independent problems in one bucket
  both survive and share the root's single bucket mention (the root counts once per bucket); each keeps its own
  accepted (automatic or reviewed) evidence, and the shared mention shows its first supporter's quote. Worst-case
  admission: 3,249 estimated input tokens (v4: 3,981) under the unchanged 4,000 cap. `validator-4` /
  `acceptance-v1` were the first, independently reviewed version (never run against a provider); the review
  corrections are listed in [`CANDIDATE_EXTRACT_V5.md`](CANDIDATE_EXTRACT_V5.md). `acceptance-v3` (second review, R8)
  makes the same automatic decisions as `acceptance-v2`. It adds each observation's own accepted evidence, and a
  repeated review with blank fields keeps the observation's current issue and quote instead of reverting to the
  model's proposal.
* Invalid pairs are never remapped: they stay rejected or pending, go to human review and are not counted.
* No silent mixing:
  - every new analysis and job is bound to an **extraction-configuration identity** (`ExtractionConfig`: a
    SHA-256 over the canonical, secret-free definition of provider, configured model, the request parameters
    the sending client actually uses (temperature, omitted vs explicit, and output-token limit), prompt and
    schema hashes, taxonomy, validator, acceptance policy, decision guide and preprocessing; format
    `extraction-identity-v2`). Results are unique per message
    and identity, so a validator-only change creates a new result instead of overwriting one. Legacy rows keep
    no identity (`NULL`, never backfilled) and their original uniqueness;
  - the provider-returned model id is stored per analysis (`provider_model_id`), never inferred from the alias;
  - reuse requires a fully `succeeded` result of the same identity (never a partially accepted one);
  - a job stops before any request if its identity, or its prompt version, differs from the running code.

Guarantees: every request is logged *before* it is sent and admitted only within the global budget, the
job's limits, token/cost/rate limits and the privacy gate; an invalid key, exhausted credit
(`insufficient_quota`), rate limit or unknown model halts live calls with no retry
(`llm_budget --clear-halt` after resolving); there is no fallback to another provider or to the mock; a
failed real analysis is stored as failed and never shown as a result; identical redacted inputs reuse an
earlier succeeded result of the same configuration identity (a needs-review or partially accepted result is
never reused). API keys are never written to logs or error messages. Before sending, names in
explicit contexts, e-mails, phone-like and card-like numbers, account/order codes, IPs, street addresses,
secrets, URLs and @handles are redacted.

**Project status (honest):** the 13 real requests made first used Google Gemini (3 verification + a
10-message pilot); their results are the snapshot in `data/spotifycares_public/gemini_snapshot.json`. Since
then, 37 OpenAI requests were made on DEVELOPMENT-split messages only (pilot jobs #1–#3 with `extract-v2`,
`extract-v3` and `extract-v4`), recorded in [`LIVE_RUN_PLAN.md`](LIVE_RUN_PLAN.md); the authorised budget is
used up. `extract-v5` has made no request. AI quality metrics (precision/recall/F1) are **not yet measured**:
they require independent human labels (see [Evaluation](#evaluation)) and a separately authorised held-out run.

## Environment variables (`.env`)

| Variable | `.env.example` | Meaning |
|---|---|---|
| `DJANGO_SECRET_KEY` | placeholder | required; the app refuses to start without it when `DJANGO_DEBUG=False` |
| `DJANGO_DEBUG` | `True` | development mode (code default `False`; secure cookies when `False`) |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | comma-separated |
| `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SECURE_HSTS_SECONDS` | unset (off) | production HTTPS only, see [Production HTTPS](#production-https) |
| `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS`, `DJANGO_SECURE_HSTS_PRELOAD`, `DJANGO_TRUST_X_FORWARDED_PROTO` | unset (off) | only when true for your domain / proxy |
| `EVAL_SPLITS_DIR` | unset | evaluation split directory; unset = `data/eval/` if present, else the published splits; a set path never falls back |
| `DB_ENGINE` | `postgresql` | `sqlite` only for quick experiments (tests target PostgreSQL) |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | `echovance`, `echovance`, —, `localhost`, `5432` | application DB |
| `POSTGRES_ADMIN_USER`, `POSTGRES_ADMIN_PASSWORD` | `postgres`, empty | only for `scripts/setup_db.py` |
| `ECHOVANCE_AI_MODE` | `real` | `real`: only OpenAI analyses, mock refused · `demo`: mock allowed, every result labelled MOCK |
| `LLM_PROVIDER` | `openai` | `openai` \| `mock` (demo mode only) |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | empty / `gpt-4o-mini` | key for new AI analysis; without it new AI requests are refused |
| `LLM_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | `30` / `0` | quota/rate-limit errors are never retried |
| `LLM_MAX_INPUT_CHARS` / `LLM_MAX_OUTPUT_TOKENS` | `1000` / `1024` | input/output bounds |
| `LLM_INITIAL_AUTHORIZED_REQUESTS` | `3` | initial persisted authorised total (then only `llm_budget --authorize`) |
| `LLM_REAL_MAX_PER_REQUEST` | `1` | real-provider messages per UI/API *Analyse* click |
| `LLM_LIFETIME_REQUEST_CEILING` | `20` | maximum the authorised total may be raised to |
| `OPENAI_PRICE_INPUT_PER_MTOK` / `..._OUTPUT_...` | `0.15` / `0.60` | USD per 1M tokens of `OPENAI_MODEL` (gpt-4o-mini); empty ⇒ requests refused |
| `LLM_MONTHLY_COST_CEILING_USD` | `1.00` | month-to-date spend ceiling (`0` blocks every request) |
| `LLM_MAX_INPUT_TOKENS_PER_REQUEST` / `LLM_RATE_LIMIT_RPM` | `4000` / `10` | per-request bound / request spacing |
| `LLM_PAID_ALLOWED_DATA_CLASSES` | `public,internal` | data classes OpenAI may receive (`confidential` is never sent) |
| `CSV_MAX_UPLOAD_BYTES` / `CSV_MAX_ROWS` | `5242880` / `20000` | web upload limits |

## Tests

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt -c constraints.txt   # tests, Playwright (installed Edge), benchmark/data tools
.venv\Scripts\python -m pytest              # all tests; PostgreSQL from .env (temporary test_<DB_NAME> database)
.venv\Scripts\python -m pytest -m e2e       # end-to-end workflow only
.venv\Scripts\python -m pytest -m browser   # real-browser tests only (skipped if Playwright/Edge is missing)
```

Last verified run (2026-10-17, release candidate `rc-2026-10-17` with the R8 fix): 515 collected, 515
passed, 0 skipped on Windows 11,
Python 3.12.3, PostgreSQL 16.14 (temporary `test_echovance_rc2` database), Microsoft Edge with Playwright
1.49.1 (the 5 browser tests ran and passed); `manage.py check` clean, `makemigrations --check` no changes. Without
Edge/Playwright the 5 browser tests are skipped; that is not equivalent to running them.

Tests never call a real provider, whatever `.env` says: they force the mock or mock the HTTP transport,
and all fixtures are synthetic (one test additionally checks that the shipped public data and the historical snapshot import consistently).

| Test module | Covers |
|---|---|
| `test_imports.py` | valid/idempotent import, duplicates, partial failure, bad dates/columns/encoding, size/row limits, customer vs agent separation, PII redaction |
| `test_llm_client.py` / `test_llm_budget.py` | budget guard, bounded retries, halt on quota/rate-limit/auth, malformed JSON, OpenAI request shape (strict JSON schema, Bearer key), error mapping incl. invalid key / insufficient_quota / unknown model, unusable responses, key masking, persisted budget, CLI confirmation, 1-message cap, outbound redaction |
| `test_real_ai.py` | real OpenAI code path (openai SDK over mocked HTTP): mock refused in real mode, no fallback, mock→real promotion, jobs and limits, gpt-4o-mini pricing and cost ceiling, rate limiting, privacy gate, stale alerts, grouping suggestions, corrections, blind labelling |
| `test_extraction.py` / `test_prompt_quality.py` | multi-aspect extraction, hallucinated evidence, taxonomy pairs, prompt-injection delimiting, strict schema, split/leakage guards |
| `test_analysis.py` / `test_latency.py` | idempotent runs, failure persistence & retry, supersession, latency breakdown |
| `test_trends.py` | half-open windows, surge/emerging thresholds, insufficient history, de-duplication |
| `test_actions.py` | state machine, permissions, audit trail, AI proposals stay proposed |
| `test_api.py` / `test_web.py` | auth, permissions, status codes, pagination, filters, contracts, forms, escaping |
| `test_browser_actions.py` | real Edge clicks: approve, reject (reason required), edit, assignee start/complete, viewer has no buttons |
| `test_e2e.py` | import ×2 → analyse → evidence traceability → detect → review → AI proposal → approve → assign → complete |
| `test_evaluation.py` | configuration identity, coverage counts and pending/partial/complete, F1 = 2tp/(2tp+fp+fn) and the macro-F1 universe, Cohen's kappa pairing/undefined cases, adjudication and gold rules, usage scoping |
| `test_evaluate_command.py` / `test_splits.py` | `evaluate_ai` (explicit configuration, invalid split/gold/prompt leakage, sanitized summary), split location and official integrity |
| `test_adjudication.py` / `test_cohort_jobs.py` | manager-only adjudication without model output; exact cohort drafts (`--eval-all`, `--message-ids-file`, no shrinking) |
| `test_prompt_templates.py` / `test_redaction.py` | prompt files render byte-identically (pinned hashes), malformed templates fail; shared Django-free redaction |
| `test_https.py` / `test_temporal_cohort.py` | opt-in HTTPS redirect/HSTS and explicit proxy trust; seeded temporal cohorts |
| `test_snapshots.py` | genuine-LLM snapshot import: validated, attributed, idempotent, supersedes mock, rejects mock/human or non-matching evidence, never uses the AI budget; shipped data consistency |
| `test_extract_v5.py` | extract-v5 contract and validator-5 decisions (failure questions, mixed messages, contradictions, hedged, gap, insufficient context, invalid output never repaired, the structural-validation limit), partial acceptance, reviewed decisions with provenance and idempotent mentions, identity-bound reuse and jobs, SDK over fake HTTP, audit sanitisation, admission bound |
| `test_clusters.py` / `test_trends_v2.py` | problem groups inside one bucket, candidate vs accepted counting, audited reassignment/merge, discovery queue, lexical-score limitation; trend-v2 population alignment, coverage, configuration/cohort isolation, unchanged thresholds and guard, staleness and revisions, legacy trend-v1 untouched |
| `test_v5_web.py` / `test_v5_evaluation_workflow.py` | review pages/API permissions, escaping, safe redirects; evaluation of partially accepted predictions vs the legacy rule; complete import → simulated extraction → review → grouping → trend → managed action → monitoring workflow with production thresholds |
| `test_review_regressions.py` | the independent review's findings R1–R7 (evaluation identity, alert baseline dependencies, bucket-correction membership reconciliation, grouping corrected observations, request parameters in the identity, same-bucket observations, transmitted-text evidence) |
| `test_migration_0011.py` / `test_migration_0013.py` / `test_regression_demonstrations.py` | 0011–0013 are additive (legacy rows keep NULL identity and their constraints; 0013 backfills only exactly known evidence); before/after demonstrations that fail on the baseline and pass now |
| `test_review_r8.py` | second review, finding R8: each observation sharing a bucket mention keeps its own reviewed evidence; rejecting one supporter keeps the other's reviewed quote; the audit log records the reviewed observation's own quote; lifecycle checks (offsets, repeated review, reject → re-accept, last supporter, grouping text, `acceptance-v3` identity) |

Performance (all writes are rolled back; output JSON is written to `docs/results/`, which is git-ignored):
`.venv\Scripts\python manage.py benchmark --subset data\spotifycares_public\spotifycares_subset.csv`

## Developer & testing: offline mock mode

For automated tests and offline development only — **not** part of the instructor walkthrough. The code keeps
a deterministic keyword **mock** provider (no network, no cost). It runs only with `ECHOVANCE_AI_MODE=demo`
and `LLM_PROVIDER=mock`; every mock result is labelled `MOCK`, stored in a separate **demo data scope**
(*Mock demo data* switch on the dashboard, issues and alerts) and never mixed into real metrics. It is not AI
analysis. Switch back to `ECHOVANCE_AI_MODE=real` / `LLM_PROVIDER=openai` for real use; mock results stay
in the demo scope.

* `manage.py run_analysis --limit 5000` (demo mode) runs the whole pipeline over the imported texts with
  the mock, so grouping, trends (*Run trend detection* with data scope *Mock demo analyses*) and `[MOCK]` action
  proposals can be exercised offline. On the real subset this yields 20 demo-scope `surge` alerts.
* `data/sample/synthetic_demo_messages.csv` is a small **invented** fixture (not real customers): 440
  conversations over 4 weeks plus 220 brand replies, designed to produce one `surge` and one `emerging`
  alert in the demo scope. Use it in a separate, empty database.
* `scripts/smoke_test.py --base http://127.0.0.1:8000 --password <demo password>` exercises login,
  permissions, pages and the action workflow against a running server. It writes records and needs at least
  one open alert, so run it on a separate test database (e.g. after the mock run above).

## Evaluation

**Status: pending.** No human evaluation labels exist yet (0 of 200) and no OpenAI analysis of the held-out
split has been made, so no quality metric is reported.

* **Splits.** 50 development messages (may be read for prompt work and pilots) and 200 held-out messages
  (only for independent labels and final metrics); disjoint, and all 13 Gemini snapshot analyses are
  development-split. Unless `EVAL_SPLITS_DIR` is set they are read from `data/eval/` if present, else from the
  published `data/spotifycares_public/eval/`; a configured path never falls back. Official use checks both
  files: non-empty, no duplicate or shared ids, 200/50 ids identical to the published splits; the report
  records paths, file and id-set sha256 and counts. Prompts may contain no text from either split.
* **Labels.** `/evaluation/label/` (analysts and managers) shows one held-out message at a time **without any
  model output**. Each person labels independently. Managers resolve disagreements between two or more
  annotators on `/evaluation/adjudicate/`, which shows the message and the human labels only; the
  adjudication is stored separately and the independent labels are kept. Gold = adjudication, or identical
  independent labels from at least `--min-annotators` people. Gold must come from people: never from an LLM,
  and two accounts of one person are not two annotators.
* **Report.** `manage.py evaluate_ai --provider openai --model gpt-4o-mini --prompt-version extract-v3`
  evaluates exactly that configuration (another model or prompt version, the mock and human corrections are
  never substituted) and writes `docs/results/evaluation_results.json` plus a disagreement CSV with message
  text under `data/eval/` (both kept out of git; `--summary-out` writes an aggregate-only summary). It reports
  three groups of counts with their own denominators (definitions are copied into the report): the cohort
  (target, imported, gold, gold missing); the predictions of that configuration for **every** target message,
  labelled or not (succeeded, needs_review, failed, privacy-blocked, missing, usable); and the scored sample
  (`evaluated` = gold and a usable prediction, usable without gold, gold not scored by reason), plus coverage
  of target, of gold and prediction coverage. Status: `pending` (no gold or no scored message; prediction
  statuses are still shown), `partial` (some target message lacks gold or a usable prediction), `complete`
  (all 200 have both). Metrics are computed on the scored sample only and are conditional on coverage;
  failures are counted, never turned into a class. Experiment usage covers the requests behind all target
  analyses, with the scored subset reported separately. It
  refuses (`invalid`) broken splits, gold outside the held-out split or in the development split, and a
  current prompt that leaks dataset text. `--custom-cohort` allows deliberate synthetic cohorts
  (`official: false`). When several extraction-configuration identities share provider/model/prompt (e.g. two
  validators under `extract-v5`), `--extraction-config HASH` is required; a selection by provider/model/prompt
  alone is then refused as ambiguous instead of silently picking one, and the report names the identity used.
* **Metrics.** Complaint detection and per-message-type P/R/F1 with F1 = 2tp/(2tp+fp+fn); a class with gold
  support that is never predicted has F1 = 0. Macro-F1 averages the message types with gold support;
  prediction-only and absent classes are reported per class but are outside the macro universe. Categories
  and issue keys: micro and per-label P/R/F1; grouping: pairwise P/R/F1 before and after accepted human
  regrouping. Issue keys follow the product's counting rule of the evaluated configuration: for legacy
  configurations (`extract-v1`–`v4`) `needs_review` predictions keep their message type and contribute no issue
  keys (they created no mentions); for `acceptance-v1`/`-v2` (`extract-v5`) the keys of the **automatically accepted**
  observations are scored even when the message needs review, and pending/rejected observations, partially
  accepted messages and unresolved messages are counted separately (`observations_auto_*`,
  `messages_partially_accepted`, `messages_unresolved_without_keys`). Later human review decisions never change
  the scored predictions. Experiment usage (the selected analyses' requests) is reported separately from
  lifetime usage.
* **Inter-annotator agreement** (human vs human, separate from model metrics): Cohen's kappa on message type
  from the independent labels, i.e. before adjudication, for one pair of distinct annotators
  (`--kappa-annotators A,B`, default: the pair with most common messages) over the messages both labelled;
  pair and sample size are reported. Without two annotators, or when chance agreement is 1, kappa is
  unavailable/undefined with a stable `reason_code`. The pair's usernames (and any username in a detailed
  reason) stay in the local full report; `--summary-out` publishes only the code and generic text.

Labelling rules: `message_type` is `complaint` (something does not work, an unwanted behaviour or charge,
dissatisfaction), `feature_request` (asks for something new without a malfunction), `question` (neutral
how-to), `praise` or `other`. A question that reports a failure, a mixed praise+complaint and sarcasm
describing a failure are all **complaints**. Issue keys (`category.subtype` from `feedback/taxonomy.py`)
apply only to complaints and feature requests: one key per distinct problem, never one problem split into
several keys. Do not change labels after seeing model output.

## Trend rules

Deterministic, versioned (`TREND_RULES` in `config/settings.py`, logic in `feedback/services/trends.py`).
Windows are 7-day, half-open `[start, end)` in UTC, compared with the 3 preceding windows; counts are
distinct customer conversations, in ONE data scope (real = LLM + human, demo = mock).

* **insufficient data** — current or any baseline window has < 100 successfully analysed conversations → no alerts
* **surge** — baseline mean > 0, current ≥ 8, increase ≥ 5, growth ≥ ×1.5 and share growth ≥ ×1.3
* **emerging** — no baseline mentions and current ≥ 6

Alerts are immutable snapshots with an input fingerprint; if re-analysis changes their inputs they are
marked stale (reviews and actions are kept) and re-detection creates a new revision.

**trend-v2** (`feedback/services/trends_v2.py`; *Trend runs* page, `POST /api/trend-runs/detect/`) keeps every
threshold above and changes only the population, so it is a new rule version; `trend-v1` and its alerts are
unchanged (its numerator counts mentions of fully succeeded analyses only, which is identical for every legacy
analysis and keeps a partially accepted extract-v5 root out of a numerator whose denominator excludes it). Each run names ONE extraction configuration, a cohort (all roots, or a temporal cohort that may not
contain development or held-out ids), the grouping revision and its windows, and is stored as a
`TrendDetectionRun` snapshot:

* **eligible roots** (the denominator, defined once): customer roots of the cohort whose current analysis has
  that configuration, is not failed, and is resolved enough to count — fully succeeded, review complete, or at
  least one accepted observation. Unresolved or failed roots are never treated as non-complaints;
* **numerator**: eligible roots with an accepted mention of the issue, so every counted root is in the
  denominator (partially accepted roots included);
* **coverage per window**: received, attempted, usable, eligible, unresolved, accepted/pending/rejected
  observations, failed, privacy-blocked, other configuration, not attempted;
* explanations say that `emerging` is a rise from zero *accepted* baseline mentions, that fewer accepted
  mentions while review is pending is not evidence of improvement, and that counts describe the analysed
  sample only (no prevalence or causal claim);
* accepted problem groups are counted per window in the snapshot (candidate groups never are);
* review decisions, re-analysis or regrouping mark affected runs/alerts stale; nothing is rewritten.

**Problem groups** (`feedback/services/clusters.py`; *Problems* page, `/api/clusters/`): a taxonomy bucket
can hold several operational problems. Managers create, accept, assign, reassign, merge and retire groups;
memberships are ended rather than deleted and every decision is an audited `ClusterEvent`. A local TF-IDF
(`cluster-tfidf-v1`) returns inspectable candidates with scores; it never assigns or merges anything, and a
lexical score is not semantic equivalence. Unmatched or taxonomy-gap observations wait in a discovery queue.

## REST API

All endpoints require authentication (session or HTTP Basic — use HTTPS outside local development).
Lists are paginated (`?page=`, 25 per page) and support `?ordering=`. Errors return `{"detail": ...}`;
validation errors return field-keyed messages. Browsable at `/api/` after logging in.

| Method & path | Permission | Purpose |
|---|---|---|
| `POST /api/imports/` (multipart `file`, `brand_account`, `data_classification`) | run_pipeline | 201 batch / 400 failed batch (body includes reason) |
| `GET /api/imports/`, `/api/imports/{id}/` | any user | batch counts, row errors (row/field/code) |
| `GET /api/messages/` | any user | filters: `author_role`, `analysis_status`, `is_thread_root`, `import_batch`, `issue`, `q`, `created_after`, `created_before` |
| `GET /api/messages/{id}/` | any user | analyses (provider, model, prompt, is_mock), mentions with evidence offsets, replies |
| `POST /api/messages/{id}/correct/` `{message_type, aspects[{category, subtype, sentiment, evidence}], note}` | run_pipeline | human correction (evidence must quote the message) |
| `POST /api/analyses/run/` `{limit, message_ids?, retry_failed?}` | run_pipeline | 201 run; limit ≤ 25 (mock) / 1 (real); 503 if the provider is not configured |
| `GET /api/analyses/` | any user | analysis runs incl. `stopped_reason` |
| `GET /api/issues/?scope=real\|demo` | any user | counts, first/last seen, open alerts in ONE scope; filters `category`, `status` |
| `GET /api/issues/{id}/` · `/api/issues/{id}/mentions/` | any user | + 8-week `weekly_trend` + recent mentions · paginated evidence |
| `PATCH /api/issues/{id}/` `{status}` | manage_actions | open / monitoring / resolved |
| `GET /api/alerts/`, `/api/alerts/{id}/` | any user | filters `status`, `rule`, `issue`, `data_scope`, `is_stale`; detail includes evidence |
| `POST /api/alerts/detect/` `{window_end?, all_windows?, scope?}` | run_pipeline | per-window result: created / existing / stale / insufficient-data reason |
| `POST /api/alerts/{id}/review/` `{status: acknowledged\|dismissed, note}` | manage_actions | note required to dismiss |
| `GET /api/actions/`, `/api/actions/{id}/` | any user | detail includes the audit `events` |
| `POST /api/actions/` `{issue, alert?, title, description, rationale?}` | manage_actions | creates a **proposed** action |
| `POST /api/actions/suggest/` `{issue, alert?}` | manage_actions | AI proposal (201), 502 if the AI failed (nothing created), 503 provider unavailable |
| `PATCH /api/actions/{id}/` | see rules | exactly one of `{status, note}`, `{assignee, due_date}`, `{title, description}`; 409 invalid transition, 403 not allowed |
| `GET /api/dashboard/summary/?scope=real\|demo` | any user | dashboard statistics for ONE scope + provenance breakdown |
| `GET/POST /api/jobs/` `{selection, max_messages, message_ids?, max_requests?, max_cost_usd?}` | run_pipeline (create) | analysis jobs (created as draft) |
| `GET /api/jobs/{id}/estimate/` | any user | estimated tokens / cost / minimum duration |
| `POST /api/jobs/{id}/authorize/` · `resume/` | manage_actions | 409 if not allowed (e.g. global budget too small) |
| `POST /api/jobs/{id}/pause/` · `cancel/` | run_pipeline | |
| `GET /api/grouping-suggestions/` · `POST …/{id}/accept/` · `…/reject/` `{note}` | run_pipeline (decide) | hybrid grouping review |
| `GET /api/observations/` (filters `decision`, `auto_decision`, `mapping`, `analysis`, `message`) · `{id}/` · `{id}/suggestions/` | any user | extract-v5 observations, decision log, lexical group candidates |
| `POST /api/observations/{id}/decide/` `{decision: accepted\|rejected, reason, issue_key?, evidence?}` | run_pipeline | per-observation review (same evidence rules) |
| `POST /api/messages/{id}/close-review/` `{reason}` | run_pipeline | resolve message-level review reasons |
| `GET /api/extraction-configs/` | any user | configuration identities (hash + canonical definition) |
| `GET /api/clusters/` · `{id}/` · `discovery/` | any user | problem groups, memberships, audit events, discovery queue |
| `POST /api/clusters/` · `{id}/accept/` · `assign/` · `remove-member/` · `merge/` · `retire/` | manage_actions | problem-group decisions (audited) |
| `GET /api/trend-runs/` · `{id}/` · `POST /api/trend-runs/detect/` `{extraction_config, cohort?, scope?, window_end?}` | any user · run_pipeline | trend-v2 snapshots with coverage |

Example: `curl -u manager:<password> "http://127.0.0.1:8000/api/dashboard/summary/"`

## Production HTTPS

Local development is plain HTTP and needs nothing; its defaults are unchanged. HTTPS protection is **opt-in**:
`DJANGO_DEBUG=False` alone only makes the session and CSRF cookies secure; it leaves `SECURE_SSL_REDIRECT`
off and `SECURE_HSTS_SECONDS` at 0, and `manage.py check --deploy` then reports `security.W004` (no HSTS) and
`security.W008` (no redirect). Nothing is enabled automatically and no forwarded header is trusted unless
configured.

Production profile (in the server's `.env`; the values are examples):

```
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=<50+ random characters, never the development key>
DJANGO_ALLOWED_HOSTS=echovance.example.org
DJANGO_SECURE_SSL_REDIRECT=True
DJANGO_SECURE_HSTS_SECONDS=3600
```

Then check it with the same `.env`:

```powershell
.venv\Scripts\python manage.py check --deploy
```

Verified on 2026-10-14 (Django 5.1.15): with this profile the only findings are `security.W005` and
`security.W021`, kept on purpose; with `DJANGO_DEBUG=False` alone they are W004 and W008. Any other finding
must be fixed before serving traffic.

* Raise `DJANGO_SECURE_HSTS_SECONDS` once HTTPS works everywhere (browsers remember it for that long).
* `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` / `DJANGO_SECURE_HSTS_PRELOAD` only when every subdomain serves
  HTTPS and preloading is a deliberate decision (preload is refused without includeSubDomains and a one-year
  max-age); unset, they are the W005/W021 above.
* `DJANGO_TRUST_X_FORWARDED_PROTO=True` only behind your own reverse proxy that removes any client-sent
  `X-Forwarded-Proto`, sets it itself, and is the only way to reach Django (Django's
  `SECURE_PROXY_SSL_HEADER` requirements); otherwise a client could claim HTTPS. Without it, a TLS-terminating
  proxy makes every request look like HTTP to Django, so `SECURE_SSL_REDIRECT=True` would loop: terminate TLS
  in a proxy only together with this setting.

Nothing in this repository deploys anything.

## Project structure

```
config/                 settings (environment-driven), urls, wsgi/asgi
feedback/
  models/               imports, messages, analysis, issues, alerts, actions, llm_usage, evaluation
  migrations/           schema + role groups + data backfills (0001–0013)
  services/             imports, analysis, acceptance, jobs, grouping, clusters, trends, trends_v2, actions,
                        review, corrections, llm_budget, privacy_gate, splits, split_guard, stats, evaluation,
                        snapshots
  ai/                   client (OpenAI / Mock), extraction, identity (configuration identity), actions,
                        privacy (outbound redaction), similarity (local TF-IDF), mock_rules; prompts/
                        (versioned prompt files + loader)
  decision_guide.py     guide-v1: one rule set rendered into the extract-v5 prompt and shown to reviewers
  redaction.py          import-time PII rules shared by imports and ai/privacy (no Django dependency)
  api/                  DRF serializers, permissions, views/ (one module per resource), routes
  web/                  views/ (one module per area), forms, urls, context processor
  templates/feedback/   server-rendered pages + partials
  static/feedback/      app.css, app.js
  management/commands/  import_messages, import_llm_snapshot, run_analysis, create_job, process_jobs,
                        detect_trends, llm_budget, evaluate_ai, benchmark, seed_demo_users
  taxonomy.py           single source of truth for categories/subtypes
scripts/                setup_db (create role/DB), smoke_test (live HTTP checks), temporal_cohort (seeded
                        trend-window cohorts), prepare_dataset and export_public_dataset (author-side: how
                        data/spotifycares_public was produced; need requirements-dev.txt)
cohorts/                prepared temporal cohort (ids only) for LIVE_RUN_PLAN.md
data/spotifycares_public/  real SpotifyCares subset (redacted), evaluation splits, Gemini snapshot, manifest,
                        data notice (CC BY-NC-SA 4.0)
data/sample/            synthetic_demo_messages.csv (invented offline fixture)
tests/                  pytest suite (synthetic fixtures; one test checks the shipped public data)
```

## How the published data was produced

1. `scripts/prepare_dataset.py` selects the subset from the Kaggle dump `twcs.csv` (~516 MB, not in the
   repository; seed 20171001) into the git-ignored `data/processed/` and `data/eval/`.
2. `scripts/export_public_dataset.py` redacts it and captures the genuine Gemini results from the development
   database (read-only) into `data/spotifycares_public/`, refusing to publish any quote that is not found
   verbatim in the redacted text.

Both need the private inputs, so reviewers do not need to run them; they document exactly what was done.
Only `data/spotifycares_public/` and `data/sample/` are committed; everything else under `data/` is git-ignored.

## Follow-ups (not part of this change)

* **Django upgrade.** `requirements.txt` pins Django `<5.2` and the tested version is 5.1.15; Django 5.1 is no
  longer supported upstream. Moving to a supported release (5.2 LTS) is a separate, dedicated change with its
  own full test run, not combined with refactoring.
* Optional: one model per file in `feedback/models/` only if it keeps model identities and tables and
  produces no migration.

## Data licence & privacy

`data/spotifycares_public/` is an adaptation of "Customer Support on Twitter" (Stuart Axelbrooke, Kaggle)
under **CC BY-NC-SA 4.0** — non-commercial use, attribution, share-alike; see its
[data notice](data/spotifycares_public/README.md) for the changes and the residual privacy risk. In the
application, stored author ids are hashed, e-mails and phone-like numbers are redacted on import, and URLs,
handles and other identifiers are additionally masked before any external LLM call. Counts describe answered
public tweets only, never all customers, and trends never imply causality. Secrets live only in `.env`
(git-ignored).
