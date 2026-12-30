# Echovance — instructor demonstration plan (release candidate `rc-2026-10-17`)

Every step below was executed on 2026-10-17 on disposable PostgreSQL databases. No API key and no AI budget are
needed. Total time: about 20 minutes (Part A ≈ 10, Part B ≈ 8, Part C ≈ 2).

**What the demo shows and what it does not.**
- Part A uses **real** public SpotifyCares data and the **13 genuine historical Gemini results** (`extract-v1`).
- Part B uses an **invented** fixture and the deterministic **mock** provider. It shows the software workflow
  (extraction contract, review, grouping, trends, actions), not AI quality: every mock result is labelled MOCK.
- No AI accuracy figure is shown anywhere, because none has been measured (see the performance evaluation).

## 0. Setup (once, before the session)

Windows PowerShell, in the repository root, with PostgreSQL 16 running:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -c constraints.txt
copy .env.example .env      # set DJANGO_SECRET_KEY and DB_PASSWORD; leave OPENAI_API_KEY empty
```

Create two empty databases owned by the `echovance` role (psql or pgAdmin), one per part:

```sql
CREATE DATABASE echovance_demo_real OWNER echovance ENCODING 'UTF8';
CREATE DATABASE echovance_demo_mock OWNER echovance ENCODING 'UTF8';
```

## Part A — real data, real (historical) AI results, manager workflow

Set `DB_NAME=echovance_demo_real`, `ECHOVANCE_AI_MODE=real` and `LLM_PROVIDER=openai` in `.env`, then run:

```powershell
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py seed_demo_users --password "<choose one>"
.venv\Scripts\python manage.py import_messages data\spotifycares_public\spotifycares_subset.csv --data-classification public
#   expected: total=8000 accepted=8000 customer_roots=4000 agent_replies=4000
.venv\Scripts\python manage.py import_llm_snapshot
#   expected: imported=13 rejected=0 (no API request is made)
.venv\Scripts\python manage.py runserver
```

At http://127.0.0.1:8000, log in as `manager`:

1. **Dashboard:** shows *Real AI data*, 13 conversations analysed and 3,987 unprocessed.
2. **Messages** → *Status: completed* → open one. Show provider `gemini`, prompt `extract-v1`, tokens and latency,
   with the quoted evidence highlighted inside the customer's text. Every quote is verified to be verbatim.
3. **Issues:** the issues found in those 13 conversations, each linked to its evidence.
4. **Alerts** → *Run trend detection* → *Detect*. Expected result: **insufficient data** (each window needs ≥ 100
   analysed conversations). This is the correct, honest result.
5. **Action workflow:** open an issue → *Propose an action manually* → *Approve* → *Assign* to `agent1`. Log in
   as `agent1` → *Start work* → *Mark completed*. Back as `manager`, show the audit trail. Then log in as `viewer`
   and show that there are no action buttons.

## Part B — extract-v5 pipeline on the invented fixture (mock provider)

Stop the server. Set `DB_NAME=echovance_demo_mock`, `ECHOVANCE_AI_MODE=demo` and `LLM_PROVIDER=mock`, then run:

```powershell
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py seed_demo_users --password "<choose one>"
.venv\Scripts\python manage.py import_messages data\sample\synthetic_demo_messages.csv --data-classification public
#   expected: total=660 accepted=660 customer_roots=440 agent_replies=220
.venv\Scripts\python manage.py run_analysis --limit 1000
#   expected: 440 extract-v5 analyses (200 + 200 + 40), every one labelled MOCK
.venv\Scripts\python manage.py runserver
```

Log in as `manager`:

1. **Messages** → open an analysed message. Show the **observations**: each has its quote, basis, mapping and
   automatic decision ("Passed the automatic acceptance policy. Not human-verified").
2. **Review an observation:** expand *Review this observation*, accept it with a narrower exact quote and a
   reason. Show that the decision log keeps the model proposal and the reviewed quote separately (this is the
   R8 fix).
3. **Problem groups** (clusters) and the **discovery** queue: show that groups live inside one taxonomy bucket, that
   suggestions are lexical, and that only a manager accepts them.
4. **Trend runs** (trend-v2) → choose the extract-v5 configuration and data scope *demo (MOCK)* → *Run for the latest
   window* (it ends **2017-10-30**). Running it again creates no duplicate alerts. Expected: one **surge** (`billing_subscription.unexpected_charge`) and one **emerging**
   (`playback_performance.service_outage`) alert, with per-window coverage.
5. Open the surge alert → propose an action → approve → assign `agent1` → complete as `agent1` → show that the issue
   is **not** resolved automatically and that the audit trail is complete.

Optional automated check against this server, which writes records (use only this demo database):
`.venv\Scripts\python scripts\smoke_test.py --base http://127.0.0.1:8000 --password "<password>"`. Expected:
`22 checks passed`.

## Part C — evidence that the software is verified

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt -c constraints.txt
.venv\Scripts\python -m pytest tests\test_review_r8.py -q        # R8 regressions and lifecycle checks: 11 passed
.venv\Scripts\python -m pytest -q                                # full suite: 515 passed, 0 skipped (Edge present)
```

The 5 real-browser tests are **skipped** (not passed) when Microsoft Edge or Playwright is missing. Say so if that
happens.

## Afterwards

Drop the two demo databases. They contain only the public subset and the invented fixture.
