Referee loop. Load auto-review-loop and follow it with its defaults (one reviewer thread, hard, at most three rounds, the calibration text, points and responses with stable ids, a closing fresh reading): {{reviewer_model}}, max, as a referee of {{venue}}, not shown earlier reviewers' memory.

1. Referee points go in {{round_dir}}/review/points.json and their answers in {{round_dir}}/review/responses.json (the skill's format). New analysis in response to a point gets its own locked plan and goes through the queue if it changes the paper's design.
2. In the report, list this loop's scores by round, the fresh reading's score in a separate table, and recurring points on their own.

TASKS (written by the lead for this round):
