Output. Write {{out_file}} as one JSON object:

  {"kind": "{{kind}}",
   "audited": [{"path": "<file you read, relative to the project root>", "sha256": "<its sha256>",
                "snapshot": "<the frozen copy you were given, relative to the project root>"}],
   "total": <number of items below>,
   "items": [{"id": "C1", "status": "<one status>", "main_line": true | false,
              "quote": "<verbatim from the paper>", "evidence": "<file, table or RKA id you checked it against>",
              "note": "<what differs; empty for a match>"}]}

List every item you checked, matches included: the count is how coverage is judged.

Statuses for kind "claims": exact_match, rounding_ok, ambiguous_mapping, config_mismatch, missing_evidence, aggregation_mismatch, number_mismatch, scope_overclaim, unsupported_claim, understated_claim. `main_line` is true when a headline claim (abstract, introduction, conclusion, a main table) rests on the item.

Statuses for kind "citations": KEEP, FIX (metadata wrong), REPLACE (the source does not support the sentence), REMOVE (the source cannot be found). Use the citation key as the id.

Read the frozen copy in the snapshot path, not the working file, and do not modify any file.
