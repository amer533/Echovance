# Candidate extract-v5 / validator-5 / acceptance-v2 — decision record and evidence

Status: **offline candidate, not run against any provider.**
- It is not applied to `echovance_live`, and migrations 0011, 0012 and 0013 are not applied to any persistent database.
- The first version (`validator-4` / `acceptance-v1`, archive sha256 `da3c6f03…`) was independently reviewed; its
  seven findings are corrected here (section 7). The corrected semantics carry new versions, never the old names.
- The frozen extract-v4 / validator-3 configuration is unchanged. Its prompt and schema hashes, results, exports and freeze manifest are kept byte-for-byte.
- Nothing here measures live model quality.

## 1. Verified baseline (2026-10-15, before this change)

**Source and working tree**
- Base commit `e15a95e` on branch `eval-readiness`, plus 18 uncommitted files: the extract-v3/v4 work, validator-3, `extraction_audit` with migration 0010, the reuse fix and the job prompt guard.
- Development path: the isolated git worktree `Echovance-candidate`, a detached checkout of `e15a95e` with those 18 files copied in, each verified identical by SHA-256.
- Serving path: the unchanged checkout `Echovance`, run with `--noreload` against `echovance_live`. It was not modified.

**Tests:** 393 passed in the worktree on a disposable `test_echovance_candidate` database, with the mock provider and no API key.

**Live state (read-only):**
- Ledger: used 37, authorised 37, ceiling 37, remaining 0, not halted.
- Cost: $0.012891 this month against the $0.05 cap.
- `echovance_live` is at migration 0010.

**Already in place before this change (baseline safeguards, not claimed as improvements):**
- Strict schema that admits valid pairs only; no remapping of invalid pairs.
- Verbatim evidence location, and the rule that evidence must contain a letter or digit.
- Sanitised `extraction_audit`.
- "other" subtypes and hedged causes go to review.
- Reuse only of `succeeded` results with the same validator.
- Job prompt-version guard.
- Real/mock scope separation.
- Stale alerts with revisions.
- Manager-only action approval.

**Original proposal/checklist:** not available in the repository or this session. Changes are traced to the approved product scope: import → LLM extraction → grouping → trends → manager-approved action → monitoring. No unseen document was checked.

**Held-out data:** neither the held-out texts nor any AI-reference file were opened.
- Development material was not needed either: every example is invented.
- Existing automated split checks read split ids/texts programmatically, as before.
- One new test does the same 8-word n-gram leakage check on the rendered extract-v5 prompt.

## 2. Decisions and contracts

