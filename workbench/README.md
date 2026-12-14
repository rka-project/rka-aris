# Research workbench

A Docker stack that runs this repository's ARIS skills together with RKA Core, Claude Code and Codex. It lives in `workbench/`. The rules it needs from ARIS itself (when to wait for the PI, graded audits, reviewer defaults and launch) are written into ARIS's own skills and `skills/shared-references/` on this branch, each stated once; the `design-review` and `positioning-review` skills live in `workbench/skills/` beside `research-writing`; the managed policy in `docker/workbench/CLAUDE.md` points to them.

## What the image contains

| Part | Source |
|---|---|
| ARIS | this repository, copied to `/opt/aris` (not cloned from upstream) |
| RKA Core | built from `https://github.com/rka-project/rka-core.git` at commit `d095205`, tagged `rka-core:3.1.0-d095205` |
| Claude Code, Codex | npm packages at pinned versions |
| `fu-research-suite` | `rka-project/fu-research-suite` at a pinned commit, linked at `/opt/fu-research-suite` |
| Other skills | eight K-Dense skills and the writing skills of Edwin Hu's workflows, both at pinned commits |
| This directory | the RKA bridge (`rka_aris_bridge/`, `/opt/rka-aris-bridge`), the `research-writing` skill, round templates, the managed Claude Code policy in `docker/workbench/`, and the RKA gate (`gate/`, its own small image), which enforces the full-text reading rule and the PI queue |
| Research tools | a Python environment (pandas, statsmodels, linearmodels and more), LaTeX unless `WITH_LATEX=0` |
| Gateway Tools (optional) | installed at container start only when `GATEWAY_MARKETPLACE_URL` is set; without it the entrypoint prints one line and skips the install |

Compose project `rka-aris`, images `rka-aris-workbench:latest` and `rka-aris-gate:latest`, volumes `rka-aris_rka-data`, `rka-aris_home`, `rka-aris_gate-audit` and `rka-aris_gate-state`, RKA web UI at `http://127.0.0.1:9741` through the gate (`WORKBENCH_GATE_PORT`).

## Architecture

Two networks keep the agents away from RKA. On `core` are RKA, its worker and both gate containers; on `agent` are the agent-facing gate and the workbench container. The workbench is not on `core`: from inside it, `rka` and `gate-pi` do not resolve, RKA publishes no port on the host, and the only address that leads to RKA is `RKA_API_URL=http://gate:9712`. The gate (`gate/README.md`, `gate/DESIGN.md`) passes reads, refuses every write that is not on its list of routes agents use, refuses any write in the PI's name, applies the full-text reading rule and the PI-queue rules to the writes that carry a judgment, keeps which file is a paper's full text and the queue in its own store, and logs every write to a volume only the gate mounts. Unattended rounds start the same workbench service, so they are on the same network.

**The PI** opens the RKA web UI at `http://127.0.0.1:9741`, user `pi`. The password is in `$HOME/.config/rka-aris/gate.env` (`WORKBENCH_GATE_SECRETS`), which `bin/workbench gate-secrets` creates once (mode 600) and every compose command checks; it lies outside every mounted folder and is handed to the `gate-pi` container alone. The PI answers queued decisions and full-text confirmations by resolving their checkpoints in the web UI; the gate records each answer as it passes. The same file holds a second password, user `lead`, for a supervising session on the host: it can write through any route except as the PI, except the gate's forbidden routes and without answering for the PI, and it can record the PI's verbatim words with `POST /gate/pi/transcribe`. A deployment that registered full texts before the gate kept them runs `bin/workbench gate-import prj_...` once per project.

**Agents** (Claude Code, Codex, the rka MCP server, `rka-aris`) read everything in RKA and write through the routes in `gate/routes.json`: notes, literature, experiments, missions, checkpoints, decisions as `brain` or `executor`, and the rest listed in `gate/ROUTES.md`. They cannot write as the PI, record a PI selection, correct attribution, change RKA's configuration, hooks or LLM settings, import or delete projects, or apply proposals meant for a reviewer. A decision, an evidence status, a cluster confidence or an answered research question that rests on a paper not read in full is refused, and so is any attempt to answer, forge or bury a question queued for the PI. A refusal is an HTTP 403 whose JSON body names the rule and says what to do instead.

