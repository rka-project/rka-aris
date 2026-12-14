# Empirical data sources: pitfalls and checks

Adapted from edwinhu/workflows @ f5db845 (README states MIT; the repo has no LICENSE file). Rewritten in our own words. The originals are at `https://github.com/edwinhu/workflows/tree/f5db845/`:

- WRDS: `skills/wrds/{SKILL.md,references/linkage.md,references/crsp.md}`
- CRSP v2: `skills/crsp-v2/{SKILL.md,references/known-differences.md,references/queries.md}`
- CRSP-LSEG splice: `skills/crsp-lseg-splice/{SKILL.md,references/coverage.md}`
- EDGAR: `skills/edgar/SKILL.md`, `skills/edgar/references/{edgar,sec-gov,sec-text-search,wrds-forms-tables}.md`, `skills/blaw-edgar-search/SKILL.md`
- Name matching: `skills/fuzzy-name-matching/{SKILL.md,references/fuzzy-name-matching.md}`
- Replication: `skills/replicate-paper/SKILL.md`, `skills/replicate-paper/references/{worked-example,closing-and-disclosure}.md`
- Citations: `skills/cite-check/{SKILL.md,references/existence.md}`

Numbers below are the author's measurements at his vintage; re-measure before relying on them. (inferred) marks our reading, not his text.

## 1. WRDS access and query discipline

**In the workbench, WRDS is reached only through the Gateway Tools MCP server** (`wrds_status`, then `wrds_export` for an enabled template; see `/etc/claude-code/CLAUDE.md`). No direct PostgreSQL, SSH or SAS access exists there, and none may be set up. The notes below describe WRDS itself; use them to choose templates, to ask the PI for new ones, and to check what an export contains.

WRDS serves data over PostgreSQL (`wrds-pgdata.wharton.upenn.edu`, port 9737, credentials in `~/.pgpass`) and a SAS/SGE compute grid reached by `ssh wrds`.

| Pitfall | What goes wrong | Check that catches it |
|---|---|---|
| Heavy work on the login node | Parsers, bulk reads or SAS runs on the shared login node get the account flagged and the job killed. | Anything over about 30 seconds goes through `qsub`, sharded as an array job (`-t 1-N`). Test with a one-task array, not a login-node run. |
| One serial grid job over a corpus | Legal but slow. The author measured hours of serial scans that a 50-way shard does in minutes. | Shard by year or file list. Prototype detection rules locally on a few hundred files, then run at scale once. |
| Missing standard filters | Compustat without `indfmt='INDL'`, `datafmt='STD'`, `popsrc='D'`, `consol='C'` admits duplicate firm-years from other formats (inferred). | Write the filter list before the query. Assert one row per `(gvkey, datadate)`. |
| String-formatted SQL | Injection and quoting bugs. | Bind parameters (`%s`, `= ANY(%s)` for lists). |
| Functions on indexed columns | `year(date)=...` forces a full scan; in SAS it can turn minutes into hours. | Filter with date ranges (`BETWEEN`). |
| Declaring success at "query ran" | A clean exit says nothing about the data. | Inspect a sample, check the row count, count NULLs in key columns, confirm min/max dates. |

## 2. CRSP

**Identifiers.** PERMNO identifies a security (one share class). PERMCO identifies the issuing company. Dual-class firms have several PERMNOs under one PERMCO. Returns and volatility belong at PERMNO. Firm size, total shares and institutional ownership belong at PERMCO, summed across classes. A per-class numerator over a company-wide denominator understates ownership ratios by 2 to 10 times for dual-class firms.

**Format change (SIZ to CIZ).** Legacy SIZ tables (`crsp.dsf`, `crsp.msf`, `crsp.dsedelist`, `crsp.stocknames`) stopped with the December 2024 data; only CIZ (v2) is updated. Both share the `crsp` schema, so only the table name tells you the format. CIZ tables are CRSP-native (`crsp.stkdlysecurityprimarydata`, `crsp.stkmthsecuritydata`, `crsp.stksecurityinfohist`) or WRDS-built convenience tables with a `_v2` suffix (`dsf_v2`, `msf_v2`).

