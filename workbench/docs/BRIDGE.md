# RKA bridge, full-text rule and writing stage (reference)

Syncs an [ARIS](https://github.com/wanshuiyin/auto-claude-code-research-in-sleep) project into one RKA project over the RKA REST v1 contract. ARIS runs the research loop; RKA keeps the record. Standard library only. Not part of RKA Core.

### Full-text reading rule

A paper that a decision or an evidence judgment rests on must be read in full, not from its abstract. The RKA gate (`gate/`) enforces this on the writes that reach RKA and keeps the record of which file is a paper's full text in its own store, where agents cannot write. `rka-aris lit fetch` asks the gate to register the full text: the gate looks for an open copy itself (your Zotero library, arXiv, OpenAlex or CORE), or takes the bytes of a file the agent has (`--file`), hashes them and extracts the text itself. A supplied file counts only after you confirm in the web UI that it is the paper: it waits as `unconfirmed` behind a non-blocking `[FULLTEXT-CONFIRM]` checkpoint, answered "confirm" or "reject: <why>", and the agent carries on citing the paper for existence only. The same confirmation is asked when an agent changed the paper's title, DOI or URL, or when the entry's title is not in the text found. The agent then records verbatim body passages with `process_paper`; `rka-aris lit status` asks the gate, which recomputes whether every passage is in its copy of the text and at least two distinct ones lie outside the abstract. If no full text can be found, `rka-aris lit request` raises a checkpoint to you; only you answer it, with the PDF or `WAIVE: <reason>`. The gate refuses, with an HTTP 403 that names the paper and what to do, a decision, an evidence status, a cluster synthesis or an answered research question that rests on an unread paper, and refuses any agent's attempt to create or resolve a full-text request or confirmation. `scripts/e2e_litgate.py` (under `workbench/`) exercises each case through a gate. Limits: it proves the agent had the full text and quoted its body, not that it understood it; ARIS's own files (for example a novelty check) are outside RKA and not gated; your own decisions in the RKA web UI are not blocked, only listed by `rka-aris lit audit`.

## Use (without Docker)

Run these from the ARIS project root:

```bash
export PYTHONPATH=/path/to/rka-aris/workbench
python3 -m rka_aris_bridge init --project-id prj_... --api-url http://127.0.0.1:9712
python3 -m rka_aris_bridge install-shim   # ARIS wiki writes now also sync to RKA
python3 -m rka_aris_bridge sync           # wiki + audit JSONs, safe to rerun
python3 -m rka_aris_bridge status
```

`install-shim` puts `shim/research_wiki.py` at `.aris/tools/research_wiki.py`, the first place ARIS looks for its wiki helper, and keeps ARIS's helper beside it as `research_wiki.aris.py`. The shim runs ARIS's helper unchanged. After a successful write it runs `sync --wiki-only`. If that sync fails, the shim only prints a warning, and the wiki write stands.

## What goes where

| ARIS | RKA |
|---|---|
| `papers/*.md` | literature, with method, key results and limitations. On a DOI conflict the bridge adopts the existing entry (`existing_id`). An edited page updates only bibliographic fields; reading status, tags and notes stay RKA's. |
| `ideas/*.md` | journal note, including failure notes and lessons. A negative outcome stays current knowledge (`tested`, tag `aris-outcome:negative`). Each content change supersedes the previous note. |
| `claims/*.md` | journal note plus a **staged** interpretation candidate. It is never promoted automatically. `refuted` and `retracted` claims are not staged. |
| `experiments/*.md` | experiment, run, observation. A change in metrics, date, provenance, hardware or duration is a new execution: a new run pinned to the experiment's current plan version. A change in verdict or wording only is a new judgment: a new observation on the same run. Old runs and observations stay. |
| `supports` / `invalidates` edge from an experiment to a claim | candidate on the experiment's current observation, only when the edge agrees with the current verdict (`supports` with yes/partial, `invalidates` with no). A disagreeing edge is counted and not staged. |
| other edges | not mapped (counted as `edge_not_mapped`) |
| `EXPERIMENT_AUDIT.json` with PASS / WARN / FAIL | execution audit on the runs of the experiments named in `audit_targets` (or the only experiment, if there is one), bound once; plus a log note |
| `PAPER_CLAIM_AUDIT` / `CITATION_AUDIT` / `KILL_ARGUMENT` | one aggregate execution audit on `writing_mission`, worst verdict wins, each audit a check. NOT_APPLICABLE leaves the set; BLOCKED or ERROR holds the aggregate back. Each audit also gets a log note. |

No ARIS item becomes an RKA decision. Decisions stay with the Brain and the PI.

Optional keys in `.aris/rka.json`:

```json
{"writing_mission": "mis_...", "audit_targets": {"EXPERIMENT_AUDIT.json": ["exp:exp-001"]}}
```

## Idempotency and concurrency

The ledger is `.aris/rka-ledger.json`, one record per ARIS item. A record keeps its content hash, a generation number that grows on every content change, and the RKA id of every completed step. Before each create, the exact request (path and payload) is saved as `pending`. An interrupted create is settled from that frozen request: notes replay their `request_id` (one per item and generation, so A→B→A never reuses an old id), other records are found by the fields that identify them, with paginated lookups. Run transitions move a run forward from its current state, so repeating one is harmless. A sync holds an exclusive lock on the ledger for its whole run.

## Verify

Run this against a throwaway RKA, never your real one:

```bash
RKA_DATA_DIR=/tmp/rka-sandbox rka serve --port 9799 &
python3 scripts/e2e.py --api-url http://127.0.0.1:9799 --aris-repo /path/to/aris
```

Each block asserts one behavior: first sync and unchanged re-sync; paper update; re-judge on new data and on the same data; edge agreement; recovery of an interrupted create and of an interrupted run; A→B→A content; negative ideas; hand edits followed by a rebuild; two concurrent syncs; audit binding; and the writing stage (scope gate, units, stable labels, audit aggregate).

## Writing stage

`skills/research-writing/` is a Claude Code skill, installed by symlinking it into `~/.claude/skills/`. It renders RKA's adjudicated claims into `NARRATIVE_REPORT.md`, `CLAIM_MAP.json` and `CLAIM_GAPS.md` for ARIS's `/paper-plan` and `/paper-writing`, fixes the order of the writing skills and one precedence rule for their conflicts, and carries empirical-paper rules adapted from Edwin Hu's workflows (read from a pinned clone, never installed as a plugin). It lives here rather than in rka-writer because rka-writer's AGENTS.md forbids skills in its active root during W0.

## Known gaps

- The evidence operations it writes to (experiments, observations, candidates, execution audits) are RKA **preview** operations, so they may change.
- Runs record no executor, so RKA cannot compute audit independence (`independent` is null).
- No evidence locators yet. The ARIS `provenance` path is written into the protocol text only.
- Manuscript audits are not checked for freshness against the files they audited (ARIS's own `verify_paper_audits.sh` does that).
- Whether the prose respects each claim's scope contract is a review step; `numbers_diff.py` and ARIS's claim audit check numbers only.
- An edge's evidence text is ARIS's, written once per (from, to, type); after a re-judge it may describe an earlier result.
- ARIS's `smart_update.sh` may restore its own symlink over the shim. Rerun `install-shim` after an ARIS update.
