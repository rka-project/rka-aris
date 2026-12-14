Writing. Load research-writing and follow it, including its section on the lab's checks. Write only for claims whose evidence is in place in the ledger from step 3.

1. Before a wording-only pass, save a copy of the text; after it, run `verify_prose_fidelity.py diff` on the pair and the project's numbers check: a wording pass changes no number, citation or claim.
2. `rka-aris check scan {{manuscript}} --venue {{venue}} --paper-type {{paper_type}}` must report ok: it runs the suite's venue scan and keeps every finding above INFO. Fix each one; do not argue with it in the report.
3. Build the PDF into {{build_dir}} and run `page_check.py facts` on it.

TASKS (written by the lead for this round):