| Pitfall | What goes wrong | Check |
|---|---|---|
| Querying SIZ past 2024 | No error. The panel is silently short and the regression still runs. | Print `max(date)` of the table you use and compare it with the sample end. |
| Porting `shrcd IN (10,11)` as one column | CIZ splits it into five columns. Filtering on `securitysubtype='COM'` alone admits ADRs, REITs and foreign-incorporated firms. `sharetype='COM'` returns zero rows. | Require all five: `sharetype='NS'`, `securitytype='EQTY'`, `securitysubtype='COM'`, `usincflg='Y'`, `issuertype IN ('ACOR','CORP')`. Compare counts against a known benchmark. |
| Porting `exchcd IN (1,2,3)` | `primaryexch IN ('N','A','Q')` also carries halted and suspended records. | Add `conditionaltype='RW'` and `tradingstatusflg='A'` to match the legacy filter. |
| Filtering on the header table | `stksecurityinfohdr` applies today's classification to the whole history, which imports survivorship. | Join `stksecurityinfohist` with `date BETWEEN secinfostartdt AND secinfoenddt`. |
| Adding delisting returns | CIZ already embeds the delisting return in `dlyret`/`mthret` (row flagged `dlyprcflg='DA'`). Adding `stkdelists` returns double-counts. | Use returns as-is. Use `stkdelists` only for delisting reasons. An inner join to it keeps only delisted firms. |
| SIZ-era delisting code | Code that never merged delisting returns drops the loss on failure and biases returns up. (inferred, standard) | For pre-2025 SIZ replications, confirm how the paper treated delistings and state it. |
| `abs(prc)` and recomputed cap | CIZ prices are always positive (bid/ask midpoints flagged `dlyprcflg='BA'`), and `prc × shrout` differs from CRSP's `dlycap` by rounding. | Filter on the flag; read cap (in $ thousands) off the row. |
| Expecting `mthret` to equal legacy `ret` | CIZ builds the month by compounding daily returns, reinvesting dividends at the ex-date. WRDS found thousands of stock-months differing by more than 5%. | When replicating a SIZ-era paper, say the monthly series differs by construction. Do not tune until it matches. |
| CUSIP naming inverted | CIZ `cusip` is the historical CUSIP; `hdrcusip` is the latest. Ported joins change meaning. | Use date-effective `cusip` for point-in-time matches. |
| Duplicate rows in `_v2` tables | A month with two distributions (dividend plus split) duplicates the stock row. | Assert uniqueness on `(permno, date)`; use the CRSP-native tables when it matters. |

The CRSP-Compustat link (`crsp.ccmxpf_lnkhist`) did not change with CIZ (section 5).

## 3. CRSP-LSEG splice

Only for panels that must run past CRSP's annual cutoff (the last December). LSEG is keyed on RIC, so the join goes through CUSIP.

| Pitfall | Check |
|---|---|
| Concatenating price levels. LSEG back-adjusts history to today's share basis; CRSP reports prices as traded. A post-cutoff reverse split prints a fake +900% seam return. | Chain forward from CRSP's last price with LSEG daily total returns. Pull LSEG starting on the cutoff date itself, and record the CRSP/LSEG price ratio on that overlap day per security. A ratio far from 1 flags a corporate action or a bad link. |
| LSEG total return is in percent; CRSP is decimal. | Divide by 100 at the boundary; compare overlap-month returns. |
| LSEG returns are calendar-padded, so delisted stocks keep emitting flat rows and coverage looks near-complete. | Count coverage from the price series and inner-join returns to it. |
| A US CUSIP resolves to a foreign listing (Tradegate, Munich), so a euro series enters as a dollar price. The author measured roughly 3% of resolved RICs; the doc also quotes 4.3% elsewhere. | Whitelist US venue suffixes before pulling. Compare CRSP ticker with LSEG ticker. |
| Presenting the result as CRSP data. | Keep a `source` column (CRSP or LSEG) downstream and say so in the paper. |

## 4. EDGAR

**Form types that matter here.** 10-K, 10-Q, 8-K (with item numbers, for example 1.01 material agreement, 2.02 earnings, 4.02 non-reliance, 5.02 officer changes), DEF 14A, S-1, Forms 3/4/5, SC 13D/13G (renamed SCHEDULE 13D/13G in recent years), 13F-HR, Form D, N-PX, N-PORT. Amendments (`/A`) are separate submissions with their own accession numbers. For ICO work, Form D and the absence of any registration are likely the relevant filings (inferred).

**Filing index.** On WRDS, `wrdssec_all.wrds_forms` lists one row per filing per header CIK (filer, subject company, issuer, reporting owner), with `accession` and `wrdsfname` (the on-disk path). `wrdssec_all.wrds_forms_reg` gives each CIK's role and parsed header fields (state of incorporation, SIC, address, former names). There is no `edgar` schema on WRDS.

**Full-text search.** Three routes, none complete. SEC full-text search (2001 on) returns hits per document, capped at 10,000. WRDS `wrds_sec_search` matches per filing with stemmed Postgres text search and misses late text in long filings and words glued by extraction. Bloomberg Law matches per exhibit, unstemmed, through its UI only; never call its API.

