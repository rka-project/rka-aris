# Track: empirical finance / economics / social-science paper

For work like ico-audit and filing. The analysis rules in
[empirical-integrity.md](empirical-integrity.md) and the data notes in
[empirical-data-sources.md](empirical-data-sources.md) apply throughout.

| # | Stage | Run | RKA records | PI decision |
|---|---|---|---|---|
| 0a | Read the papers the design rests on | `rka-aris lit fetch`, read, `process_paper` with body passages; `rka-aris lit request` when no full text | full text registered as a source; passages as claims | every full-text request; any `WAIVE` |
| 0 | Question | `hypothesis-generation` | research question as `record_decision` (kind `research_question`) with its notes | the question |
| 1 | Pre-analysis plan | `statistical-power` for N / MDE | `create_experiment`: hypothesis, DV, regressors, controls, sample filters, estimator, SE clustering and why, specification space, parameter table, canonical sample window | **lock the plan before any estimate** |
| 2 | Data | data-source notes; WRDS / CRSP / EDGAR pulls | one log note per pull (source, query, vintage date, rows); coverage table; join diagnostics; sample waterfall; downloaded files via `register_source` | gaps that need a re-pull or a disposition |
| 3 | Estimation | `statsmodels`, `statistical-analysis` | one run per estimation pass; one observation per estimate (coefficient, unit, N, SE and clustering); specification curve and ≥1 extra robustness check | any post-results change (R4) → checkpoint, then `append_experiment_plan` |
| 4 | Claims | — | note → candidate → promote; `set_claim_scope` with sample window, universe and identification assumption; `review_claims` evidence status | promotion, scope, status |
| 5 | Ledger | `scripts/rka_narrative.py` | — | headline finding; venue |
| 6 | Draft | `/paper-plan`, `/paper-write`, with the `writing-econ` and `writing-general` skills loaded | — | — |
| 7 | Tables and figures | regression tables exported to `results/*.csv`; `scientific-visualization` | tables registered as sources | — |
| 8 | Audit | `/paper-claim-audit` (reads `results/*.csv`), `/citation-audit`, `peer-review` as a simulated referee (statistics and reproducibility). `/kill-argument` returns NOT_APPLICABLE here | `rka-aris sync` | every narrowing |
| 9 | Polish | `de-ai-revise` (Edwin Hu; corpus-gated, keeps the register's vindicated phrases); wrapped in `numbers_diff.py`, then `/paper-claim-audit` again | sync | — |

What K-Dense does not cover: there is no ready IV, difference-in-differences or
panel-event-study workflow. The acceptance checks for each design are in the
"Design-specific checks" table of [empirical-integrity.md](empirical-integrity.md);
write the code by hand under the same plan-lock and SE rules.

Writing rules specific to this track (from the econ register): every
coefficient appears with its standard error and economic magnitude; the
identification assumption is named wherever the strategy is described;
sections are cross-referenced as "Section N".
