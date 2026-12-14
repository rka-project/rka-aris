---
name: research-writing
description: "Writing stage for a paper or proposal whose claims and evidence live in RKA. Renders RKA's adjudicated claims into the files ARIS paper-plan / paper-writing read, sequences the writing skills (ARIS, K-Dense, academic-humanizer, anti-defensive-writing, review-academic-writing) in a fixed order, resolves their style conflicts with one precedence rule, and writes audits back to RKA. Use when the user asks to plan, draft, revise, or audit a manuscript for an RKA project, including empirical finance / social-science papers (econ register and empirical-integrity rules adapted from Edwin Hu's workflows)."
argument-hint: "<rka project_id> [— paper: ml|empirical|proposal] [— venue: ...]"
---

# Research writing on top of RKA

RKA holds what is true: claims, their evidence status, their scope, the
observations behind them. ARIS and the other writing skills turn that into
prose. This skill decides the order they run in and which rule wins when they
disagree. It never generates prose from nothing. Every sentence that states a
result must trace to an RKA record.

## Before anything

1. Pin the project. Every RKA call takes `project_id`. Read `status` and open
   `checkpoints` first.
2. Pick the track from the argument or the project: `ml` (conference paper,
   ARIS-native), `empirical` (finance / economics / social-science journal),
   or `proposal` (NSF / NIH). Read the matching pipeline:
   - [references/pipeline-ml.md](references/pipeline-ml.md)
   - [references/pipeline-empirical.md](references/pipeline-empirical.md)
   - proposal: use the ML pipeline's stages 1, 3, 6 and academic-humanizer Layer 6.
3. Read [references/precedence.md](references/precedence.md). It is short and
   it overrides every other writing skill's style rule.

## Literature is read in full before it decides anything

A paper that a decision, a claim's evidence assessment, a cluster synthesis or
an answered research question rests on must have been read in full. An
abstract, a search snippet or an ARIS wiki summary is not enough. The
workbench enforces this; outside it, follow the same steps by hand.

1. `rka-aris lit fetch <lit_id>` asks the RKA gate to register the full text:
   the gate looks for an open copy itself (the PI's Zotero library, arXiv,
   OpenAlex, CORE) and saves the text it extracted where you can read it.
   `--file <pdf> --mission mis_...` sends a copy you have; it counts only after
   the PI confirms that the file is the paper: status stays `unconfirmed` and a
   `[FULLTEXT-CONFIRM ...]` checkpoint is raised (once). The same confirmation
   is asked if you change the paper's title, DOI or URL. Do not wait; carry on
   with the paper cited for existence only. A file that is only an abstract
   page is refused.
2. Read it. Record at least two verbatim passages from the body (not the
   abstract) with `process_paper`, each with the note on what it supports.
3. `rka-aris lit status <lit_id>` must say `read` (not `unconfirmed`). The gate
   recomputes this every time against its own copy of the text: the passages
   must be found in it, or the paper is `quote_not_found`.
4. Cannot get the full text: `rka-aris lit request <lit_id> --why "<what it
   decides>"` raises it to the PI without stopping the run. Do not wait: cite the paper
   for existence only, rest no decision or claim on it, and carry on. Only
   the PI answers it: by providing the PDF, or by resolving it with
   `WAIVE: <reason>`.

In the workbench the RKA gate enforces this on every write that reaches RKA,
from any tool: a decision (recorded, superseded, updated, presented), a
claim's evidence status, a cluster at a committed confidence, or an answered
research question that rests on an unread paper is refused with HTTP 403, rule
`literature`, naming the paper; so is resolving a full-text request or
confirmation. Follow the `instead` in the refusal; do not look for another
route. The renderer holds back a claim that rests on an unread paper. `rka-aris
lit audit` lists every active decision and assessed claim still resting on one.

## Render the claim ledger from RKA

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/rka_narrative.py" --root . \
  [--claim clm_... ...] [--rq dec_...] [--angle "short query" ...]