**SEC.gov rules.** Send a User-Agent with a real name and contact email; a spoofed browser agent gets a 403. Stay under 10 requests per second. Use sec.gov only for one-off filings, filings newer than WRDS's index, rules releases and XBRL APIs. Bulk text comes from the WRDS file store, one copy per round.

| Pitfall | Check |
|---|---|
| Counting rows as filings. `accession` is not unique in `wrds_forms`. | Count `DISTINCT accession`. |
| `cik = X` also returns filings where X is the subject or reporting owner. | Join `wrds_forms_reg` and filter on role when the role matters. |
| Using `fname` for bulk pulls. It is the EDGAR path; the tar step fails per file, exits 0, and writes an empty archive. | Use `wrdsfname`; compare files received with files requested. |
| Amendments double-counted, ignored, or allowed to overwrite history. An `/A` may replace only some items, and it was filed later than the original. | Keep every accession. Build item-level, as-of views: for an analysis dated t use only filings with filing date ≤ t, and take each item from the latest filing that actually contains it. State the rule. |
| Base form plus `/A` in full-text search returns only amendments. | Pass base forms only. |
| Phrase counts from one search route. | Treat hits as candidates, union routes, check the exact wording in the downloaded exhibit, and report the exact query with any count. |
| Hit cap. A `hits.total` of 10,000 with relation `gte` is not a count. | Split by date until each slice reports an exact total. |
| Exhibit incorporated by reference lives under another CIK. | Resolve by accession, not by the citing firm's CIK path. |
| Older SGML doubles a leading dot on body lines, corrupting text. | Extract documents with a tested parser, not a fresh regex. |
| WRDS index lags about one business day. | Check `max(fdate)`; fetch only newer filings from sec.gov. |

## 5. Entity and name matching

**Real links first.** Use a crosswalk before any name match, and always respect its date range; a bare equi-join over-counts across reassignments.

- gvkey to PERMNO: `crsp.ccmxpf_lnkhist`, with `linktype IN ('LU','LC')`, `linkprim IN ('P','C')`, and the date between `linkdt` and `COALESCE(linkenddt, far future)`. Some gvkey-years still match several PERMNOs; deduplicate by an explicit rule.
- CIK to gvkey: `wrdssec.wciklink_gvkey`, honoring its date columns and link-quality flag. CIK to CUSIP: `wciklink_cusip`.
- Ticker to CIK: `wciklink_ticker`. Tickers are reused (GM maps to two CIKs), so keep the row whose date span covers the event. Never use ticker as the only key.
- CUSIP comes in 6, 8 and 9 characters; normalize before joining.
- Vendor-internal ids (PitchBook, Thomson insider person ids, ISS ids) never cross vendors.

Before matching names, look for a shared identifier hiding in a path, accession or header. In one case a name crosswalk reached 59% of the target while the CIK in the filing path reached 99%.

**Fuzzy procedure, in order.**

1. Normalize both sides: uppercase, punctuation to spaces, strip entity suffixes and titles.
2. Exact join on the normalized name within a scope key (issuer, year, geography). Measure the hit rate. Under about 70% means normalization needs work, not fuzzier matching.
3. Exact global join on names that are unambiguous.
4. Fuzzy pass on residuals only, scoped: character n-gram TF-IDF (word-boundary-padded, n of 2 to 4) with cosine similarity. Fit the vectorizer once on the full combined corpus; per-subset fits make scores incomparable.
5. Global fuzzy pass on what remains, at a higher threshold. Deduplicate the right side first, because ties resolve by row order.
6. Leave the rest unmatched. Never force a match.

Thresholds: accept 0.95 and up; 0.85 to 0.95 when scoped; 0.75 to 0.85 only tightly scoped; discard below 0.75; global passes need 0.90. Character similarity is not meaning ("IBM" never matches "International Business Machines"). Under about 5,000 rows a side, use edit distance (RapidFuzz).

**Audit.** Report the hit rate at each stage separately. Hand-inspect a sample of accepted pairs near each threshold before claiming any rate. Keep the match stage and score on every linked row so the audit can be rerun.

## 6. Replicating a paper

