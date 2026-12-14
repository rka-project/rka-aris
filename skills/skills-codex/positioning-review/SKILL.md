---
name: "positioning-review"
description: "A discussant's reading of the finished results before the paper is outlined: the most important question these results can answer, the single exhibit that carries it, and what does not need to be in the body. Its answer is an input to the outline, not a decision. Use when user says \"positioning review\", \"what is this paper about\", \"discussant reading\", \"论文定位\", or after results are in and before /paper-plan or /paper-write."
argument-hint: "[results-or-claims-file] [— venue: <venue>]"
---

# Positioning Review: a Discussant Reads the Results Before the Writing

> **Codex assurance:** a fresh base Codex reviewer is same-family; record
> `review_independence: same-family` and `acceptance_status: provisional`.
>
> **Before the reviewer slot**, follow [Selectable Reviewers](../shared-references/reviewer-backends.md):
> resolve the route, use a fresh context, and save the trace
> ([`review-tracing.md`](../shared-references/review-tracing.md)).
> Reviewer model, effort and how the reviewer is started: [`reviewer-config.md`](../shared-references/reviewer-config.md). Model names in this skill are examples.

Position the results in: **$ARGUMENTS**

Run once the results are in and before the outline is written. A discussant at
a conference reads what the data show, not what the authors set out to show,
and asks what the paper should be about.

## Constants

- **INPUTS** — The claims with their evidence (a claim ledger, `CLAIMS_FROM_RESULTS.md`, or the result tables and figures), the research question as first posed, and the venue. Not a draft and not earlier reviews.
- **OUTPUT = `POSITIONING.md`** — The discussant's answer, verbatim, and your note on how the outline uses it.

## Workflow

### Step 1: Ask a fresh reader

One fresh reviewer thread, read-only. Give it the inputs as files or text and
this prompt:

```
You are the discussant for this paper at <VENUE>. You have the results, not a
draft. Answer three questions, each in a short paragraph, quoting the result
(file and table, or claim id) each answer rests on:

1. What is the most important question these results can answer? It need not
   be the question the authors started with. Say why it matters to readers of
   this venue.
2. Which single exhibit (one table or one figure) carries that answer? If none
   does yet, say what that exhibit would have to show, built only from these
   results.
3. What among these results is not needed in the body to make that case? Name
   each item and say whether it belongs in an appendix or nowhere.

Do not propose new analyses unless the answer to 1 cannot be shown without
one; then name exactly one.
```

### Step 2: Record and use it

Write the answer verbatim to `POSITIONING.md`, then a short note: which of the
three answers the outline follows and where it departs. The answer is an input
to `/paper-plan` and `/paper-write`, not a decision. If the outline's headline
question differs from the discussant's, that choice is a judgment: queue it
with both options per [`pi-queue.md`](../shared-references/pi-queue.md) and
take your recommendation provisionally.

## Key Rules

- **Results, not a draft.** The reader sees what the evidence shows, before any framing exists.
- **One exhibit.** The answer names one table or figure, not a list.
- **Input, not verdict.** No claim changes because of this reading; claims change only with their evidence.

## Review Tracing

Save the reviewer call per [`review-tracing.md`](../shared-references/review-tracing.md) (skill name `positioning-review`).