```

It reads `.aris/rka.json` (or `--project-id/--api-url`), calls RKA's
`claim_verification_pack`, and writes three files. None contains generated
prose; each is a projection of records:

| File | Content | Consumed by |
|---|---|---|
| `NARRATIVE_REPORT.md` | Main-line claims with their full scope contract (conditions with units, extension policy, allowed and prohibited extensions, falsifier), evidence values and caveats; held-back claims with the reason | ARIS `/paper-plan`, `/paper-writing` |
| `CLAIM_MAP.json` | Stable `C# → clm_…` labels (kept across renders, never reused), evidence status, scope revision | you, `paper-claim-audit` triage, write-back |
| `CLAIM_GAPS.md` | Why each claim is held back or qualified, plus a warning when the selection was incomplete | the PI |

A claim reaches the main line only when RKA says it may be written as a
finding: `supported` or `partially_supported`, current, not stale, **and** a
scope contract with readiness `ready`. If `CLAIM_GAPS.md` is
long, the fix is upstream (experiments, review, `set_claim_scope`), not in
the prose: do that work first, and write only what the record supports.

The narrative file is regenerated, never hand-edited. Write the story
(motivation, contribution framing) into `STORY.md` beside it; ARIS reads both.

## Which skill at which stage

Invoke each by name. Do not rely on auto-triggering: several of these share
trigger words ("rebuttal", "revise", "literature review").

| Stage | Skill | Notes |
|---|---|---|
| Literature | ARIS `/research-lit`; `citation-management` for BibTeX | the bridge syncs papers to RKA literature |
| Hypotheses, pre-analysis | `hypothesis-generation`, `statistical-power` | empirical track: lock the plan in RKA first |
| Estimation | `statsmodels`, `statistical-analysis` | rules in [empirical-integrity.md](references/empirical-integrity.md) |
| Data | — | [empirical-data-sources.md](references/empirical-data-sources.md) before WRDS / CRSP / EDGAR |
| Figures | `scientific-visualization` | |
| Plan, draft | ARIS `/paper-plan`, `/paper-write` | input is the rendered `NARRATIVE_REPORT.md` |
| Story selection | `anti-defensive-writing-en`, **explicit only** | limited by precedence rule 3 |
| Register | finance / econ: Edwin Hu's `writing-econ` on top of `writing-general`; ML: ARIS writing principles | the Edwin skills are extracted from his repo (writing skills only) |
| Audit | ARIS `/paper-claim-audit`, `/citation-audit`, `/kill-argument` (ML only); `peer-review` for a referee pass | claim auditor sees only the `.tex` and raw results, never RKA context |
| Surface polish | ML and proposals: `academic-humanizer`; finance / econ: Edwin Hu's `de-ai-revise` (with `ai-anti-patterns`) | wrap in `numbers_diff.py`, then rerun `/paper-claim-audit` |
| Reader review | `review-academic-writing`, manual | before submission |

## Every rewrite pass is wrapped

