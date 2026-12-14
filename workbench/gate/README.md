# RKA gate

The gate is a small proxy between the workbench container and RKA Core. RKA has no authentication, and agents in the workbench run with an unrestricted shell, so a rule that inspects what an agent *intends* to run can be talked around. The gate enforces its rules on the HTTP requests that actually reach RKA. It is `gate.py` (Python standard library only), the route table `routes.json`, and the inventory behind that table, `ROUTES.md`.

The workbench container is on the `agent` network only; RKA and its worker are on the `core` network only; the gate is on both. From the workbench, `rka` does not resolve and RKA has no host port, so the gate is the only way in.

## What it enforces

**Agent listener** (`gate:9712`, the workbench's `RKA_API_URL`; the rka MCP server and `rka-aris` use it unchanged):

- `GET`, `HEAD` and `OPTIONS` pass through. Every request carries `X-RKA-Actor: executor`, whatever the agent sent, so no request looks like RKA's web UI.
- A write (`POST`, `PUT`, `PATCH`, `DELETE`) is checked in this order, and a refusal is a 403 (or 4xx/5xx) JSON body naming the `rule` and saying what to do `instead`:
  1. **default-deny**: the route (method and path template) must be in `routes.json`.
  2. **forbidden**: routes agents never call (configuration, LLM settings, hooks, project import and delete, eviction and other administration, PI selection, attribution correction, `confirmed_by: pi` confirmations, applying reviewed proposals). Each has its own reason.
  3. **identity**: no field named `source` or `actor`, or ending in `_by` or `_actor`, anywhere in the JSON body or in the query string, may be `pi` (case and surrounding spaces ignored; duplicate JSON keys are all checked). On routes where RKA records the PI when a field is omitted, the field must be present (`require`).
  4. **pending-gate**: everything else on the list passes for now. `later` in `routes.json` names the rule a later change attaches (the literature gate, the queue and full-text bindings).
- It fails closed: a write body that is not JSON, a chunked or doubly-sized body, a percent-encoded or dot path, an unreachable RKA (502), a route table that did not load (503) or an error in the gate itself (500) are refused, never forwarded.

**PI listener** (`127.0.0.1:9741` on the host, `WORKBENCH_GATE_PORT`): HTTP Basic auth with two users, passwords in the file `bin/workbench gate-secrets` creates (`$HOME/.config/rka-aris/gate.env`, mode 600, outside every mounted folder; handed to the gate only, as a compose secret).

- `pi` passes through and may write as the PI. This is how the PI opens the RKA web UI.
- `lead` (the supervising session on the host) passes through, including routes agents do not use, except that the identity rule (with `require`) and the forbidden zone apply to it too, and its requests carry `X-RKA-Actor: executor`. The forbidden zone applies because several of its routes act as the PI without naming anyone: a PI selection has no actor field, and an RKA hook can write any row. It has one extra endpoint: `POST /gate/pi/transcribe` with `{"content": "<the PI's words>"}` (optionally `"type": "directive"`) and the `X-RKA-Project` header records a note with `source: pi`, `capture_mode: raw_capture`, `verbatim_input` equal to the content and the tag `transcribed-by:lead`, and the audit line says who transcribed it.

`GATE_MODE=observe` (`WORKBENCH_GATE_MODE=observe bin/workbench up`) forwards every agent write and records what enforce mode would have done; it was used once to build the route table.

## Adding a route

1. Find the route in RKA's OpenAPI document (`/openapi.json` through the PI listener) and the agent path that needs it.
2. Add one line to `routes.json`: `{"method": "POST", "path": "/api/...", "rule": "pending-gate"}`, the path exactly as RKA declares it, placeholders included. If RKA defaults an identity field to `pi` when it is omitted, add `"require": ["<field>"]`.
3. Add the route to `ROUTES.md` with who uses it.
4. Run `python3 scripts/test_gate.py`, then `bin/workbench build` and `bin/workbench up`. The table is read when the gate starts and is baked into its image.

## Reading the audit log

One JSON line per write on either listener, on the `gate-audit` volume that only the gate mounts:

```bash
docker exec rka-aris-gate-1 tail -n 20 /var/log/gate/audit.jsonl
docker exec rka-aris-gate-1 cat /var/log/gate/audit.jsonl | jq -c 'select(.decision == "deny")'
```

Fields: `time` (UTC), `listener` (`agent` or `pi`), `method`, `path` (the route template when one matched), `decision` (`allow`, `deny`, or `observe` with `would`), `rule`, `status` (RKA's answer, or the gate's refusal), `body_sha256`, and on the PI listener `identity` (`pi`, `lead`, or null when the password was wrong) and `transcribed_by`. Bodies, headers and passwords are never logged.

## What it does not protect

- **Project files.** Agents can still change anything in the folders mounted into the workbench. The gate only governs RKA.
- **Reviewer isolation.** Codex reviews run in the same container as the work they review.
- **Research judgment.** A write the gate allows can still be wrong. The gate makes rules hold; it does not make results right.
- **Other services on the host.** On Docker Desktop, `host.docker.internal` reaches every port published on the host's 127.0.0.1, including any other RKA instance running there. Only this workbench's RKA is behind the gate.
- **Rules not yet moved.** The literature gate and the PI-queue and full-text bindings still live in the agent-side hook (`rka_aris_bridge/hook.py`) until a later change moves them here; routes marked `pending-gate` pass the gate on the identity rule alone.
- **RKA's own reads.** Reads pass unchecked, on the assumption (checked for RKA Core `d095205`) that no `GET` route writes.
