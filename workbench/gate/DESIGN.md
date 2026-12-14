# Design of the RKA gate

## The problem

The workbench runs AI agents with an unrestricted shell beside a research knowledge base (RKA Core) that has no authentication. Three rules matter for the research record:

- **Reading.** A decision, a claim's evidence status, a cluster's confidence or a research question's answer may rest only on papers that were read in full, not on abstracts.
- **The PI's decisions.** A judgment only the principal investigator (PI) should make is queued without stopping the run; the agent takes a provisional choice; only the PI answers.
- **Identity.** Nothing the agents write appears as written by the PI.

These rules were first enforced by a hook inside the agents' own container that read the text of each command or tool call before it ran. That could not hold. The hook saw what an agent intended to send, not what reached RKA; every rewrite of a shell command (chaining, quoting, brace expansion, a configuration file, a script file) was a new way around it. RKA itself accepted any request from any program in the container. And the records the rules depended on, which file was a paper's full text and which decision belonged to which queued question, were kept in RKA fields the agents could edit, so further rules had to protect those fields. Rules enforced inside the container they govern are advice.

The gate moves the rules out of that container, onto the requests that actually reach RKA, and moves the records they depend on into storage the agents cannot reach.

## Topology

```
              core network                                   agent network
  ┌──────────────────────────────────────────┐        ┌──────────────────────────┐
  │  rka  ◄──  rka-worker                    │        │                          │
  │   ▲                                      │        │                          │
  │   ├────── gate      (agent listener 9712)├────────┤  workbench container     │
  │   │                                      │        │  RKA_API_URL=gate:9712   │
  │   └────── gate-pi   (PI listener 9741) ──┼──► host 127.0.0.1:9741 (password) │
  └──────────────────────────────────────────┘        └──────────────────────────┘
```

- RKA and its worker are on the `core` network only and publish no port on the host.
- The workbench container is on the `agent` network only. From inside it, RKA's name does not resolve. The only route to RKA is the agent listener.
- One image runs as two containers. `gate` serves the agent listener and is on both networks. `gate-pi` serves the PI listener, is on `core` only, and is published on the host's loopback. From the workbench, `gate-pi` does not resolve and `gate:9741` does not listen.
- The two gate containers share two volumes that no other service mounts: the gate's store and the audit log. The PI's passwords are given to `gate-pi` only.

## Rule layers

Every request on the agent listener is handled in this order. Reads (`GET`, `HEAD`, `OPTIONS`) pass, with the transport actor set to `executor` whatever the agent sent. A write passes only if every layer passes; otherwise it is refused with HTTP 403 (or another 4xx or 5xx) and a JSON body that names the rule, says what was found and says what to do instead. Nothing of a refused write reaches RKA.

1. **Default deny.** The route (method and path template) must be in the route table. The table lists the write routes the agents' tools actually use, found by reading the tools' source and by observing a run with the gate in a forwarding-only mode. Every other write route is refused, so a route that RKA adds later is closed until someone lists it.
2. **Forbidden zone.** Listed routes that agents never call: configuration, hooks, project import and deletion, administration, and every route that records a PI act (the PI's selection among options, an attribution correction, a confirmation that can only be the PI's, applying a reviewed proposal).
3. **Identity.** No value anywhere in the body, the query string or JSON carried inside a string field writes in the PI's name: an actor field (`source`, `actor`, or a name ending in `_by` or `_actor`) equal to `pi` or `web_ui`, an `origin` of `human`, or a journal type that RKA records as a PI instruction. Duplicate JSON keys are all examined. Where RKA fills in the PI when a field is omitted, the field is required.
4. **The route's rule.** Each listed route carries either `allow`, with the reason nothing more is needed, or a named rule:
   - *Literature.* A write that turns literature into a conclusion passes only if every paper it rests on is read. The gate works out what it rests on from the request and from RKA's current records: a decision's own literature and the literature of the journal entries it cites, a claim's source entry, a cluster's member claims, a research question's literature. A reference the gate cannot interpret is refused. A journal entry that already backs an assessed claim or an active decision may gain literature only if that literature is read.
   - *Queue.* Checkpoints whose descriptions begin with `[PIQ]`, `[FULLTEXT ` or `[FULLTEXT-CONFIRM ` are created by the gate and answered by the PI; agents can do neither. A decision queued for the PI changes nothing but its other tags and cannot be superseded, relinked, marked stale or given an outcome until the PI answers; after an answer it changes only by a superseding decision.
   - *Bindings.* An agent may edit a paper's title, DOI, URL and tags. When the title, DOI or URL changes, the registered full text becomes unconfirmed, and any file registered for that paper afterwards needs the PI's confirmation.
   - *Hook firing.* RKA's hook trigger runs the PI's hook configuration; only the exact call the RKA tool server makes at the start of a session passes.

The rules read RKA directly, with the gate's own connection, at the moment of the write. They never take a fact from the agent's request that they can read from RKA or from the gate's store.

### When a paper counts as read

A paper is read when all of the following hold. The gate decides this, with one implementation shared by the gate and the command-line tool that reports it.