| Concern | Decision |
|---|---|
| Versions | `extract-v5` (prompt + schema, unchanged by the review fixes), `validator-5`, `acceptance-v2` (reviewed predecessors: `validator-4`, `acceptance-v1`), identity format `extraction-identity-v2`, alert fingerprint `alert-fp-v2`, `context-root-only-v1`, `guide-v1`, `cluster-tfidf-v1` (grouping suggestions), `trend-v2` (eligible population). v2–v4 prompt files and pins are unchanged. |
| Taxonomy | `taxonomy-v1` is unchanged. No new labels. Gaps are recorded as `taxonomy_gap` observations. |
| Provider contract | Still one request per admitted message. Per observation: `description`, `evidence` (verbatim), `basis` (explicit/hedged), `mapping` (known_mapping / taxonomy_gap / insufficient_context) and `issue_key` from ONE enum of the 41 valid `category.subtype` keys, so only valid pairs can be generated. Message level: `message_type`, `overall_sentiment`, `concern`. `is_complaint` and `invalid_output` are derived in code. The paraphrased `related_symptoms` are no longer requested (v4 pilots showed invented symptoms); stated consequences go into the description. |
| Limits | Unchanged: 4,000 estimated input tokens, 1,000 input characters, 1,024 reserved output tokens, request/cost/rate limits. Worst case measured with the real admission function: **3,249** (v4: 3,981). The truncation marker is included in the worst case. |
| Identity | `ExtractionConfig`: the SHA-256 of canonical JSON (sorted keys, compact) over provider, configured model, prompt sha256, schema sha256, taxonomy version + sha256, validator, acceptance policy, guide version, context policy, max input chars and redaction policy. It contains no secrets, URLs or timestamps. Analyses and jobs reference it. Legacy rows stay `NULL` (unknown, never backfilled). The provider-returned model id is stored separately (`provider_model_id`). |
| Uniqueness | Legacy rows keep `(message, provider, model, prompt_version)`. New rows are unique per `(message, extraction_config)`. Both are conditional constraints. |
| Observations | `ExtractionObservation` stores the model's proposal, the immutable `auto_decision`, the current `decision` with source/actor/time/note, the accepted issue and the one mention. `ObservationDecision` is the append-only before/after log. |
| Acceptance | `services/acceptance.py` is the only code that creates or deactivates mentions for tracked analyses (see the policy below). |
| Message status | `succeeded` = nothing unresolved; `needs_review` = a pending observation or a message-level reason. `review_state` (open/complete) records human closure; status stays the automatic outcome. |
| Groups | `ProblemCluster` (inside one Issue bucket; candidate/accepted/merged/retired), `ClusterMembership` (ended, never deleted) and `ClusterEvent` (audit; the max id is the grouping revision). Managers only. Suggestions are lexical and inspectable, never applied. |
| Trends | `trend-v2` with the same thresholds. One eligible population feeds both numerator and denominator, with per-window coverage. `TrendDetectionRun` snapshots. `trend-v1` is unchanged. |
| Evaluation | acceptance-v2 (like v1) scores automatically accepted keys even under `needs_review` and counts partial and unresolved predictions. Legacy configurations keep the "needs_review → no keys" rule. Human review never changes scored predictions. |
| Migration | `0011_observations_identity_clusters_trend_runs`: additive (new tables, nullable FKs, blank-default fields). Three constraint swaps keep the old rule for legacy rows. `0012_review_fixes_shared_mention_alert_fingerprint`: the observation→mention link becomes a shared foreign key (several observations of one root and bucket support one mention) and alerts get `fingerprint_format` (default `''`). Files only. |

### acceptance-v2 (automatic policy; acceptance-v1 differed in the rows marked **v2**)

| Situation | Decision | Counted |
|---|---|---|
| explicit, known_mapping, specific valid key, evidence found with a letter or digit | accepted | yes, even if other observations are pending |
| hedged report | pending `hedged_report` | no |
| known_mapping with an `.other` key | pending `unspecific_subtype` | no |
| taxonomy_gap / insufficient_context | pending | no (visible, discoverable) |
| invalid key, evidence missing or emoji-only, invalid basis/mapping/sentiment, empty description | pending, mapping `invalid_output` (never repaired) | no |
| **v2:** quote found in the stored text but not in the transmitted body (e.g. the unsent truncated tail) | pending `evidence_not_in_transmitted_text` | no (a reviewer may accept it, human provenance) |
| **v2:** same key with overlapping/identical evidence or identical description (a real duplicate) / beyond 4 observations | rejected (`duplicate_observation` / `over_max_observations`) | no; v1 rejected every second observation of a key |
| **v2:** same key, independent evidence and description | both accepted, sharing the root's one bucket mention | the root once per bucket |
| model concern; observations on a question/praise/other message; type/category contradiction | message-wide hold: every acceptable observation becomes pending | no |

**Message-level reasons and human review:**
- Message-level reasons (concern, contradiction, no observations for a complaint) keep the review open until a reviewer closes it with a reason. Truncation is recorded as a reason but holds nothing.
- A reviewer may accept with a corrected key or quote, using the same evidence rules. Accepting a broad `.other` bucket is allowed with real evidence and is logged as `broad_bucket`.
- Rejecting one observation never touches an independent accepted one.

### guide-v1 (one source for prompt, reviewer help and tests)
| Topic | Rule |
|---|---|
| Questions | A reported failure phrased as a question is a complaint; a neutral how-to, capability or release-date question is a question. |
| Precedence | complaint > feature_request > question. A mixed message keeps one primary type and all its independent observations. |
| One observation per problem | Consequences of one problem stay in one observation. An explicit money-back request is its own `refund_request` observation; "please fix it" is not. |
| Context is not a failure | A plan, student status, device or price mentioned only as context is not an observation. |
| Support problems | A generic plea for help is not a support problem; an unanswered contact or unavailable channel is. |
| Changes, losses, outages | These need textual support. A guess is hedged; an error message is not an outage. |
| Missing context | Root only; no guessing at links or images. A bare DM pointer reports nothing. A clearly reported but unspecified problem gets an `insufficient_context` observation. |
| Gap vs. insufficient context | A gap is an intelligible problem without a fitting subtype; insufficient context is not a confirmed non-complaint. |

