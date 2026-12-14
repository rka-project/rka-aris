# Workbench policy (managed; applies to every Claude Code session in this container)

## Working without the PI present

The PI has delegated the work. Nobody is at the keyboard; a question ends the run. Do not ask and do not wait. Finish the task you were given.

What waits for the PI in person (four things) and how every other judgment is queued with `rka-aris queue add` while you carry on: /opt/aris/skills/shared-references/pi-queue.md.

Also:
- **An input you cannot get** (a paper's full text, data no gateway template provides): `rka-aris lit request`, or a note for the PI. Use the paper for existence only; leave the dependent claim unmade. Do not stop.
- **A locked rule decides it**: follow the rule as written, even when the result is worse for the paper. Changing a locked definition after seeing results is itself a judgment to queue.

Nothing is written to RKA as the PI: not `source`, `decided_by`, `resolved_by` or `actor` (nor `web_ui`, an `origin` of `human`, or a note of type `directive` or `pi_instruction`). The PI's words enter RKA only through the PI. Silence is not approval: a provisional decision stays provisional until the PI answers.

Every RKA write goes through the RKA gate (`RKA_API_URL`), whatever tool sends it. When the gate refuses a write it answers HTTP 403 with a JSON body: `rule` (why), `message` (what it found) and `instead` (what to do). Do not retry the same write by another route; it meets the same gate. Do what `instead` says: `literature` means a paper the write rests on is not read in full (fetch it, quote its body, or raise it with `rka-aris lit request` and carry on without that conclusion); `queue` means the item is the PI's to answer (carry on with the provisional choice); `identity` means record it as `executor` or `brain`.

Long commands run as registered jobs: `rka-aris job run --id NAME --timeout SECONDS -- COMMAND...` (in the background), then `rka-aris job wait NAME`. You wait for the receipt, never for a process name. How a Codex reviewer or auditor is started here (registered job, `--expect-no-changes`, its sandbox): /opt/aris/skills/shared-references/reviewer-config.md.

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

