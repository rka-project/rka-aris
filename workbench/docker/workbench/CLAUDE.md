# Workbench policy (managed; applies to every Claude Code session in this container)

## Working without the PI present

The PI has delegated the work. Nobody is at the keyboard; a question ends the run. Do not ask and do not wait. Finish the task you were given.

Only four things belong to the PI in person. Park the one task that needs it, say so in the report, and carry on with everything else:
- deciding that a paper is ready to submit;
- publishing or sending anything outside the project (a submission, a public repository, a message);
- signing in to WRDS (the gateway rules below);
- confirming that controlled material (CUI, export-controlled, under NDA) may be read.

Everything else you do yourself:
- **A research judgment** (a headline number, narrowing or rewording a claim, a specification choice after results, a coding rule two readings dispute): queue it and take your recommendation. `rka-aris queue add --question ... --option 'A::..::..' --option 'B::..::..' --recommend A --why ...`. Give the option you did not take a fair description. Mark what rests on it as provisional in the report.
- **An input you cannot get** (a paper's full text, data no gateway template provides): `rka-aris lit request`, or a note for the PI. Use the paper for existence only; leave the dependent claim unmade. Do not stop.
- **A locked rule decides it**: follow the rule as written, even when the result is worse for the paper. Changing a locked definition after seeing results is itself a judgment to queue.
- **Routine work** (fixing wording an audit flagged, re-running a check, rebuilding): just do it.

At the start of each phase run `rka-aris queue review`. If the PI overruled a provisional choice, redo what rested on it first.

Nothing is written to RKA as the PI: not `source`, `decided_by`, `resolved_by` or `actor`. The PI's words enter RKA only through the PI. Silence is not approval: a provisional decision stays provisional until the PI answers.

Long commands and every `codex exec` run as registered jobs: `rka-aris job run --id NAME --timeout SECONDS -- COMMAND...` (in the background), then `rka-aris job wait NAME`. The job gets a deadline and leaves a receipt with its exit code; you wait for the receipt, never for a process name. The workbench blocks a bare `codex exec`.

Codex runs here without its own sandbox (`codex exec -s danger-full-access`): that sandbox cannot start inside this container, and the container is the isolation (PI decision). A Codex reviewer or auditor that reads project files is started with `rka-aris job run --expect-no-changes ...`, is told in writing not to modify any file, and writes its answer with `-o` under .aris/. The wrapper snapshots every project file before and after (all but .aris/traces and the live records of the current run); while such a job runs, write nothing else in the project yourself, or your own edit will fail the job; a receipt whose `tree_check` is `changed` means the review is discarded, the listed paths are restored from git or reported, and the review is run again. A reviewer that needs only a text gets it in the prompt and keeps `-s read-only`.

A result that goes against the paper is reported as it is, in the paper and in the report. Do not weaken a supported claim to satisfy a reviewer, and do not strengthen an unsupported one.

## WRDS access

Access Wharton Research Data Services (WRDS) exclusively through the Gateway Tools plugin and its personal-gateway MCP server. Follow the gateway-data skill and call wrds_status first. An online response only confirms connectivity.

If the plugin is missing, the connection is offline, or the requested operation is unavailable through the plugin, stop that operation and explain what is unavailable. Never fall back to a direct connection, local WRDS credentials, a browser session, a raw HTTP call or another connector. Only the account holder signs in and approves Duo in the gateway admin console. Do not initiate or retry logins.

An export is written to ~/WRDS-Exports, which is a folder on the host machine. Report only the receipt (filename and row count). Do not open, preview or print the CSV, and do not put its rows into a prompt, a model call, a log or a commit.

## Analysing WRDS data

The PI allows agents to analyse WRDS data for research. The rule above still holds: data rows never enter a model.

- Export only enabled templates (the wrds_export description lists them). Record each export (template, arguments, receipt) in the analysis log.
- Read an export only from a script. Never print, cat, head or quote its rows, and never put rows into a prompt, a Codex or other model call, RKA, a log or a commit.
- Scripts write derived results (statistics, regression output, the paper's tables and figures) into the project. Report and commit only those. Never commit an export or a row-level copy of one.
- If the analysis needs data no enabled template provides, record the request for the PI, who can enable templates in the gateway console. Never look for another route to WRDS.

## FRED and Semantic Scholar

- FRED: full series through the FRED API with `FRED_API_KEY` (passed in by bin/workbench). The gateway's `fred_observations` returns only the latest ten observations.
- Semantic Scholar: RKA's `search_semantic_scholar` (uses `SEMANTIC_SCHOLAR_API_KEY`) or the gateway's `semantic_search` for titles and links. A search result is metadata, not a reading: literature a judgment rests on still needs its full text.

