Audit of the text against the evidence, by another model, in fresh threads. Load paper-claim-audit and citation-audit and follow them, with these changes: the step ends on the graded result that `rka-aris check audit` computes, not on ARIS's PASS; and at most two passes.

1. Freeze what the auditors read: copy {{manuscript}} and the files it inputs, and the bibliography, into {{round_dir}}/audit/snapshot/ and record each sha256. Auditors read the snapshot.
2. Paper-claim audit (Codex, fresh thread, registered job with `--expect-no-changes`, as the working rules describe). Its instructions end with templates/reviews/audit_output.md filled for kind `claims`, out_file {{round_dir}}/audit/claims.json, and with templates/reviews/calibration.md in full.
3. Citation audit (Codex, fresh thread, registered job), the same with kind `citations`, out_file {{round_dir}}/audit/citations.json.
4. Grade each: `rka-aris check audit --findings {{round_dir}}/audit/claims.json --responses {{round_dir}}/audit/responses.json` (and the same for citations.json).
   - A blocking item (number_mismatch, aggregation_mismatch, missing_evidence; REMOVE) cannot be answered with a disposition. Fix it, take a new snapshot, and audit again: the audit on file must show none.
   - An item to handle (unsupported_claim, scope_overclaim, understated_claim, REPLACE, FIX, and config_mismatch or ambiguous_mapping on a main-line claim) gets a disposition in responses.json: `{"id", "action", "reason"}`, action fixed / rejected / queued (with `"checkpoint"`).
   - After the audit you may change wording. The check compares the snapshot with the current text: if a number, a citation or a reference changed, the audit is stale and must be run again on the current text. Wording alone does not make it stale.
5. Page check on the built PDF with a Codex reader (`page_check.py`), and validate the receipts. Report each check's independence grade as the validator gives it.
6. In the report give the graded result line for each audit and, beside it, ARIS's own PASS, WARN or FAIL.

TASKS (written by the lead for this round):