Copy the sources before any pass that edits wording (humanizer,
anti-defensive, ARIS's improvement loop, manual polish), then:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/numbers_diff.py" paper.before/ paper/
```

It fails on any number that changed, including rounding that ARIS's
claim audit would accept. A FAIL is reverted, or queued for the PI (below) when the change is intended.

## The lab's own checks (fu-research-suite)

The suite is installed at `/opt/fu-research-suite` (`G=/opt/fu-research-suite/skills/grounded-review-and-polish`). Use its deterministic scripts and its review format. Its Realize lane, Authoring IR and two-sample wait are not used here: the claim ledger above is the one authoring record, and forks go to the PI queue (next section), which is the explicit delegation the suite asks for.

| When | Run | It must |
|---|---|---|
| Around every rewrite pass, with `numbers_diff.py` | `python3 $G/scripts/verify_prose_fidelity.py diff --before OLD --after NEW --follow-inputs` | exit 0, or every finding is intended and listed in the report. It catches what `numbers_diff` does not: changed comparators and units, cite keys, `\ref`/`\label`, new TODO markers |
| Before each audit and at close-out | `python3 $G/scripts/verify_prose_fidelity.py scan main.tex --venue <venue> --paper-type <type>` (`jae` + `empirical` for an accounting journal paper) | have no MAJOR finding except `input-unresolved` on macro definitions; a missing required section is fixed or queued |
| After every build | `page_check.py render --pdf PDF --out-dir D`, `facts --pdf PDF --out F --latex-log LOG`, then `packets` and the `dispatch_reader.py visual` lines it prints, then `collect` | have every observation fixed or dispositioned. Read the rendered pages, not the source: clipped tables and overlapping floats only show there |
| On the abstract and introduction, once per round | `first_reading.py` per `$G/references/first-reading-check.md` | be triaged: it is noisy by design; act on what a first-time reader could not follow |

Reviewer output. Ask every Codex reviewer and auditor for findings in the suite's schema (`/opt/fu-research-suite/resources/finding_schema.json`): each finding quotes the span it is about. Check the file with `python3 $G/scripts/validate_findings.py FINDINGS.json --manuscript main.tex`; a finding whose quote is not in the manuscript is dropped, not argued with. Claim strength follows `/opt/fu-research-suite/resources/claim_ladder.yaml`. "Pass / No change" is a valid review result.

Receipts. A cross-model check counts as independent only with a receipt that the validator accepts (`python3 /opt/fu-research-suite/skills/research-orchestrator/scripts/validate_review_receipt.py R.json --require-independent --allow-unconfirmed-model --json`). Read `independence` in its output and report it as it is. `confirmed`: the runtime reported a reviewer model of another family. `unconfirmed`: a Codex reader, which runs with `--ephemeral` so that no copy of the manuscript stays on disk, and therefore reports no model; it counts as cross-family, and every mention of it says "requested model, not confirmed by the runtime". `none`: not independent, for example a Claude reader of Claude-written text, which is still useful. Never write the requested model into `actual_model`, and never drop `--ephemeral` to obtain a model name.

## Decisions that belong to the PI

These calls are the PI's, but they do not stop the work. Queue each one and
carry on with your recommendation:

```bash
rka-aris queue add --question "<the fork, in one sentence>" \
  --option "A::<what A is>::<what it gains and costs>" \
  --option "B::<what B is>::<what it gains and costs>" \
  --recommend A --why "<one or two sentences>" --claim clm_... --journal jrn_...
```

Show the alternative you did not take as honestly as the one you took: both
options use the same evidence. The command records your provisional decision;
say in the report that it is provisional. At the start of each phase run
`rka-aris queue review`: it reports what the PI ratified or overruled; redo
what an overruled choice touched before anything else. Never write anything
as the PI (`source`, `decided_by`, `actor` = pi): the workbench refuses it.
When you hand writing to a subagent or an ARIS loop, put this in its brief.

Queue, do not decide silently:

- the headline claim and the contest the paper picks;
- the acceptance contract (ARIS `PAPER_ACCEPTANCE_CONTRACT.md`);
- any narrowing, rewording or cut of a main-line claim (then `set_claim_scope`);
- any specification change after results were seen (empirical rule R4);
- venue, register, and rebuttal concessions or promises.

## Write back

- Run `python3 -m rka_aris_bridge sync` after each audit. With
  `"writing_mission": "mis_…"` in `.aris/rka.json`, a PASS / WARN / FAIL from
  `PAPER_CLAIM_AUDIT`, `CITATION_AUDIT` or `KILL_ARGUMENT` becomes an execution
  audit on that mission. Every audit, including BLOCKED / ERROR, becomes a log note.
- A claim the audit narrows: apply `set_claim_scope` or `review_claims` and
  queue the narrowing for the PI (`rka-aris queue add`).
- A missing-evidence slot: `record_note` tagged `data-needed`, linked to the
  claim. New experiments need a decision-backed mission.

## Done means

`paper-claim-audit` with no number mismatch and every wording finding
dispositioned, `numbers_diff.py` PASS and `rka-aris lit audit` clean, every main-line sentence that
states a result maps to a `C#` in `CLAIM_MAP.json`, `CLAIM_GAPS.md` linked from the PI digest
(`rka-aris digest`), and the audits are in RKA.
