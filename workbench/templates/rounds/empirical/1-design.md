Design. Nothing is estimated or coded in this step.

1. For each question this round answers, write a plan file in {{round_dir}}/plans/ (one .md per analysis): the question, the identification or comparison, the sample rule, the coding manual if there is coding, the exact verdict rule, and what result would count against the paper. A plan is locked once registered: later steps follow it as written.
2. Design review before any data is touched: load design-review and follow it, with PLANS_DIR {{round_dir}}/plans, OUTPUT_DIR {{round_dir}}/design_review and venue {{venue}}. Run the reviewer as a registered job in a fresh thread, with the plans in the prompt and a read-only sandbox: `rka-aris job run --id design-review --timeout 2400 -- codex exec -m {{reviewer_model}} -c model_reasoning_effort=max -s read-only --skip-git-repo-check --ephemeral -o {{round_dir}}/design_review/findings.json "$(cat PROMPT_FILE)"`.
3. Answer every finding in {{round_dir}}/design_review/responses.json as the skill says, and revise the plans accordingly.
4. Register each final plan in RKA as an experiment whose plan protocol names the file and its sha256 (`sha256sum`), so the registration time is on RKA's clock. Do not start a run.

TASKS (written by the lead for this round):
