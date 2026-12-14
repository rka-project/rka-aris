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
| This directory | the RKA bridge (`rka_aris_bridge/`, `/opt/rka-aris-bridge`), the `research-writing` skill, round templates, the full-text reading gate and the managed Claude Code policy in `docker/workbench/`, and the RKA gate (`gate/`, its own small image) |
| Research tools | a Python environment (pandas, statsmodels, linearmodels and more), LaTeX unless `WITH_LATEX=0` |
| Gateway Tools (optional) | installed at container start only when `GATEWAY_MARKETPLACE_URL` is set; without it the entrypoint prints one line and skips the install |

Compose project `rka-aris`, images `rka-aris-workbench:latest` and `rka-aris-gate:latest`, volumes `rka-aris_rka-data`, `rka-aris_home` and `rka-aris_gate-audit`, RKA web UI at `http://127.0.0.1:9741` through the gate (`WORKBENCH_GATE_PORT`).

## Architecture

Two networks keep the agents away from RKA. On `core` are RKA, its worker and the gate; on `agent` are the gate and the workbench container. The workbench is not on `core`: from inside it, `rka` does not resolve, RKA publishes no port on the host, and the only address that leads to RKA is `RKA_API_URL=http://gate:9712`. The gate (`gate/README.md`) passes reads, refuses every write that is not on its list of routes agents use, refuses any write in the PI's name, and logs every write to a volume only it mounts. Unattended rounds start the same workbench service, so they are on the same network.

**The PI** opens the RKA web UI at `http://127.0.0.1:9741`, user `pi`. The password is in `$HOME/.config/rka-aris/gate.env` (`WORKBENCH_GATE_SECRETS`), which `bin/workbench gate-secrets` creates once (mode 600) and every compose command checks; it lies outside every mounted folder and is handed to the gate alone. The same file holds a second password, user `lead`, for a supervising session on the host: it can write through any route except as the PI and except the gate's forbidden routes, and it can record the PI's verbatim words with `POST /gate/pi/transcribe`.

**Agents** (Claude Code, Codex, the rka MCP server, `rka-aris`) read everything in RKA and write through the routes in `gate/routes.json`: notes, literature, experiments, missions, checkpoints, decisions as `brain` or `executor`, and the rest listed in `gate/ROUTES.md`. They cannot write as the PI, record a PI selection, correct attribution, change RKA's configuration, hooks or LLM settings, import or delete projects, or apply proposals meant for a reviewer. The full-text gate and the PI queue rules still run in the agent-side hook as well; a later change moves them into the gate.

## Prerequisites

Docker with Compose v2 and BuildKit, Python 3 on the host (for `bin/workbench`), network access to GitHub, npm and Debian mirrors. The first build takes 10 to 20 minutes.

## Commands

Run from the repository root or from `workbench/`:

```bash
workbench/bin/workbench build     # builds the RKA image, then the workbench image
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

`bin/workbench` reads the file named by `WORKBENCH_CREDS_FILE` (default `$HOME/.config/rka-aris/creds.env`, `NAME=value` lines) and exports only the names listed in `creds.allow`: the SEC EDGAR user agent, Semantic Scholar, Zotero, CORE and FRED keys. `bin/workbench creds` shows which are found, by name only. Compose passes each to the container that needs it.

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

`bin/workbench run bash /opt/rka-aris-bridge/scripts/workbench_check.sh` checks every tool and skill link and runs the end-to-end suites against the workbench's RKA; it creates throwaway projects there.

The gate: `python3 workbench/scripts/test_gate.py` on the host (no Docker). `python3 workbench/scripts/gate_integration.py` starts the stack and checks from inside a workbench container that RKA is reachable only through the gate and that the gate refuses what it should; it is not run by default.

## More

`docs/BRIDGE.md` describes the ARIS-to-RKA bridge, the full-text gate and the writing stage.