## 3. Improvement-evidence matrix

Legend: **B** = verified baseline behaviour, **N** = new behaviour, **E** = evidence (tests are offline and simulated), **L** = remaining limitation.

| Failure mode | B | N | E | L |
|---|---|---|---|---|
| Independent accepted observation lost when another needs review | Whole message `needs_review`, **0** mentions | Accepted observation counted; the other stays pending and visible | `test_regression_demonstrations::test_independent_valid_observation…`: **fails on the isolated baseline copy, passes now**; `test_extract_v5::test_valid_observation_is_counted_while_another_is_pending`, `test_rejecting_one_observation_keeps…` | The automatic accept is structural only (see the next row). |
| Structural validity mistaken for semantic correctness | Same limit | Same limit, now stated in the UI and API (`auto_decision`, "Not human-verified") | `test_correct_quote_with_unrelated_category_passes_structural_validation` (a family-plan context quote is accepted: limit demonstrated) | Semantic errors need human review or a measured evaluation. |
| Partial acceptance consistent across persistence, UI/API, reuse, trends and evaluation | n/a | Observation rows + counts; message status and review_state agree; reuse only of `succeeded`; trend-v2 includes the root in both numerator and denominator; evaluation scores auto-accepted keys | `test_extract_v5` (persistence, API counts, reuse), `test_v5_web`, `test_trends_v2::test_partially_accepted_roots…`, `test_v5_evaluation_workflow::test_partially_accepted_keys…` | The denominator includes partially accepted roots whose other observations are pending: their share is a lower bound. |
| Validator-only change overwrites history | Same row key; no new result | New identity, so a new row; the old row is kept | `test_regression_demonstrations::test_validator_only_change…`: **fails on baseline, passes now**; `test_extract_v5::test_validator_only_change_keeps_both_results`, `test_migration_0011` | — |
| Configuration mismatch in jobs / reuse | Prompt-only guard; reuse keyed on validator only | Full identity for jobs and reuse; a job without identity is refused | `test_regression_demonstrations::test_job_stops_when_only_the_validator_changed`: **fails on baseline, passes now**; `test_configuration_mismatch_blocks_reuse`, `test_job_bound_to_identity…`, `test_job_without_identity_is_refused` | Identity covers code configuration, not the provider's hidden model snapshot (the returned id is only recorded). |
| Configuration / cohort mismatch in trend detection | trend-v1 mixes every configuration of a scope; no cohort | trend-v2 requires one identity; cohort ids checked against both splits; other configurations counted as excluded | `test_trends_v2::test_other_configuration_and_legacy…`, `test_cohort_restricts_the_population…`, `test_detect_api_requires_configuration…` | trend-v1 remains available for legacy data and still mixes configurations, as before (labelled). |
| Partially accepted root counted by trend-v1 outside its denominator | n/a before partial acceptance | trend-v1 numerator restricted to succeeded analyses (a no-op for all legacy data: only succeeded legacy analyses ever had mentions) | `test_trends_v2::test_trend_v1_never_counts_a_root_outside_its_own_denominator`; all `test_trends.py` legacy tests unchanged and passing | trend-v1 ignores partially accepted roots entirely; use trend-v2 for extract-v5 data. |
| Unresolved results treated as non-complaints | Only `succeeded` in the denominator; needs_review roots silently absent | Unresolved and failed roots shown per window, never in the denominator | `test_unresolved_and_failed_roots…`, `test_minimum_data_guard…` (100 eligible, unchanged) | — |
| Two operational problems in one bucket; no root double counting | Grouping = taxonomy key only | Accepted groups count distinct roots; candidates are never counted | `test_clusters::test_two_reviewed_groups…`, `test_one_root_counts_once_per_group` | Same-root, same-bucket multi-problem membership is limited by one mention per root and issue. |
| Unmatched intelligible problem disappears | Gap forced into "other" (held or counted as other) | `taxonomy_gap` observation, discovery queue, candidate group, never an alert | `test_clusters::test_unmatched…`, `test_taxonomy_gap_is_discoverable…`; `test_lexical_overlap_can_suggest_a_different_problem` (limit) | The lexical score (`MIN_SCORE` 0.20) is not empirically validated. |
| Reviewer changes keep provenance and invalidate derived snapshots | Corrections create a new human analysis; alerts go stale | Per-observation decisions logged before/after; affected trend-v2 runs/alerts stale; grouping changes stale only the run; actions kept | `test_reviewed_acceptance_records_provenance…`, `test_trends_v2::test_review_decision_marks_run_and_alert_stale…`, `test_grouping_change_marks_only_the_run_stale` | Staleness re-check is a full recomputation (fine at this data size). |
| Complete workflow | — | Import → simulated extraction → review → grouping → trend-v2 (production thresholds, 440 dated roots) → alert review → approved, assigned, completed action → monitoring | `test_v5_evaluation_workflow::test_complete_workflow…` | Mock provider: the workflow is exercised, model quality is not. |
| Baseline safeguards still hold | yes | yes | `test_regression_demonstrations::test_safeguard…` passes on **both**; all pre-existing safeguard tests pass (v3/v4 validator tests now name the legacy version) | — |

