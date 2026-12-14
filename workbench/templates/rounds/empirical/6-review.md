Referee loop. Load auto-review-loop and follow it: one reviewer thread for the whole loop ({{reviewer_model}}, max, as a referee of {{venue}}, hard), at most three rounds, not shown earlier reviewers' memory.

1. Give every referee point a stable id in {{round_dir}}/review/points.json: a JSON list with `id`, `round`, `point`, `severity`, and `recurs` (ids or file references of the same point in earlier rounds' reviews, if any).
2. Answer every point in {{round_dir}}/review/responses.json (`{"id", "action", "reason"}`). New analysis in response to a point gets its own locked plan and goes through the queue if it changes the paper's design.
3. The reviewer's instructions include templates/reviews/calibration.md in full, unchanged.
4. Scores are compared only within this thread. In the report, list this loop's scores by round, and keep any earlier fresh-reader score in a separate table. List recurring points on their own.

TASKS (written by the lead for this round):
