# Track: ML / security conference paper

For ARIS-native work (e.g. detectability, sat-edge, hyperscalar). ARIS runs the
experiments and the bridge has already synced them into RKA.

| # | Stage | Run | Reads from RKA | Writes to RKA | PI decision |
|---|---|---|---|---|---|
| 1 | Literature | `/research-lit`, `citation-management` | `literature` | papers via the bridge | — |
| 1b | Read what matters | `rka-aris lit fetch`, read, `process_paper` with body passages; `rka-aris lit request` when no full text | `lit status` | full text as a source, passages as claims | every full-text request; any `WAIVE` |
| 2 | Claim ledger | `scripts/rka_narrative.py` | `claim_verification_pack`, `research_map` | nothing | headline claim and contest → `record_decision` |
| 3 | Plan and contract | `/paper-plan`, then `/paper-writing` Phase 1.5 | the rendered files | data-needed notes for each gap slot | accept `PAPER_ACCEPTANCE_CONTRACT.md` |
| 4 | Story | `anti-defensive-writing-en` by name, bounded by precedence rule 3 | `CLAIM_GAPS.md` | — | the contest, if it changed |
| 5 | Draft | `/paper-write` | — | — | — |
| 6 | Figures | `scientific-visualization` | observations | — | — |
| 7 | Audit | `/paper-claim-audit`, `/citation-audit`, `/kill-argument` at `assurance: submission`; optional `peer-review` | none (auditors read files cold) | `rka-aris sync` → notes, mission audits | every claim narrowing → `set_claim_scope` |
| 8 | Polish | `academic-humanizer` (ML: em dashes removed), wrapped in `numbers_diff.py`, then `/paper-claim-audit` again | — | sync again | — |
| 9 | Reader check | `review-academic-writing`, manual | — | — | submit |
| 10 | Rebuttal | ARIS `/rebuttal`; reviews registered with `register_source` | claim pack again | concessions as PI notes | every concession and promise |

Gates:
- Stage 2 → 3 only when the PI has seen `CLAIM_GAPS.md`.
- Stage 7 → 8 only on audit PASS or a PI-accepted WARN.
- Stage 8 is not done until `/paper-claim-audit` passes on the polished text.
