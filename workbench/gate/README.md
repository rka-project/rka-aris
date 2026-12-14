# RKA gate

The gate is a small proxy between the workbench container and RKA Core. RKA has no authentication, and agents in the workbench run with an unrestricted shell, so a rule that inspects what an agent *intends* to run can be talked around. The gate enforces its rules on the HTTP requests that actually reach RKA. `DESIGN.md` explains why and what it does not protect. The files:

| File | What it is |
|---|---|
| `gate.py` | the two listeners, the route table, the identity rule, forwarding and the audit log |
| `rules.py` | the rules attached to routes (literature, queue, full-text bindings, `hooks/fire`) and the gate's own endpoints |
| `store.py` | the gate's state (SQLite): which file is a paper's full text, the PI's confirmations and waivers, the queue |
| `fulltext.py` | finding a paper's full text and extracting its text (pdftotext, then pypdf) |
| `routes.json`, `ROUTES.md` | the route table and the inventory behind it |

The gate imports the reading rule and the queue verdict from `../rka_aris_bridge/literature.py` and `queue.py`, so there is one implementation of each. Python standard library only, apart from the two text extractors the bridge already used.

## Topology

RKA and its worker are on the `core` network only and publish no host port. The workbench container is on the `agent` network only. Two containers run the gate image:

- `gate`: the agent listener (`gate:9712`), on `core` and `agent`. It holds no PI password.
- `gate-pi`: the PI listener, on `core` only, published on the host's `127.0.0.1:9741` (`WORKBENCH_GATE_PORT`). From the workbench `gate-pi` does not resolve and `gate:9741` does not listen.

Both mount the volumes `gate-state` (the store) and `gate-audit` (the audit log); no other service does.

## Agent listener

`RKA_API_URL=http://gate:9712` in the workbench; the rka MCP server and `rka-aris` use it unchanged.

- `GET`, `HEAD` and `OPTIONS` pass through with `X-RKA-Actor: executor`, whatever the agent sent.
- A write (`POST`, `PUT`, `PATCH`, `DELETE`) is checked in this order:
  1. **default-deny**: the route (method and path template) must be in `routes.json`.
  2. **forbidden**: routes agents never call (configuration, hooks, project import and delete, administration, and anything that records a PI act). Each has its reason.
  3. **identity**: nothing anywhere in the body, the query or JSON carried in a string may write in the PI's name: an actor field (`source`, `actor`, `*_by`, `*_actor`) of `pi` or `web_ui`, an `origin` of `human`, a `type` of `directive` or `pi_instruction`. Where RKA records the PI when a field is omitted, the field is required (`require`).
  4. **the route's rule** (`rule` in `routes.json`; `allow` means nothing more is needed, with the reason):
     - *literature*: a decision (created, superseded, updated in its choice, rationale or links, made active, or presented), a claim's evidence status of supported, partially supported or contradicted, a cluster confidence of strong, moderate, refuted or contested (also by a claim joining such a cluster), and a research question marked answered or partially answered (by `advance` or by its `rq:` tag) pass only if every paper they rest on is read. Every reference must be a list of ids; anything else is refused as `unclear`.
     - *queue*: no agent creates or resolves a `[PIQ]`, `[FULLTEXT` or `[FULLTEXT-CONFIRM` checkpoint or sets a `piq` tag. A decision queued for the PI cannot be superseded, relinked, flagged stale, resolved stale, given an outcome, or have any field but its non-`piq` tags changed, before the PI answers; after the answer it changes only by supersede (also through `supersedes_decision_id` on a create, should RKA accept it). These rules look the decision up in RKA, in the project the write names, before they ask the store; every gated write must name its project, and the header and `?project_id=` must agree.
     - *bindings*: an agent may edit a paper's title, DOI, URL and tags. A changed title, DOI or URL makes the registered full text `unconfirmed` until the PI confirms the file again, and any file registered for that paper later needs the PI's confirmation too.
     - *hooks/fire*: only the `session_start` call the rka MCP server makes itself.
- A refusal is HTTP 403 (or another 4xx/5xx) with `{"error": "refused_by_gate", "rule": ..., "message": ..., "instead": ...}`. Nothing is forwarded.
- It fails closed: a body that is not JSON, a chunked or doubly-sized body, a percent-encoded or dot path, two project names, an unreachable RKA (502), a lookup that fails, a route table that did not load (503) or an error in the gate itself (500) is refused, never forwarded.

### The gate's endpoints

All take the `X-RKA-Project` header. `rka-aris lit ...`, `rka-aris queue ...` and `rka-aris digest` call them.

