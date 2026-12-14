# Empirical integrity rules, recorded in RKA

Adapted, in our own words, from the `rules/ds-*.md` files of Edwin Hu's
workflows (github.com/edwinhu/workflows @ f5db845, MIT per its README; originals at
https://github.com/edwinhu/workflows/tree/f5db845/rules). His
plugin enforces these with hooks; here the enforcement point is RKA: each rule
names the record that proves it was followed.

| Rule | What it requires | RKA record that proves it |
|---|---|---|
| Lock the specification | DV, regressors, controls, sample filters, estimator, SE choice and the full specification space written down **before** the first regression. Also record what was already seen at lock time (data explored, descriptive statistics, any earlier estimates), because an immutable plan does not by itself prove it was written blind | `create_experiment`; its plan version 1 is immutable; a `record_note` stating prior data access, written before the first run |
| Confirmatory or exploratory | An estimate from the locked plan is confirmatory. Anything from a change made after results were seen is exploratory, **even when the PI approves the change**: approval permits the analysis, it does not make it confirmatory | `exploratory` or `confirmatory` in each observation's summary and in the claim's scope conditions |
| R4: no post-results changes | Switching estimator, sample period, controls or DV after seeing results stops the run and goes to the PI | `submit_checkpoint` (type decision); on approval `append_experiment_plan` with the reason |
| Specification curve | Enumerate the specifications that are each justified and not redundant (two controls that measure the same thing are one choice, not two). Report the whole curve and a **joint test** of it under the null (permutation or bootstrap, as in Simonsohn, Simmons and Nelson 2020), not a vote count. Share-significant figures (Edwin's >80% / 50-80% / <50%) are descriptive warning signs only: redundant or low-power specifications inflate or deflate them. One choice that flips the result is the story | one observation per specification, one observation for the joint test, and the plot as a source |
| One more robustness check | At least one of placebo, IV, RD bandwidth, permutation/bootstrap inference, leave-one-out | observations on the same experiment; failures recorded with direction `negative` |
| Match standard errors to the data | Panel: cluster by firm at least. Groups: cluster by group. Time series: Newey-West. DiD: cluster by treatment unit. Two-way when both dimensions matter. Cluster at the level of treatment assignment; if unsure, the higher level | the clustering level and reason in the plan; SE in each observation's `uncertainty_note` |
| Statistical validity | Each claim type has its test: effects by regression with correct SEs; group differences with assumption checks; trends with stationarity checks; correlations with CIs; fit out of sample | test name and assumptions in the observation summary |
| Sample waterfall | Starting N, every drop with count and percent, final N. Flag selection risk if more than 20% is dropped | `record_note` type log with the waterfall table |
| Coverage | One canonical sample window. For each source, required span (union of every task that uses it) against actual min/max; every gap closed or explained | log note with the coverage table, before estimation |
| Join diagnostics | Every merge prints left/right rows and unique keys, result rows, unmatched rows, post-join duplicates **by key**. Row count rising after a join means many-to-many until shown otherwise. >10% unmatched is a warning; many-to-many stops the run | log note per key join (CIK, PERMNO, GVKEY links especially) |
| Name every analytic parameter | Filters, winsorization levels, caps, windows, minimum observations, thresholds live in one config with a rationale. A convenience value gets a robustness panel | parameter table inside the plan version |
| Rerun equivalence | Running the pipeline twice yields the same output; no append-mode writes | rerun check noted in the run's log note |

## Design-specific checks

The table above holds for every design. These are the checks a referee asks for by design; record each as an observation (direction `negative` when it fails).

| Design | Checks |
|---|---|
| Instrumental variables | First-stage strength with an effective F statistic robust to heteroskedasticity and clustering (Montiel Olea and Pflueger); weak-instrument-robust inference (Anderson-Rubin) when the first stage is not strong; the exclusion restriction argued in words, with any testable implication tested |
| Difference-in-differences | Event-study plot of pre-period coefficients; with staggered adoption, a heterogeneity-robust estimator (Callaway and Sant'Anna; Sun and Abraham; de Chaisemartin and D'Haultfoeuille) beside two-way fixed effects; clustering at the treatment level; wild cluster bootstrap when clusters are few |
| Regression discontinuity | Robust bias-corrected inference with data-driven bandwidth (Calonico, Cattaneo and Titiunik); a density test for manipulation at the cutoff; covariate balance at the cutoff; bandwidth and polynomial sensitivity |
| Event studies (finance) | The normal-return model and estimation window fixed in the plan; cross-sectional dependence when event dates cluster; test statistics robust to event-induced variance |
| Many outcomes or subgroups | A family declared in the plan and a multiple-testing correction across it (for example sharpened q-values) |

None of these has a ready K-Dense workflow. `statsmodels` covers OLS and GLM; use `linearmodels` for IV and panel models and the authors' reference packages (`rdrobust`, `did`) where they exist.

## How a result becomes a sentence

1. The estimate is an observation: `value_real` the coefficient, `unit`,
   `sample_size` N, `uncertainty_note` "SE 0.012, clustered by firm".
2. The finding is written as a note, staged as a candidate, promoted by the PI.
3. `set_claim_scope` records the conditions (sample window, universe,
   identification assumption) and the falsifier.
4. `review_claims` sets `evidence_status`. Only then does the renderer put it
   on the main line.
