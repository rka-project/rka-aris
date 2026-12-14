---
name: "design-review"
description: "Referee review of a pre-analysis plan before any data is touched: how a referee would reject the finished paper because of its design, while changing the design is still cheap. Findings get ids and written dispositions; a fatal finding is not rejected without a second opinion. Use when user says \"design review\", \"review the pre-analysis plan\", \"审查研究设计\", or before data are collected or coded under a plan."
argument-hint: "[plans-directory] [— venue: <venue>]"
---

# Design Review: a Referee Reads the Plan Before the Data

> **Codex assurance:** a fresh base Codex reviewer is same-family; record
> `review_independence: same-family` and `acceptance_status: provisional`.
>
> **Before the reviewer slot**, follow [Selectable Reviewers](../shared-references/reviewer-backends.md):
> resolve the route, use a fresh context, and save the trace
> ([`review-tracing.md`](../shared-references/review-tracing.md)).
> Reviewer model, effort and how the reviewer is started: [`reviewer-config.md`](../shared-references/reviewer-config.md). Model names in this skill are examples.

Review the pre-analysis plans in: **$ARGUMENTS**

A plan is written before any data are collected or coded under it. This skill
asks how a referee would reject the finished paper because of the design, while
changing the design is still cheap. It does not review prose.

## Constants

- **PLANS_DIR = `plans/`** — One `.md` file per analysis: the question, the comparison or identification, the sample rule, the coding manual if there is coding, the exact verdict rule, and what result would count against the paper. A calling step may name another directory.
- **VENUE** — The journal the reviewer referees for (`— venue:`, else the project's target venue).
- **OUTPUT_DIR = `design-review/`** — `findings.json` (the reviewer's answer) and `responses.json` (your dispositions). A calling step may name another directory.

## Workflow

### Step 1: Build the reviewer's prompt

Take the prompt below and fill it: the venue; the full text of
[`calibration.md`](../shared-references/calibration.md) where it says
CALIBRATION; and every plan file in full where it says PLANS, each between
`===== PLAN START: <file name> =====` and `===== PLAN END =====`. Change nothing
else. The reviewer gets the plans as text and sees nothing else: not your
notes, not earlier results, not the paper.

```
You are a referee for <VENUE> reading a pre-analysis plan. No data has been
collected or coded under it yet. Your job is to say how a referee would reject
the finished paper because of this design, while changing the design is still
cheap. You are not reviewing prose.

The plan files are given in full below, between PLAN markers, each with its file
name. You need no tools: do not run commands or open files.

For each analysis in the plan, work through these questions and report only
where the plan fails one:

1. The comparison. What exactly is set against what? List every way the two
   sides differ besides the one the paper wants to interpret (who wrote the
   document, the kind of document, the period, how each side's sample was
   built, who coded it). If more than one difference remains, the headline
   difference cannot be attributed; say which comparison would hold the others
   fixed.
2. The population and the sampling rule. Who or what is the rule meant to
   capture, and who does the rule as written actually capture? Name the kinds
   of unit it would miss and the kinds it would wrongly include. Say how the
   plan could measure its own miss rate.
3. The measures. For each coded or computed variable: what is the construct,
   and what does the rule as written record? Name cases where the two come
   apart (announced but not effective, signed but not in force, capped but not
   drawn, stated but not specific). A variable whose rule records something
   weaker than its name claims is a finding.
4. The verdict rule. What result would count for the claim, what against it,
   and is that written down before the data? A plan under which every outcome
   supports the paper is a finding. So is a threshold or definition left to be
   chosen later.
5. The coding. Is the manual specific enough that a second coder who has not
   seen the first coder's work would reach the same codes? Name the fields most
   likely to split two coders and the rule that would settle them.
6. Rival explanations. What else would produce the expected pattern, and does
   the plan include anything that separates them?
7. Dependence and counting. Are observations counted separately really
   separate (one contract in several documents, stages of one arrangement, one
   firm many times)? What is the effective sample?
8. What the design cannot show. State the strongest claim this design can
   support if everything goes as hoped. If the plan's stated aim is stronger,
   say so.

CALIBRATION

Output. Give your final answer as a JSON list and nothing else. Each finding:
  {"id": "D1", "plan": "<file name>", "question": <1-8>,
   "severity": "fatal | major | minor",
   "quote": "<verbatim passage from the plan>",
   "problem": "<what a referee would say>",
   "suggestion": "<the change to the plan that would answer it>"}
`fatal` means the main result could not be interpreted as the plan intends;
`major` means a referee would require the change; `minor` is the rest. Order by
severity. Do not pad: a question the plan passes gets no entry.

PLANS
```

### Step 2: Run the reviewer

One fresh thread, read-only, no file access needed: the plans are in the prompt.
On the native Codex route, start a fresh reviewer agent with the filled prompt
and no file access. Save the answer to `OUTPUT_DIR/findings.json` and check
that it parses as a JSON list before answering it. Save the trace.

### Step 3: Answer every finding

Write `OUTPUT_DIR/responses.json`: a JSON list of `{"id", "action", "reason"}`
with action `fixed` (say what changed in the plan), `rejected` (say why, with
evidence) or `queued` (a PI judgment; add `"checkpoint"` from the queue, see
[`pi-queue.md`](../shared-references/pi-queue.md)). Revise the plans
accordingly.

A `fatal` finding is not rejected without a second opinion. If you think it is
wrong, either ask a second fresh reviewer (the same prompt, plus the finding and
your reasons) and follow it, or queue it for the PI with both readings.

Where `rka-aris` is installed, `rka-aris check dispositions --findings
OUTPUT_DIR/findings.json --responses OUTPUT_DIR/responses.json` must pass.

### Step 4: Lock the plans

Once the findings are answered, the plans are locked: later steps follow them
as written. A change after any data are seen is a new plan version with its
reason, and a change to a definition after results is a judgment to queue.

## Key Rules

- **Before the data.** Run it before any data are collected or coded under the plan.
- **The plans only.** The reviewer sees the plans and the calibration text, nothing else.
- **Every finding answered.** No finding is dropped; a `fatal` one is not rejected on your own reading.
- **Not prose.** Wording of the plan is out of scope unless it changes what the plan would do.

## Review Tracing

Save the reviewer call per [`review-tracing.md`](../shared-references/review-tracing.md) (skill name `design-review`).