**Baseline demonstration run:**
- Run in a temporary worktree `Echovance-baseline-check` (baseline files copied, test database `test_echovance_baseline_check`), removed afterwards.
- Result: `3 failed, 1 passed`. The three defect tests failed on the baseline; the safeguard passed.
- The serving checkout was not modified.

## 4. Measured facts (2026-10-15)
- Tests: **503 passed, 0 skipped**, run on a disposable PostgreSQL test database (after the review corrections).
  - This includes the 5 real-browser tests (Edge, Playwright 1.49.1), which ran and passed.
  - It also includes the migration test, which rolls a disposable database back to 0010 and forward through
    0011 and 0012.
- Checks: `manage.py check` reports no issues; `makemigrations --check` reports no changes.
- Pins:
  - Prompt sha256: extract-v5 `da46264b56193a6958c213a89f022ab5e307aa2a180db3f20cb5a518a1bde441`; frozen extract-v4 unchanged at `6af567ea…bd28f22e6`.
  - Schema sha256: extract-v5 `50be68a3026a831f45a6d8e4fe68686d1d8e9e0b0023bf0fd45ebc520b5c3e91`; frozen extract-v4 unchanged at `b8a38aed…390a621`.
  - The configuration identity hash depends on provider/model and `LLM_MAX_INPUT_CHARS`; it is created on first use, and none exists in `echovance_live`.
- Admission: worst case 3,249 estimated input tokens + 1,024 reserved output tokens, at most $0.00110175 per request.
- Provider calls: zero real calls. Tests force the mock or the openai SDK over `httpx.MockTransport`; the live ledger is unchanged at 37/37.

## 5. What is NOT shown
- **Live semantic quality is unverified.** No accuracy, precision, recall or F1 is claimed. Prompt-content tests prove only that text exists; fake-transport tests prove execution and recording, not model behaviour.
- extract-v5 has no development-pilot evidence, and no unused development message remains.
- The lexical grouping threshold is not validated. A semantic (embedding) scorer would need a bounded comparison experiment first; `clusters.score_candidates` is the single place it would plug in.
- trend-v2 counts describe the analysed public sample, not population prevalence, and imply no causal effect of actions.

## 6. Rollout / rollback and next validation
- **Rollout/rollback:** in `LIVE_RUN_PLAN.md`, "Candidate extract-v5 — proposed rollout and rollback (NOT executed)".
- **Smallest next validation:** a separately authorised check: about 20 new non-split roots, labelled blind by a person first, then 20 extract-v5 requests (≈ $0.022 worst case, within the $0.05 monthly cap after the owner raises the lifetime ceiling 37 → 57). It is not held-out evidence.

## 7. Independent review (2026-10-15) and corrections

