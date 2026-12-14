# Write routes of RKA Core and what the gate does with them

RKA Core `d095205` has 207 paths and 125 write routes (POST, PUT, PATCH, DELETE). On the agent listener 81 are allowed (`pending-gate`), 29 are listed as `forbidden` with a reason, and 15 are not listed, so `default-deny` refuses them. `routes.json` is the table the gate reads; this file is the inventory behind it.

## How the list was made

Three sources, reconciled route by route:

1. **RKA's MCP server** (`rka mcp`, the `rka_execute` and `rka_query` tools agents use). Every operation was traced from `rka/mcp/verb_dispatch.py` to its handler in `rka/mcp/handlers/` and to the REST call the handler makes. `rka_query` is not read-only: nine scopes POST (search, context, graph packs and others), and every first tool call per project POSTs `/api/hooks/fire`.
2. **The bridge** (`rka_aris_bridge/`, `shim/`, `skills/research-writing/scripts/`): every `client.post` and `client.put`.
3. **Observation.** The gate ran with `GATE_MODE=observe` in front of a throwaway RKA while `scripts/e2e_litgate.py`, `scripts/e2e_queue.py` and `scripts/e2e.py` ran through it: 139 writes on 23 routes. All 23 are explained by sources 1 and 2 except `POST /api/claims`, which only the test harness calls (it stands in for the PI), so it stays denied.

A route counts as used if an MCP operation or the bridge calls it. Used routes are allowed unless they fall in the forbidden zone: configuration, LLM settings, hooks, project import and delete, administration (eviction, enrich, graph refresh), and anything that records a PI act (PI selection, attribution correction, `confirmed_by: pi` confirmations, applying or rejecting a reviewed proposal, blessing a summary). Routes nobody uses are not listed.

`upsert_argument_spine` makes no REST call (the MCP handler refuses it itself); `reset_session` and `session_digest` only read. Every other MCP operation's REST mapping was determined.

## Fields RKA fills in as the PI

Some request models default an identity field to `pi` when it is omitted, so the identity rule alone would miss them. The gate requires the field on these routes (`require` in `routes.json`): `POST /api/literature` (`added_by`), `POST /api/decisions/{dec_id}/outcomes` (`recorded_by`), `POST /api/decisions/link-supersession` (`actor`). `POST /api/import/batch` is forbidden for the same reason: its literature entries default `added_by` to `pi` one level down. The other models with a `pi` default are on forbidden routes (hooks, configuration, `confirmed_by`, QA, bless).

RKA also treats a request without an `X-RKA-Actor` header as coming from its web UI. The agent listener always sends `X-RKA-Actor: executor`, whatever the agent sent.

## Streaming and large bodies

No route streams (no server-sent events, no websockets). Two routes take file uploads, `POST /api/import/bibtex-file` and `POST /api/projects/import`; agents use neither and both are refused. `GET /api/projects/export` returns a zip file. The gate passes every response through as it arrives (64 KiB at a time) and never holds a whole response. Request bodies of writes are read whole, because they must be inspected, up to 64 MiB.

## Inventory

