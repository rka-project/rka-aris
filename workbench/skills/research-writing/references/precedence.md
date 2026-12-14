# Precedence: which writing rule wins

Five skills give style advice and several contradict each other. Apply the
layers in this order. A higher layer always wins; a lower layer may only act
inside the room the higher ones leave.

## 1. Record truth (never overridden)

Sources: RKA claim records, ARIS `paper-write` rules 1-7 and `paper-claim-audit`,
academic-humanizer Layers 3-4, Edwin Hu's "attribute every number".

- Numbers, citations, units, sample sizes and test names are copied from the
  record. No rewrite pass may change them.
- A claim is stated no stronger than its RKA `evidence_status`:

  | `evidence_status` | How the paper may state it |
  |---|---|
  | `supported` | Plainly: "We find…", "X reduces Y by…" |
  | `partially_supported` | With its qualifier in the same sentence, taken from the scope contract or `CLAIM_GAPS.md` |
| either, but scope not `ready` | Not yet: the renderer holds it back until the PI reviews its scope |
  | `inconclusive`, `unassessed` | Not in the abstract, introduction or conclusion. At most "we explore…" in the body, labeled as exploratory |
  | `contradicted` | Not as a finding. Report the result honestly if the table needs it |

- The scope contract binds: a condition is stated where the claim is made; a
  `prohibited_extension` is never written, in any section.
- Tables stay complete. A row or column that hurts the story is not dropped.
- A paper is cited for what its full text says, not its abstract. A claim
  resting on a paper that is not `read` (`rka-aris lit status`) is not on the
  main line, and no rewrite may cite it for more than its abstract states.

## 2. Method integrity (empirical track)

Source: Edwin Hu's ds rules, adapted in [empirical-integrity.md](empirical-integrity.md).
What the paper may report is fixed before writing: the locked specification,
its standard-error choice, the sample waterfall, the robustness set. A result
produced by a specification change after the results were seen is not
reportable until the PI approves the change (R4).

## 3. Story selection (anti-defensive, bounded)

Sources: anti-defensive-writing §1, §3, §4; ARIS `paper-write` rules 9-11.

Allowed: pick one contest; lead with the strongest *supported* claim; order
sections around it; cut side explorations, process diaries and self-audits;
replace self-deprecating language ("merely", "limited improvement") with the
measured magnitude.

Not allowed, whatever anti-defensive says:
- omitting a scope condition or counterevidence that RKA records against a
  claim the paper states (rule 1 wins);
- hiding a weakness the reader needs to judge a stated claim. Put it in the
  Limitations section and, where it bounds a specific claim, next to that claim.

"Never volunteer weakness" therefore applies only to material that bears on no
stated claim. anti-defensive runs only when invoked by name, at this stage.

## 4. Venue register

| Track | Register |
|---|---|
| Finance, accounting, economics journals | `writing-econ` on top of `writing-general` (Edwin Hu, extracted writing skills) |
| ML / security conferences | ARIS `shared-references/writing-principles.md` + venue checklist |
| NSF / NIH proposals | academic-humanizer Layer 6 |
| Law review | out of scope; do not import the econ register |

## 5. Surface cleanup

ML and proposals: academic-humanizer Layers 1-2. Finance / econ: Edwin Hu's
`de-ai-revise` with `ai-anti-patterns`, which leaves the register's
corpus-vindicated phrases alone. Either way they touch wording only, inside
everything above.

## Resolved conflicts

| Conflict | Ruling |
|---|---|
| Em dashes: humanizer removes all; Edwin finds them no register marker | Econ track: keep them, avoid more than one per paragraph. ML track: humanizer rule. |
| "To be sure,", "Of course,", "we acknowledge that", "Admittedly," | Econ track: idiomatic, keep. Elsewhere humanizer judges. |
| Hedging: humanizer keeps "suggests"; anti-defensive bans weak phrasing; ARIS says calibrate | Calibrate to `evidence_status` (rule 1 table). Vague stacked hedges ("may potentially") are removed in every track. |
| Limitations: anti-defensive minimizes; ARIS wants one section | One Limitations section, plus the in-line scope qualifier where a claim is bounded. |
| Claim registries: ARIS `CLAIMS_FROM_RESULTS.md`, K-Dense claims.csv, Edwin CLAIM-NN | RKA `clm_` ids are the identity; `CLAIM_MAP.json` maps `C#` to them. Do not install K-Dense `scientific-writing`. |
| Passive voice | Not a register marker (Edwin's corpus). Rewrite only when the actor matters. |

## After any rewrite pass

Any pass that edits text (humanizer, anti-defensive, ARIS improvement loop,
manual polish) is wrapped by `scripts/numbers_diff.py` (before/after, no
rounding allowed) and followed by `/paper-claim-audit` on the result. A number
that moved is a FAIL even if the prose improved. Neither check reads RKA, so
scope compliance (rule 1) stays a review item: compare each main-line sentence
with its contract in `NARRATIVE_REPORT.md`.