1. Its full text is registered with the gate. The gate either finds an open copy itself (the PI's reference library, arXiv, OpenAlex, CORE), using the identifiers RKA holds for the paper, or receives the bytes of a file an agent supplies. In both cases the gate computes the hashes and extracts the text itself; the agent's container never supplies a hash or a text the gate relies on.
2. The PI has confirmed that the file is the paper, when the file came from an agent, when an agent changed the paper's identifiers, or when the paper's title does not appear near the start of the text found. The confirmation is a checkpoint in RKA, answered in RKA's web interface.
3. The passages recorded as reading quotes for the paper are all found verbatim in the gate's copy of the text, and at least two distinct ones of at least forty characters lie in the body: outside and after the abstract. The abstract counts as RKA held it when the text was registered and as RKA holds it now, whichever ends later, so editing it can only make the judgment stricter.

A paper whose full text cannot be obtained can be raised to the PI as a `[FULLTEXT ...]` checkpoint; only the PI's answer beginning `WAIVE` lets it pass unread.

## The gate's own store

A SQLite file on a volume only the gate containers mount. It holds what the rules depend on and what the agents must not be able to change:

- for each paper, the registered full text: the file's hash, the extracted text and its hash, where it came from, the RKA source record that holds the file for the PI to open, the abstract at registration, whether the PI's confirmation is needed and which checkpoint asks for it;
- the PI's answers to confirmations, full-text requests and waivers;
- the papers whose identifiers an agent has changed;
- for each queued question, the checkpoint, the provisional decision, the options, the recommendation, the PI's answer and whether the agent has seen it.

The gate writes the store when it registers a full text, queues a question, sees an agent change a paper's identifiers, or sees the PI answer a checkpoint on the PI listener. RKA keeps the PI-visible record: the checkpoints the PI answers and the tags that mirror the verdict on a queued decision. The PI works only in RKA's web interface; the gate records each answer as it passes, once RKA has accepted it.

A deployment that kept these records in RKA before the gate existed imports them once per project through the PI listener. The import is idempotent. It runs only on the PI's request, because it trusts records that an earlier, weaker mechanism protected. Texts are not imported: a paper imported this way counts as read only after its file is registered again, and the same file keeps the PI's earlier confirmation.

## The two listeners and their identities

| Listener | Who | What it may do |
|---|---|---|
| agent, `gate:9712` | every program in the workbench | reads; listed writes, under every rule; the gate's own endpoints for registering full texts, raising requests, queueing questions and reporting status |
| PI, `127.0.0.1:9741` on the host | user `pi`, by password | everything RKA offers, in the PI's name; this is how the PI opens RKA's web interface. The PI's answers update the gate's store. |
| PI, `127.0.0.1:9741` on the host | user `lead`, by a second password | the supervising session on the host: any route except the forbidden ones, never in the PI's name, under the same route rules as agents, and never answering a queued question or a confirmation in the PI's place. It may record the PI's own words as said, marked as transcribed by the lead. |

Passwords are compared in constant time and never reach RKA or the audit log.

## The audit log

Every write on either listener, allowed or refused, including the gate's own endpoints, is one JSON line: the time, the listener, the method, the route template, the decision, the rule, the status RKA or the gate returned, a hash of the body, and on the PI listener the identity. Bodies, headers and passwords are not logged. The log is on a volume only the gate containers mount. It is the record of who wrote what; RKA's own attribution fields are what the caller said.

## What it does not protect

- **Project files.** Agents can change anything in the folders mounted into the workbench. The gate governs RKA only.
- **Reviewer isolation.** A reviewing model run inside the workbench sees and can change the work it reviews.
- **Research judgment.** A write the gate allows can still be wrong. Two verbatim passages show the agent had the full text and copied from its body, not that it understood the paper.
- **The PI's own writes.** The PI may decide on an unread paper; the gate lists such dependencies on request, it does not block them.
- **RKA's own reads.** Reads pass unchecked, on the assumption, checked for the pinned RKA version, that no read route writes.

## Known limits

- **Other services on the host's loopback.** On Docker Desktop a container reaches every port published on the host's loopback through `host.docker.internal` or the network gateway's address. That includes any other RKA instance running unauthenticated on the same machine, which the gate cannot protect. Run no unauthenticated RKA on host ports while the workbench runs, or disable host access for the workbench network. The integration check prints a warning for each such port it finds. The PI listener is also reachable this way; its password is what protects it.
- **Open repositories.** A copy the gate finds itself counts without the PI's confirmation if the paper's title appears near the start of its text. An agent able to publish a document under that title in a repository the gate searches, and to point the paper's identifiers at it before any file is registered, could have it count.
- **Identifiers at creation.** Agents create most literature entries. The gate watches identifier changes, not the identifiers an entry was created with; the title check above is what ties a found file to the entry.
- **Timing.** The gate checks a write against RKA's records at the moment it arrives. Two concurrent writes (for example, a decision and an edit of a journal entry it cites) can each pass a check that the other would have failed. The audit of dependencies on unread literature finds the result afterwards.
- **Indirect effects inside RKA.** RKA propagates some changes itself: staleness flagged on a related record, server-side typing of ingested documents, evidence references inside decision options. The gate checks the request, not every effect RKA derives from it.
- **The text extractors.** The gate runs a PDF text extractor on files agents supply, in a child process with time and memory limits, as an unprivileged user. A flaw in the extractor that allowed code execution would run inside the gate, which can write to RKA.
- **Defaults RKA fills in.** A few routes record the web interface as the actor when the request names none; the tool server omits it, so the gate does not require it. The audit log records the true origin of those writes.
- **The route table.** A rule written wrong stops normal work or lets through what it should not. Each rule has a test that sends real HTTP requests to a gate, and the audit log shows what happened after the fact.