| Method | Route | Used by | Gate | Reason or later gate |
|---|---|---|---|---|
| DELETE | `/api/hooks/{hook_id}` | MCP: hook_delete | forbidden | deletes an RKA hook; hooks are configuration |
| DELETE | `/api/projects/{project_id}` | nobody | forbidden | deletes a project |
| DELETE | `/api/topics/{topic_id}` | nobody | denied | no agent path uses it |
| PATCH | `/api/manuscripts/{manuscript_id}` | MCP: update_manuscript | pending-gate |  |
| POST | `/api/artifacts` | nobody | denied | no agent path uses it |
| POST | `/api/artifacts/{artifact_id}/extract` | nobody | denied | no agent path uses it |
| POST | `/api/checkpoints` | MCP: submit_checkpoint, create_gate; bridge: lit fetch, queue add; observed | pending-gate | later: queue/full-text binding |
| POST | `/api/claims` | test harness only: e2e_litgate setup (stands in for the PI) | denied | no agent path uses it |
| POST | `/api/claims/edges` | MCP: create_cluster, assign_claims_to_cluster | pending-gate |  |
| POST | `/api/claims/{claim_id}/scope` | MCP: set_claim_scope; observed | pending-gate |  |
| POST | `/api/clusters` | MCP: create_cluster | pending-gate | later: literature gate |
| POST | `/api/clusters/merge` | MCP: merge_clusters | pending-gate | later: literature gate |
| POST | `/api/clusters/split` | MCP: split_cluster | pending-gate | later: literature gate |
| POST | `/api/config/embedding/backfill` | nobody | forbidden | starts an embedding backfill; administration is the PI's |
| POST | `/api/config/embedding/backfill/{job_id}/cancel` | nobody | forbidden | cancels an embedding backfill; administration is the PI's |
| POST | `/api/config/embedding/test` | nobody | forbidden | tests embedding configuration; configuration is the PI's |
| POST | `/api/config/zotero/test` | nobody | forbidden | tests Zotero configuration; configuration is the PI's |
| POST | `/api/context` | MCP: query context | pending-gate |  |
| POST | `/api/decisions` | MCP: record_decision; bridge: queue add; observed | pending-gate | later: literature gate, queue binding |
| POST | `/api/decisions/link-supersession` | MCP: link_supersession | pending-gate | later: queue/full-text binding; must name actor (RKA defaults it to pi) |
| POST | `/api/decisions/{dec_id}/options` | nobody | denied | no agent path uses it |
| POST | `/api/decisions/{dec_id}/options/bulk` | MCP: present_decision | pending-gate | later: literature gate |
| POST | `/api/decisions/{dec_id}/outcomes` | MCP: record_outcome | pending-gate | must name recorded_by (RKA defaults it to pi) |
| POST | `/api/decisions/{dec_id}/supersede` | MCP: supersede_decision, record_decision; observed | pending-gate | later: literature gate, queue binding |
| POST | `/api/enrich` | nobody | forbidden | re-enriches the whole project; administration is the PI's |
| POST | `/api/entities/resolve` | MCP: query resolve_entities | pending-gate |  |
| POST | `/api/eviction-sweep` | MCP: eviction_sweep | forbidden | evicts context entries; administration is the PI's |
| POST | `/api/evidence-locators` | MCP: add_evidence_locator | pending-gate |  |
| POST | `/api/execution-audits` | MCP: record_execution_audit; bridge: sync; observed | pending-gate |  |
| POST | `/api/experiment-observations` | MCP: record_experiment_observation; bridge: sync; observed | pending-gate |  |
| POST | `/api/experiment-runs` | MCP: create_experiment_run; bridge: sync; observed | pending-gate |  |
| POST | `/api/experiment-runs/{run_id}/transition` | MCP: transition_experiment_run; bridge: sync; observed | pending-gate |  |
| POST | `/api/experiments` | MCP: create_experiment; bridge: sync; observed | pending-gate |  |
| POST | `/api/experiments/{experiment_id}/plans` | MCP: append_experiment_plan | pending-gate |  |
| POST | `/api/experiments/{experiment_id}/transition` | MCP: transition_experiment | pending-gate |  |
| POST | `/api/freshness/detect-contradictions` | MCP: query contradictions | pending-gate |  |
| POST | `/api/freshness/flag-stale` | MCP: flag_stale, evaluate_gate | pending-gate |  |
| POST | `/api/freshness/resolve-stale` | MCP: resolve_stale | pending-gate |  |
| POST | `/api/graph/claim-verification-pack` | MCP: query claim_verification_pack; bridge: research-writing rka_narrative.py; observed | pending-gate |  |
| POST | `/api/graph/multi-hop` | MCP: query multi_hop | pending-gate |  |
| POST | `/api/graph/refresh` | nobody | forbidden | rebuilds the graph view; administration is the PI's |
| POST | `/api/graph/report-context` | MCP: query collect_report_context | pending-gate |  |
| POST | `/api/hooks` | MCP: hook_add | forbidden | adds an RKA hook (created_by defaults to pi); hooks are configuration |
| POST | `/api/hooks/fire` | MCP: every tool call (session_start, once per project), extract_claims | pending-gate |  |
| POST | `/api/import/batch` | MCP: batch_import | forbidden | batch entries default to PI authorship (a literature entry without added_by is added by pi); record entries one at a time |
| POST | `/api/import/bibtex` | MCP: import_bibtex, record_literature | pending-gate |  |
| POST | `/api/import/bibtex-file` | nobody | denied | no agent path uses it |
| POST | `/api/ingest/document` | MCP: ingest_document, record_note | pending-gate |  |
| POST | `/api/interpretations` | MCP: create_interpretation_candidate, extract_claims; bridge: sync; observed | pending-gate |  |
| POST | `/api/interpretations/{candidate_id}/hints` | MCP: add_interpretation_hint | pending-gate |  |
| POST | `/api/interpretations/{candidate_id}/triage` | MCP: triage_interpretation_candidate; observed | pending-gate |  |
| POST | `/api/literature` | MCP: record_literature, search_semantic_scholar, search_arxiv; bridge: sync; observed | pending-gate | must name added_by (RKA defaults it to pi) |
| POST | `/api/literature/process-paper` | MCP: process_paper, record_literature; observed | pending-gate |  |
| POST | `/api/literature/{lit_id}/enrich-doi` | MCP: enrich_doi, record_literature | pending-gate |  |
| POST | `/api/literature/{lit_id}/link_zotero` | MCP: link_literature_to_zotero, record_literature | pending-gate |  |
| POST | `/api/llm/check` | nobody | forbidden | checks RKA's LLM settings; LLM settings are the PI's |
| POST | `/api/manuscript-source-proposals/{proposal_id}/apply` | nobody | forbidden | applying a proposal is the reviewer's act in the web UI |
| POST | `/api/manuscript-source-proposals/{proposal_id}/reject` | nobody | forbidden | rejecting a proposal is the reviewer's act in the web UI |
| POST | `/api/manuscripts` | MCP: register_manuscript | pending-gate |  |
| POST | `/api/manuscripts/checkpoints/{checkpoint_id}/resolve` | MCP: resolve_manuscript_checkpoint | pending-gate |  |
| POST | `/api/manuscripts/native` | MCP: create_manuscript | pending-gate |  |
| POST | `/api/manuscripts/{manuscript_id}/checkpoints` | MCP: create_manuscript_checkpoint | pending-gate |  |
| POST | `/api/manuscripts/{manuscript_id}/claims/{claim_ref}/ratifications` | MCP: ratify_manuscript_claim | pending-gate |  |
| POST | `/api/manuscripts/{manuscript_id}/outline/proposals` | MCP: prepare_manuscript_outline_proposal | pending-gate |  |
| POST | `/api/manuscripts/{manuscript_id}/source/proposals` | nobody | denied | no agent path uses it |
| POST | `/api/manuscripts/{manuscript_id}/source/read` | nobody | denied | no agent path uses it |
| POST | `/api/manuscripts/{manuscript_id}/transition` | MCP: transition_manuscript_phase | pending-gate |  |
| POST | `/api/manuscripts/{manuscript_id}/verification-attestations` | MCP: record_verification_attestation | pending-gate |  |
| POST | `/api/missions` | MCP: create_mission; observed | pending-gate |  |
| POST | `/api/missions/{mis_id}/report` | MCP: submit_report | pending-gate |  |
| POST | `/api/notes` | MCP: record_note; bridge: sync; observed | pending-gate |  |
| POST | `/api/notes/{directive_id}/dependencies` | MCP: record_directive_dependency | pending-gate |  |
| POST | `/api/notes/{note_id}/attribution-corrections` | MCP: correct_note_attribution | forbidden | corrects who said something; only the PI does it, in the RKA web UI |
| POST | `/api/notifications/clear` | MCP: brain_notifications_clear | pending-gate |  |
| POST | `/api/planning/branches` | MCP: create_planning_branch | pending-gate |  |
| POST | `/api/planning/branches/{branch_id}/artifacts` | MCP: append_planning_artifact_version | pending-gate |  |
| POST | `/api/planning/branches/{branch_id}/evaluation-missions` | MCP: create_planning_evaluation_mission | pending-gate |  |
| POST | `/api/planning/branches/{branch_id}/evaluation-result-proposals` | MCP: prepare_planning_evaluation_result | pending-gate |  |
| POST | `/api/planning/branches/{branch_id}/prepare-contribution` | MCP: prepare_planning_contribution | pending-gate |  |
| POST | `/api/planning/branches/{branch_id}/promote-rq` | MCP: promote_planning_rq | forbidden | records a PI confirmation (confirmed_by can only be pi) |
| POST | `/api/planning/branches/{branch_id}/ratify-contribution` | MCP: ratify_planning_contribution | forbidden | records a PI confirmation (confirmed_by can only be pi) |
| POST | `/api/planning/branches/{branch_id}/transition` | MCP: transition_planning_branch | pending-gate |  |
| POST | `/api/projects` | MCP: create_project; observed | pending-gate |  |
| POST | `/api/projects/import` | nobody | forbidden | imports a whole project pack |
| POST | `/api/qa/ask` | nobody | forbidden | records a question as asked by the PI (actor defaults to pi) |
| POST | `/api/qa/verify/{qa_log_id}/{source_index}` | nobody | forbidden | records a verification by the PI (actor defaults to pi) |
| POST | `/api/research-questions/advance` | MCP: advance_rq | pending-gate | later: literature gate |
| POST | `/api/review-queue` | nobody | denied | no agent path uses it |
| POST | `/api/search` | MCP: query search | pending-gate |  |
| POST | `/api/semantic-patches/context-manifests` | MCP: prepare_semantic_patch_context | pending-gate |  |
| POST | `/api/semantic-patches/proposals` | MCP: create_semantic_patch_proposal | pending-gate |  |
| POST | `/api/semantic-patches/proposals/{proposal_id}/apply` | MCP: apply_semantic_patch_proposal | forbidden | applying a proposal is the reviewer's act in the web UI; agents prepare proposals |
| POST | `/api/semantic-patches/proposals/{proposal_id}/reject` | MCP: reject_semantic_patch_proposal | forbidden | rejecting a proposal is the reviewer's act in the web UI; agents prepare proposals |
| POST | `/api/semantic-patches/providers/lm-studio/proposals` | MCP: generate_lm_studio_semantic_patch | pending-gate |  |
| POST | `/api/sources` | MCP: register_source; bridge: lit fetch; observed | pending-gate | later: queue/full-text binding |
| POST | `/api/sources/{source_id}/admissions` | MCP: admit_source_interpretation | pending-gate |  |
| POST | `/api/summaries/generate` | MCP: query generate_summary | pending-gate |  |
| POST | `/api/summaries/{summary_id}/bless` | nobody | forbidden | blessing a summary is the PI's act (actor defaults to pi) |
| POST | `/api/summarize` | MCP: query summarize | pending-gate |  |
| POST | `/api/topics` | nobody | denied | no agent path uses it |
| POST | `/api/verification/file-staleness-reviews` | nobody | denied | no agent path uses it |
| POST | `/api/workspace/ingest` | nobody | denied | no agent path uses it |
| POST | `/api/workspace/ingest/with-content` | MCP: bootstrap_workspace | pending-gate |  |
| POST | `/api/workspace/scan` | nobody | denied | no agent path uses it |
| POST | `/api/workspace/scan/from-host` | MCP: scan_workspace, bootstrap_workspace; query workspace_scan | pending-gate |  |
| PUT | `/api/checkpoints/{chk_id}/resolve` | MCP: resolve_checkpoint, evaluate_gate; observed | pending-gate | later: queue/full-text binding |
| PUT | `/api/claims/{claim_id}` | MCP: review_claims, resolve_contradiction; observed | pending-gate | later: literature gate |
| PUT | `/api/clusters/{cluster_id}` | MCP: create_cluster, review_cluster | pending-gate | later: literature gate |
| PUT | `/api/config/embedding` | nobody | forbidden | changes RKA's embedding configuration; configuration is the PI's |
| PUT | `/api/config/zotero` | nobody | forbidden | changes RKA's Zotero configuration (records actor=pi by default) |
| PUT | `/api/decision_options/{option_id}/dominated_by` | MCP: present_decision | pending-gate |  |
| PUT | `/api/decision_options/{option_id}/recommend` | MCP: present_decision | pending-gate |  |
| PUT | `/api/decisions/{dec_id}` | MCP: update_decision, bulk_update, present_decision; bridge: queue add, queue review; observed | pending-gate | later: literature gate, queue binding |
| PUT | `/api/decisions/{dec_id}/pi_selection` | MCP: record_pi_selection | forbidden | records the PI's own selection; only the PI does it, in the RKA web UI |
| PUT | `/api/hooks/{hook_id}/disable` | MCP: hook_disable | forbidden | disables an RKA hook; hooks are configuration |
| PUT | `/api/hooks/{hook_id}/enable` | MCP: hook_enable | forbidden | enables an RKA hook; hooks are configuration |
| PUT | `/api/literature/{lit_id}` | MCP: update_literature, bulk_update; bridge: sync, lit fetch; observed | pending-gate | later: queue/full-text binding |
| PUT | `/api/llm/config` | nobody | forbidden | changes RKA's LLM settings |
| PUT | `/api/manuscripts/{manuscript_id}/argument-spine` | nobody | denied | no agent path uses it |
| PUT | `/api/manuscripts/{manuscript_id}/references` | MCP: replace_manuscript_reference_manifest | pending-gate |  |
| PUT | `/api/missions/{mis_id}` | MCP: update_mission, update_mission_status | pending-gate |  |
| PUT | `/api/notes/{note_id}` | MCP: update_note, bulk_update | pending-gate | later: queue/full-text binding |
| PUT | `/api/review-queue/{review_id}` | MCP: review_cluster, resolve_contradiction | pending-gate | later: literature gate |
| PUT | `/api/status` | MCP: update_status | pending-gate |  |
| PUT | `/api/topics/{topic_id}` | nobody | denied | no agent path uses it |