The reviewer checked archive `da3c6f0330af5be128fb8d36c639ba3834ed7c4af2cd8245598567138cba736b` (474 tests: 469 passed,
5 Edge tests skipped on Linux/SQLite) and reproduced seven findings with eight synthetic probes. All eight also failed
here on PostgreSQL before the corrections (`8 failed`). After them:

- the reviewer's ORIGINAL probe file: 7 passed, 1 failed. The R1 probe now fails earlier than its assertion because its
  own first triple-only `select_predictions` call raises the intended ambiguity error before its `pytest.raises`;
- the same file with only R1 adapted to the new explicit selector (it still requires refusal of the ambiguous triple
  and additionally checks each identity's own score): 8 passed;
- the probes and further cases are in `tests/test_review_regressions.py` (29 tests).

| # | Finding | Correction | Evidence |
|---|---|---|---|
| R1 | Evaluation selected by provider/model/prompt only; with two identities the dict silently kept the older row | `EvalConfig.extraction_config_hash` and `evaluate_ai --extraction-config`. An explicit identity must exist and match the triple. A triple shared by several identities (or identity + legacy rows) is refused as ambiguous. Two rows for one message are refused. Report and provenance name the identity; legacy selection unchanged | `test_review_evaluation_refuses_ambiguous…` (each identity scored from its own prediction: recall 0.0 vs 1.0), `test_identity_must_match…`, `test_evaluate_command_takes_an_explicit_identity`, `test_legacy_triple_selection_is_unchanged` |
| R2 | Alert fingerprint covered the current window only; baseline-only changes left alerts fresh, also after redetection | `alert-fp-v2`: eligible roots and the issue's counted mentions of the current AND every baseline window, configuration, cohort, scope, rule version, thresholds. Checked before reuse and before the insufficient-data early return. Alerts of an older format are marked stale. Values, reviews, actions and revision links are kept | `test_review_baseline_only_change…` (2,2,2 → 12,12,12; action kept), `test_review_redetect…`, `test_newly_insufficient_data…`, `test_older_fingerprint_format_is_not_trusted` |
| R3 | A bucket correction left a counted membership in the old bucket's group | `acceptance.decide` ends memberships in other buckets in the same transaction (audited before/after buckets); the observation reappears in discovery; counting checks the member's effective bucket | `test_review_changed_bucket…`, `test_bucket_correction_keeps_other_observations_memberships`, `test_counting_ignores_a_member…` |
| R4 | A reviewer-corrected invalid/context observation could not be grouped | Grouping uses the effective reviewed state (`decision`, `issue`); the model's `mapping` stays as provenance; unreviewed invalid/context rows stay blocked | `test_review_corrected_invalid_observation…`, `test_unreviewed_invalid_or_context…` |
| R5 | Temperature and output-token limit were not in the identity | `extraction-identity-v2` adds the request parameters reported by the provider object that sends the request (omitted vs explicit temperature; unreported → explicit marker). Jobs and analyses use the sending client's identity | `test_review_configuration_includes…`, `test_each_request_setting…`, `test_identity_comes_from_the_client…`, `test_provider_without_reported_parameters…` |
| R6 | A second observation with the same key was rejected merely for sharing the taxonomy key | Duplicates are now overlapping/identical evidence or identical descriptions. Independent same-bucket observations share the root's one mention (`ExtractionObservation.mention` is a foreign key) and can join different groups. A mention stays active while any accepted observation supports it | `test_review_independent_same_bucket…`, `test_same_bucket_observations_join_different_groups…`, `test_supersession…`, `test_real_duplicates_are_still_suppressed`, `test_second_acceptance_in_the_same_bucket_shares…` |
| R7 | Evidence was located in the full stored text, so an unsent truncated tail could count automatically | The analysis passes the transmitted body (in memory only, never stored); automatic evidence must occur in it AND in the stored source. A reviewer may still accept tail evidence with human provenance | `test_review_evidence_cannot_come_from_unsent…`, `test_visible_prefix_evidence…`, `test_outbound_redaction_does_not_break…`, `test_reviewer_may_accept_tail_evidence…` |

**Remaining limits after the corrections:**
- When the same quote occurs both before and after the truncation point, the stored span is the first occurrence.
- ~~A shared bucket mention shows the evidence of one supporting observation, not of each.~~ Corrected by R8 (section 8):
  each observation keeps its own accepted evidence; the shared mention still shows one representative quote.
- The staleness re-check recomputes every fresh trend-v2 run and alert in full; acceptable at this data size.
- Concurrency was tested only through the existing row locks.
- None of this measures live semantic quality.

## 8. Second independent review (revision 2) — finding R8 and its correction (2026-10-17)

Reviewed source: revision-2 archive `e5c46ce51f08f6419392f193ed392c144d6148e67b05aed5d0805a3da4b17931`. The worktree
was byte-identical to that archive before this change. The reviewer's package (`Echovance_V5_R2_Independent_Review.zip`,
sha256 `21b942bb…7b915`) was not on this machine, and the Drive copy needs sign-in. The two probes in
`tests/test_review_r8.py` are therefore **reconstructed under the reviewer's test names** from the reported defect.
The owner should re-run the original probe file.