| Step | Rule |
|---|---|
| Source | Work from the version of record, converted to text, and cite by page or line each target cell, sample filter, variable definition, window and winsorizing choice. A working paper only: say the published values may differ. |
| Prediction lock | Before computing any estimate, write the target cells, published sign, significance threshold, window and pre-specified robustness. Get PI approval and hash the file. After the first estimate only the PI changes the bar, and their words go in verbatim. |
| Derive the bar | Published SE = abs(coef) / abs(t); from p only, use the normal quantile. 95% CI = coef ± 1.96 SE. Stars only: the CI is undetermined; ask. A gated cell passes when the sign matches, significance matches the printed level, and our estimate lies within the published CI (compatibility). Matching stars alone is not a reproduction. |
| Nulls | Gate only cells significant in print. A printed null is checked by compatibility, not by our own insignificance: our estimate must sit inside the published confidence interval, and our CI must be no more than about 1.5x as wide (inferred threshold; set it in the lock). A noisy replication that is "also insignificant" has not reproduced a null. Never a search target. |
| Joint rule | All gated cells must pass on one specification; passes on different specifications do not combine. |
| Sample first | Reproduce on the paper's own sample and window before any extension. Data short of that window means fix the pull. |
| Sample reconciliation | Compare N and summary moments with the paper's Table 1 (inferred as the standard first check). A non-outcome moment moving toward the paper supports a reading of the text; a rising t-statistic does not. |
| In-design search | Only if the PI authorizes it after a failed reproduction. Each deviation is a reading the paper's text allows, declared with its page cite before estimation and logged in an append-only ledger. No threshold tuning, added controls or outcome selection. SE-only changes never count as a hit. |
| Closing | Check any hit against the published table yourself. A searched hit is reported as searched, with the step count, stacked deviations and what it fails to survive; it never changes the locked verdict. "Not reproduced" is a result, with the best row per cell. |
| Format caveat | SIZ-era monthly returns will not reproduce exactly on CIZ (section 2). Say so. |

## 7. Citation support checking

- Check existence first. Compare each bibliography entry's fields (title, authors, year, venue, volume, pages, DOI) against CrossRef or OpenAlex. Title and authors matching with another field off is a field error; no match, or a DOI resolving to another title, needs a manual search. Court cases go to a docket database (FJC on WRDS).
- Check support against full text, not abstracts. Split each citing sentence into separate assertions and judge each one against the source's text. Partial support then reads as "2 of 3 points supported".
- Judge only points checkable against the cited work alone and clearly attributed to it; list the rest as not checkable.
- Every "supported" verdict must quote the source verbatim at a locatable sentence. A verdict with no locatable evidence is downgraded.
- The negative verdict is "inconclusive", meaning go read the source. Reading one source cannot show it refutes a claim.
- Compound cites pass if any one cited source supports the point. Resolve `Id.` and `supra` to the right source, or flag them as unresolved.
- Missing full text is its own status. Fetch the source before judging; never judge from memory.

## What to record in RKA

Map each data step to a record. All calls take `project_id`.

- **Locked spec and sample filters:** `create_experiment` before the first estimate. `protocol` holds tables, every filter from sections 1 and 2, link rules, window and winsorizing; `baselines` holds the paper's cells with derived SE and CI; `success_criteria`/`failure_criteria` hold the locked bar; add `commit_sha`. Plan version 1 is the lock.
- **Any bar or sample change:** `append_experiment_plan` with the PI's words verbatim in `reason`. Never edit version 1.
- **Each estimation run:** `create_experiment_run` on the plan version, with `command`, `config` (switches as key=value) and `runner` (`cluster` for SGE); close it with `transition_experiment_run`.
- **Each estimate:** one `record_experiment_observation` per cell, `kind="metric"`. `value_real` = coefficient, `sample_size` = N, `uncertainty_note` = "SE, t, p, clustering, FE", `direction` set from the bar. A searched step's `summary` starts with its step id and the total searched count.
- **Each data pull:** `record_note` with `type="log"`: the exact query or script path, tables, data vintage (`max(date)` or `max(fdate)`), pull date, and row counts after each filter, with the CRSP and CCM filters verbatim.
- **Each link or match stage:** `record_note` with `type="log"` giving hit rate per stage, thresholds, and the inspected-pair sample size.
- **Downloaded datasets and filings:** `register_source` with `source_kind="file"` (parquet, extracted filing text) or `"url"` (sec.gov, data.sec.gov), `expected_content_hash`, and `provenance` holding accession, CIK, form and query. Use `add_evidence_locator` to tie an observation to the exact file rows or pages.
- **Independent check:** `record_execution_audit` on the run or observation.
- **Citations:** `record_literature` for each source used, and a `record_note` with `type="log"` holding the cite-check summary (counts per verdict, unresolved items).
- **Non-replication or fragile hit:** an observation with `direction="negative"` or `"inconclusive"`, and the disclosure paragraph in its `summary`.
