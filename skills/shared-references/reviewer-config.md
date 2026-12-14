# Reviewer Configuration and How a Reviewer Is Started

## Which reviewer, model and effort

`tools/reviewer_route.py` resolves every reviewer slot
(`python3 "$ARIS_REPO/tools/reviewer_route.py" --project <root> --host claude-code|codex|copilot [--tier deep|regular] [--reviewer B] [--model M] [--effort E]`):

- **Precedence:** a selection on the invocation (`— reviewer:`, model, effort)
  wins over the project file `<project>/.aris/reviewer.json`, which wins over
  the host default (Codex).
- **The project file** is a JSON object with at most three keys, `backend`,
  `model` and `effort`, each a nonempty string or `null`; any other key is an
  error. Its `model` and `effort` apply only when the selected backend is the
  file's `backend`.
- **Codex defaults** when neither the invocation nor the file sets them: model
  `gpt-6-astra`; effort `ultra` for a deep-tier slot, `xhigh` for a regular
  one. A Codex effort must be `xhigh`, `max` or `ultra`.

Model names written in skill examples (`model: ...`, `REVIEWER_MODEL = ...`,
`codex exec -m ...`) are examples of the Codex route. The resolved route wins.

`.aris/reviewer.json` belongs to the person who runs the project. An agent does
not create, edit or delete it; if it looks wrong, say so in the report or queue
it ([`pi-queue.md`](pi-queue.md)).

**Per-item fan-out audits** (one reviewer call per citation, claim or paper)
use an effort that does not hand work to sub-agents: `xhigh` or `max`, not
`ultra`. Pass it explicitly, because the deep-tier default is `ultra`.

## Recording who reviewed

The model that ran is the requested route or what the backend reports
(`reviewer_model_source` `requested` or `backend-reported`, see
[`review-tracing.md`](review-tracing.md)). A model name the reviewer states
about itself in its answer is recorded only as self-reported (for example
`"reviewer_self_reported_model": "...", "source": "self-reported"` in the
skill's report); it never sets `reviewer_model`, the family, or the
independence grade.

## Starting a reviewer in the research workbench

Where the workbench's `rka-aris` is installed, a reviewer is not called through
a bare `codex exec` (the workbench blocks it):

- **As a registered job.** Start it in the background with
  `rka-aris job run --id NAME --expect-no-changes --timeout SECONDS -- codex exec -m MODEL -c model_reasoning_effort=EFFORT ...`
  and wait with `rka-aris job wait NAME`. The job has a deadline and leaves a
  receipt (exit code, whether it timed out, `tree_check`). Never wait in a loop
  on a process name. A job that timed out is read, then run again under a new
  id with a longer deadline if needed.
- **Sandbox.** Inside the workbench container Codex's own sandbox cannot start,
  so a reviewer that reads project files runs with `-s danger-full-access`; the
  container is the isolation. It is told in writing not to modify any file and
  writes its answer with `-o` under `.aris/traces/`. While it runs, write
  nothing in the project outside `.aris/traces/`: the wrapper compares the
  project files before and after, and a receipt whose `tree_check` is `changed`
  means the review is discarded, the listed paths are restored, and the review
  is run again.
- **A reviewer that needs only a text** gets the text in its prompt and keeps
  `-s read-only`.

Outside the workbench the skills' own reviewer calls apply unchanged.