## Prerequisites

Docker with Compose v2 and BuildKit, Python 3 on the host (for `bin/workbench`), network access to GitHub, npm and Debian mirrors. The first build takes 10 to 20 minutes.

## Commands

Run from the repository root or from `workbench/`:

```bash
workbench/bin/workbench build     # builds the RKA image, the gate image, then the workbench image
workbench/bin/workbench up        # starts RKA, its worker and the gate; prints the web UI address
workbench/bin/workbench shell     # a shell in /work with your folders mounted
workbench/bin/workbench claude    # Claude Code in the container (also: codex, run <cmd>)
workbench/bin/workbench down      # stops RKA and the gate; data, logins and the audit log stay in their volumes
```

Log in once inside the container (`claude`, `codex login --device-auth`), or pass `ANTHROPIC_API_KEY` in your host environment. Logins are kept in the `home` volume.

Unattended rounds, one detached container per project:

```bash
workbench/bin/workbench round start /work/my-paper <round>
workbench/bin/workbench round status /work/my-paper
workbench/bin/workbench round stop /work/my-paper
```

`round logs <project> [lines]` prints the container log. Round templates are in `templates/rounds/`.

`RKA_IMAGE` overrides the RKA image tag for both the RKA services and the workbench build.

## Folder map

Copy `folders.map.example` to `folders.map` and list one host folder per line: `<host path> <container path> [rw|ro]`. `bin/workbench folders` shows the result. Changes need a new shell, not a rebuild. `folders.map` and the generated `.compose.folders.yaml` are git-ignored. A folder mounted at `/opt/local-skills/<name>` that contains a `SKILL.md` becomes a Claude Code skill and takes precedence over a baked-in skill of the same name.

## Credentials

`bin/workbench` reads the file named by `WORKBENCH_CREDS_FILE` (default `$HOME/.config/rka-aris/creds.env`, `NAME=value` lines) and exports only the names listed in `creds.allow`: the SEC EDGAR user agent, Semantic Scholar, Zotero, CORE and FRED keys. `bin/workbench creds` shows which are found, by name only. Compose passes each to the container that needs it: the Zotero and CORE keys go to the gate, which looks for full texts itself, not to the workbench.

WRDS credentials, model-provider keys other than an optional `ANTHROPIC_API_KEY`, and GitHub credentials never enter the container. WRDS is reached only through the Gateway Tools plugin; the managed policy in `docker/workbench/CLAUDE.md` states the rules.

## Tests

On the host (Python 3.11 or later; needs a checkout of `fu-research-suite`):

```bash
FU_RESEARCH_SUITE_ROOT=/path/to/fu-research-suite python3 workbench/scripts/test_runner.py
```

In the built image:

```bash
docker run --rm --entrypoint bash rka-aris-workbench:latest -lc 'cd /opt/rka-aris-bridge && python3 scripts/test_runner.py'
```

`bin/workbench run bash /opt/rka-aris-bridge/scripts/workbench_check.sh` checks every tool and skill link and runs the bridge end-to-end suite, as an agent, through the gate against the workbench's RKA; it creates throwaway projects there.

The gate: `python3 workbench/scripts/test_gate.py` on the host (no Docker). `scripts/e2e_litgate.py` and `scripts/e2e_queue.py --api-url <throwaway RKA>` start a gate in front of that RKA and run the full-text and queue rules end to end, the PI's acts going through the PI listener. `python3 workbench/scripts/gate_integration.py` starts the stack and checks from inside a workbench container that RKA is reachable only through the gate, that the PI listener is not, and that the gate refuses what it should until the PI has acted; it is not run by default.

**Host ports.** On Docker Desktop a container reaches every port published on the host's loopback through `host.docker.internal`. Run no unauthenticated RKA on host ports while the workbench runs, or disable host access for the workbench network; `gate_integration.py` prints a WARNING for each one it finds. See `gate/DESIGN.md`, Known limits.

## More

`docs/BRIDGE.md` describes the ARIS-to-RKA bridge, the full-text rule and the writing stage; `gate/DESIGN.md` describes the gate.
