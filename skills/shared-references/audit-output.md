# Audit Output: Frozen Snapshot, Fixed Structure, Graded Exit

Used by `paper-claim-audit` and `citation-audit`. ARIS's own artifact
(`PAPER_CLAIM_AUDIT.json`, `CITATION_AUDIT.json`, verdict PASS / WARN / FAIL)
is still written; this file adds what an unattended run ends on.

## 1. Freeze what the auditor reads

Before the reviewer call, copy the manuscript, every file it `\input`s, and the
bibliography into a snapshot directory (default `.aris/audit/snapshot/`; a
calling step may name another) and record each file's sha256. The auditor reads
the snapshot, never the working files, and is told in writing not to modify any
file.

## 2. Output structure

The auditor writes one JSON object (default `.aris/audit/claims.json` or
`.aris/audit/citations.json`):

```json
{"kind": "claims | citations",
 "audited": [{"path": "<working file, relative to the project root>",
              "sha256": "<sha256 of the snapshot copy>",
              "snapshot": "<the frozen copy it read, relative to the project root>"}],
 "total": <number of items below>,
 "items": [{"id": "C1", "status": "<one status>", "main_line": true,
            "quote": "<verbatim from the paper>",
            "evidence": "<file, table or record it was checked against>",
            "note": "<what differs; empty for a match>"}]}
```

List every item checked, matches included: the count is how coverage is judged.

- Statuses for `claims`: `exact_match`, `rounding_ok`, `ambiguous_mapping`,
  `config_mismatch`, `missing_evidence`, `aggregation_mismatch`,
  `number_mismatch`, `scope_overclaim`, `unsupported_claim`,
  `understated_claim`. `main_line` is true when a headline claim (abstract,
  introduction, conclusion, a main table) rests on the item.
- Statuses for `citations`: `KEEP`, `FIX` (metadata wrong), `REPLACE` (the
  source does not support the sentence), `REMOVE` (the source cannot be found).
  The citation key is the id.

The auditor's instructions also include [`calibration.md`](calibration.md).

## 3. Graded exit

The step ends on the result of
`rka-aris check audit --findings <audit json> --responses <responses json>`, not
on PASS:

| Grade | Claims | Citations | What it needs |
|---|---|---|---|
| blocking | `number_mismatch`, `aggregation_mismatch`, `missing_evidence` | `REMOVE` | Fix it, take a new snapshot, audit again. The audit on file must show none. A disposition does not answer it. |
| to handle | `unsupported_claim`, `scope_overclaim`, `understated_claim`; `config_mismatch` or `ambiguous_mapping` when `main_line` is true | `REPLACE`, `FIX` | A disposition `{"id", "action", "reason"}` with action `fixed`, `rejected` or `queued` (with `"checkpoint"`, see [`pi-queue.md`](pi-queue.md)). |
| recorded | `exact_match`, `rounding_ok`; the two above off the main line | `KEEP` | Nothing. |

Report the graded result line and, beside it, ARIS's own PASS / WARN / FAIL.
Where `rka-aris` is not installed, apply the same table by hand and report it.

## 4. When the audit goes stale

After the audit, wording may change. The audit is stale only when a number, a
citation or a reference changed between the snapshot and the current text
(`rka-aris check audit` compares them); then audit the current text again. A
wording-only edit does not make it stale.