| Endpoint | What it does |
|---|---|
| `POST /gate/lit/register` | `{"lit_id", "mission_id"?, "file_base64"?, "filename"?}`. With a file, the gate hashes the bytes and extracts the text itself; the file is `unconfirmed` until the PI confirms it (a `mission_id` is required, for the checkpoint). Without one, the gate looks for an open copy itself (the PI's Zotero library, arXiv, OpenAlex, CORE); that copy counts without confirmation unless the entry's identifiers were changed by an agent or its title is not in the text. A text shorter than 4000 characters (or three abstracts) is refused as not a full paper. The file is also registered as an RKA source, for the PI to open. |
| `GET /gate/lit/status/<lit_id>` | the paper's standing: `read`, `waived`, `unconfirmed`, `not_read`, `quote_not_found`, `requested`, `no_fulltext`, `text_missing` |
| `GET /gate/lit/text/<lit_id>` | the text the gate extracted, for the agent to read |
| `POST /gate/lit/request` | `{"lit_id", "mission_id", "why"}`: a `[FULLTEXT lit_...]` checkpoint asking the PI for the full text (once) |
| `GET /gate/audit/lit` | every active decision and assessed claim resting on a paper that is not read |
| `POST /gate/queue/add` | `{"mission_id", "question", "options", "recommended", "why", ...}`: the provisional decision and its `[PIQ]` checkpoint |
| `GET /gate/queue/status` | every queue entry with its verdict, and the overruled decisions not yet superseded |
| `POST /gate/queue/review` | the answers the agent has not seen yet (each once), and the open rework |

## PI listener

`127.0.0.1:9741` on the host, HTTP Basic auth with two users; passwords in the file `bin/workbench gate-secrets` creates (`$HOME/.config/rka-aris/gate.env`, mode 600, outside every mounted folder; handed to `gate-pi` only, as a compose secret).

- `pi` passes through and may write as the PI. This is how the PI opens the RKA web UI. When the PI resolves a checkpoint the gate keeps (`resolved_by: pi`), the gate records the answer once RKA has accepted it: a `[PIQ]` answer is the verdict (the bare recommended label or an approval word ratifies, anything else overrules; the decision gets `piq-ratified`, or `piq-overruled` and status `revisit`); a `[FULLTEXT-CONFIRM` resolution starting `confirm` or `reject` confirms or rejects that file; a `[FULLTEXT` resolution starting `WAIVE` waives the paper.
- `lead` (the supervising session on the host) passes through, including routes agents do not use, except that the identity rule, the forbidden zone and the route rules apply to it too, and its requests carry `X-RKA-Actor: executor`. It cannot answer a `[PIQ]` or `[FULLTEXT-CONFIRM` checkpoint, or waive a full text; it may close a full-text request. It may record the PI's words with `POST /gate/pi/transcribe` (`{"content": "<the PI's words>"}`, optionally `"type": "directive"`, and the `X-RKA-Project` header): a note with `source: pi`, `capture_mode: raw_capture`, `verbatim_input` equal to the content and the tag `transcribed-by:lead`.
- Both users may call the `/gate/lit`, `/gate/queue` and `/gate/audit` endpoints on this listener; the same rules apply as for agents.
- `POST /gate/pi/import` (user `pi`; `bin/workbench gate-import prj_...`): once per project, brings what an earlier version kept in RKA (the `fulltext-*` tags, `[FULLTEXT-CONFIRM`, `[FULLTEXT` and `[PIQ]` checkpoints) into the store. It is idempotent. It runs on request, not at start, because RKA may not be up when the gate starts and because it trusts records that were protected only by an agent-side hook, which the PI should decide to do. Texts are not imported (RKA does not serve a source's bytes back): an imported paper is `text_missing` until `rka-aris lit fetch` registers its file again, and the same file keeps the PI's confirmation.

`GATE_MODE=observe` (`WORKBENCH_GATE_MODE=observe bin/workbench up`) forwards every agent write and records what enforce mode would have done; it was used once to build the route table.

## Adding a route

1. Find the route in RKA's OpenAPI document (`/openapi.json` through the PI listener) and the agent path that needs it.
2. Add one line to `routes.json`: `{"method": "POST", "path": "/api/...", "rule": "allow", "reason": "..."}`, the path exactly as RKA declares it, placeholders included, or a named rule from `rules.py`. If RKA records the PI when an identity field is omitted, add `"require": ["<field>"]`.
3. Add the route to `ROUTES.md` with who uses it.
4. Run `python3 scripts/test_gate.py`, then `bin/workbench build` and `bin/workbench up`. The table is read when the gate starts and is baked into its image.

## Reading the audit log

One JSON line per write on either listener (including the gate's own endpoints), on the `gate-audit` volume:

```bash
docker exec rka-aris-gate-1 tail -n 20 /var/log/gate/audit.jsonl
docker exec rka-aris-gate-1 cat /var/log/gate/audit.jsonl | jq -c 'select(.decision == "deny")'
```

Fields: `time` (UTC), `listener` (`agent` or `pi`), `method`, `path` (the route template when one matched), `decision` (`allow`, `deny`, or `observe` with `would`), `rule`, `status` (RKA's answer, or the gate's refusal), `body_sha256`, and on the PI listener `identity` (`pi`, `lead`, or null when the password was wrong) and `transcribed_by`. Bodies, headers and passwords are never logged.

## Tests

`python3 scripts/test_gate.py` (no Docker): every rule, by raw HTTP to a gate in front of an in-memory RKA. `scripts/e2e_litgate.py` and `scripts/e2e_queue.py` start a gate in front of a throwaway RKA. `scripts/gate_integration.py` runs the stack and checks from inside a workbench container.
