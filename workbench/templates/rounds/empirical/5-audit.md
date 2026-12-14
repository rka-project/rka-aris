Audit of the text against the evidence, by another model, in fresh threads. Load paper-claim-audit and citation-audit and follow them: the auditors read a frozen snapshot, write the structure in shared-references/audit-output.md, include shared-references/calibration.md, and the step ends on the graded result of `rka-aris check audit` with ARIS's own PASS, WARN or FAIL reported beside it. At most two passes.

1. Snapshot directory: {{round_dir}}/audit/snapshot/ (copy {{manuscript}}, the files it inputs, and the bibliography).
2. Paper-claim audit: Codex, fresh thread, registered job with `--expect-no-changes`, as the working rules describe; output {{round_dir}}/audit/claims.json.
3. Citation audit: the same, output {{round_dir}}/audit/citations.json.
4. Grade each: `rka-aris check audit --findings {{round_dir}}/audit/claims.json --responses {{round_dir}}/audit/responses.json` (and the same for citations.json). Dispositions go in {{round_dir}}/audit/responses.json.
5. Page check on the built PDF with a Codex reader (`page_check.py`), and validate the receipts. Report each check's independence grade as the validator gives it.
6. In the report give the graded result line for each audit and, beside it, ARIS's own PASS, WARN or FAIL.

TASKS (written by the lead for this round):
