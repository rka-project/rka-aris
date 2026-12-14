# PI Queue: What Waits for a Person, and What Does Not

The one rule for pauses when ARIS runs on delegated authority: the principal
investigator (PI) has handed the work over and nobody is at the keyboard. A
question that waits for an answer ends the run. Skills that would otherwise
stop and ask point here.

## Four things wait for the PI in person

1. Deciding that a paper is ready to submit.
2. Publishing or sending anything outside the project (a submission, a public
   repository, a message).
3. Signing in to a data provider.
4. Confirming that controlled material (CUI, export-controlled, under NDA) may
   be read.

Park only the task that needs one of these, say so in the report, and carry on
with everything else. A reviewer verdict of "ready" or "almost" is a review
result, not item 1: it is recorded, and the submission decision stays with the
PI.

## Every other judgment is queued, not asked

A headline number, narrowing or rewording a claim, a specification choice after
results, a coding rule two readings dispute, an outline fork, a citation to
replace or remove: write it to the queue, take your recommendation
provisionally, and continue.

```bash
rka-aris queue add --question "<the fork, in one sentence>" \
  --option 'A::<what it is>::<what it gains and costs>' \
  --option 'B::<what it is>::<what it gains and costs>' \
  --recommend A --why "<why A, in one or two sentences>"
```

- Give at least two options, and describe the one you do not take fairly.
- Mark what rests on the provisional choice as provisional in the report.
  Silence is not approval: it stays provisional until the PI answers.
- At the start of each phase run `rka-aris queue review`. If the PI overruled a
  choice, redo what rested on it first.
- Routine work (a wording fix an audit flagged, a re-run, a rebuild) is not
  queued: do it.
- Only the PI answers a queued decision. Behind the RKA gate an agent's attempt
  to resolve its checkpoint, change the provisional decision's status or `piq`
  tags, or supersede it before the PI answers is refused with HTTP 403 (rule
  `queue`): carry on with the provisional choice. After an overruling, supersede
  the decision with one that follows the PI's words.
- Where `rka-aris` is not installed, write the same entry (question, options,
  recommendation, why) under `Queued for the PI` in the skill's report and
  continue.

A disposition file that answers findings one by one (`{"id", "action",
"reason"}` with action `fixed`, `rejected` or `queued`) names the queue entry of
a `queued` item as `"checkpoint": "chk_..."`.
