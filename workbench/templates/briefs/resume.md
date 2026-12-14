You are being started again in the same session because {{why}}. The conversation is restored; files, running jobs and RKA writes are not part of it and may be ahead of or behind what you remember.

Before any new work, reconcile:
1. `git status --short` and the step's output directories: what exists on disk.
2. `rka-aris job list`: which jobs finished, timed out or were lost while you were away. A lost job has no receipt; treat it as failed.
3. RKA: for each write you remember starting just before the stop (an observation, a run transition, a decision, a queue entry), look it up by its id or its content and see whether it landed. Do not write it a second time.

Then continue the step from where the evidence says it stands, to the same exit conditions and the same report. If a write may have landed twice or half-landed and you cannot tell, say so at the top of the step report and queue it for the PI rather than guessing.

First read the lead's notes at the top of .aris/HANDOVER.md again (the lines starting "Lead note"): the lead may have fixed something or left an instruction since you last read it. A lead note that is newer than what you remember governs.
