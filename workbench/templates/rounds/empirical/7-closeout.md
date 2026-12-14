Close the round.

1. Build the final PDF into {{build_dir}}; run the project's numbers checker and `page_check.py facts`.
2. `rka-aris lit audit` must report 0. `rka-aris sync` must succeed. Re-render the claim ledger.
3. `rka-aris queue review`, then `rka-aris digest --out {{round_dir}}/PI_DIGEST.md`: the one page the PI reads. Everything provisional or parked is on it.
4. The step report is the round's report: each result with its verdict (including those against the paper), every audit result (graded, and ARIS's own), each referee round's score and main points, page count and abstract length, the checks run, and what is open for the PI.

TASKS (written by the lead for this round):