| # | Finding | Correction | Evidence |
|---|---|---|---|
| R8 | Observations sharing a bucket mention had no evidence of their own. A reviewer's corrected quote for a non-representative supporter was lost. `ObservationDecision.before/after` recorded the shared mention's quote, which could belong to another observation. Rejecting the representative restored the remaining supporter's *model* quote instead of its reviewed one. Correcting the representative's own quote while another supporter existed left the old quote on the mention. | `ExtractionObservation.accepted_evidence_text/start/end` (migration `0013`). The value is the model quote for an automatic accept and the reviewer's quote for a human accept, and it is cleared on rejection. `acceptance._sync_mention` re-derives the shared mention from its accepted supporters (active while any supports it; quote of the lowest-index supporter). The snapshot records the observation's own evidence plus `evidence_source` and `mention_evidence`. The proposal, mapping and `auto_decision` are untouched, and the log stays append-only. Backfill fills only observations still accepted by the automatic policy. Human-accepted rows from before 0013 stay unknown and are never reconstructed. | `tests/test_review_r8.py`: 5 failed on the unmodified revision-2 source, 5 pass now. `tests/test_migration_0013.py` covers the backfill rule. |

**Verification (2026-10-17, disposable PostgreSQL 16.14 databases, no network, zero provider calls):**
- Full suite with the reviewer's ORIGINAL first-review probe file temporarily added: 517 collected, 516 passed, 0
  skipped. The 5 Edge browser tests ran. The single failure is the original R1 probe, failing exactly as recorded for
  revision 2: its own first triple-only call raises the intended ambiguity error. The other 7 original probes pass.
- Release suite (without that temporary file): see `README.md` "Tests".
- A copy of the pre-v4-pilot backup of `echovance_live` (at 0010) was restored into a throwaway database. It was
  migrated 0010 → 0013 with unchanged row counts and no identity backfilled, `check` was clean, it was rolled back to
  0010, and then the copy was dropped. `echovance_live` itself was not touched.

### Final verification with the reviewer's original package (2026-10-17)

The review package (sha256 `21b942bba03f833d541c990dfacbb8b828f95330265a3e3d978506b3ebe7b915`) was recovered, and its
internal manifest matches. The reviewer's unchanged `test_shared_corrections.py` (2 R8 tests) and `test_adapted_probes.py`
(8 probes) were run from outside the repository, as described in its REVIEW.md:
- release commit `5ade98f`: 10 passed;
- control on the revision-2 source: 8 passed, 2 failed, with the reviewer's assertion messages.

Checking the reviewer's acceptance criteria (`CLAUDE_FIX_PROMPT.md`) found three remaining gaps, corrected here:
1. A repeated review with blank fields reverted to the model's key and quote. It now starts from the observation's
   effective state (accepted issue and stored span).
2. Grouping text and the group page used the model quote for accepted observations. They now use the accepted quote.
3. The changed review semantics were not versioned. `acceptance-v3` now names them; its automatic decisions are
   identical to `acceptance-v2`. The identity hash therefore changes. No persistent extract-v5 identity exists, so
   nothing is rewritten.

Covered by the new lifecycle checks in `tests/test_review_r8.py`.
