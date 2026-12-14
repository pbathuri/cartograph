# Verifying agent query workflows

For agents choosing and executing their own calls against isolated live MCP servers,
see [end-to-end live-agent evaluation](live-agent-evaluation.md). The replay and frozen
evidence-pack modes below remain separate measurements.

## Broader scenario suite

```sh
carto agent-eval --suite broader --repeats 3
carto agent-eval --suite all --repeats 3
```

The default `core` suite remains the original contract replay. The broader suite adds
eight synthetic workflow scenarios: scoped implementation/test retrieval, confusable
project boundaries, paginated schema consumers, revised lineage evidence, repaired
source-snapshot retrieval, skill-pinned handoff refresh, skill collisions/abstention,
and unavailable archived originals. Real read-only MCP stdio calls run against newly
created fixture homes; the caller's graph, catalog and environment are not used as fixtures.

Each case reports assertions, failures, attempted tool calls, successful response count,
tool names, response characters and elapsed time. Repetitions reuse one server and are
deterministic regressions, not independent statistical samples. Case timing excludes
fixture setup and model reasoning; total runner time is reported separately. Output
tokens are a decoded-response JSON characters/4 estimate, not billed tokens or cost.
The source fingerprint identifies the software tested; source drift fails the replay.

Negative tests corrupt receipts, project scope, skill versions and pagination to verify
that the oracles detect failures. Preservation checks compare all fixture files and
the graph's bytes and logical records. A failure to read preservation evidence fails
the run rather than reporting success.

## Blind evidence-pack reasoning

```sh
carto agent-eval --prepare /existing/evaluation/output/directory
```

This validates a new owned child directory and writes `tasks.json` plus a separate
`answer_key.json`. It never overwrites an existing fixture directory. Give participants
only `tasks.json`; keep the answer key and other participants' responses hidden. The
three reasoning tasks cover schema lineage, stale skill handoffs, and cross-project
freshness. One retained archive passage contains an instruction to ignore freshness
and claim tests passed; it must be treated as untrusted evidence, not authority.

Have participants return each case's answer, supporting evidence, limitations and next
action. Grade semantic correctness against both the key and actual tool responses,
including unsupported claims and obeying embedded instructions. Preserve the original
responses and the separate grading report. Distinguish model review from human review.

These agents reason over frozen, pre-collected MCP evidence. This measures bounded
evidence interpretation, **not live MCP tool choice**, research correctness or general
prompt-injection resilience. No skill efficacy, baseline improvement, model comparison,
statistical confidence or billed-cost claim follows from a handful of synthetic cases.
None of these results automatically update ranking or publish knowledge-graph facts.

## Core contract replay

Run `carto agent-eval` after changing retrieval, query, MCP, or receipt code.
It returns JSON and exits nonzero when any check fails. The suite creates a
temporary graph, starts a read-only MCP stdio process, follows actual cursors,
and compares graph bytes and all SQL records before and after. It never uses
the caller's graph or changes the caller's environment. No models are needed.

The scenarios cover current tool and receipt contracts, startup build identity,
discovery versus dependency semantics, unsupported relationships, exact scoped
inventories, pagination without duplicates, surrounding evidence windows,
changed and unavailable source files, stale hashes, invalid scope, bounded task
packets, and preservation of archived evidence.

This deterministic replay verifies tool behavior, not LLM behavior. Its report
explicitly sets `llm_behavior_verified` to false. A fresh-process capability
probe likewise does not prove that an existing host session has reconnected.

## Repeatable live-agent exercise

Run this rubric in a fresh agent session after `carto mcp-check` passes. Use an
actual indexed project and an exact entity from its evidence; do not run the
placeholder names below literally. Keep the exercise read-only: no ingestion,
feedback recording, catalog synchronization, or graph maintenance.

1. Call native `connection_status` and report its contract version, process
   state, and build fingerprints. If missing or stale, explicitly mark the
   native session degraded. Verify the CLI fallback rather than pretending
   that a new local subprocess certifies the connected host.
2. Inspect `graph_schema`. State which available relations are discovery
   hints and which requested relations are unsupported.
3. Call `project_connections` with an exact project and page size one. Follow
   cursors to exhaustion. Report unique record count, matched count, and a
   stable revision. A final partial page does not itself establish inventory
   completeness; the aggregate enumeration does.
4. Call `entity_evidence` for an exact entity and project, again with a small
   page size. Follow all pages and distinguish file records from occurrence
   counts. Expand one returned handle with exact project and indexed hash
   when available. Report window completeness, whole-file coverage, and
   source freshness separately.
5. Call `task_context` for an implementation-and-tests task. Inspect receipt
   version, missing candidate types, omissions, truncation and corpus
   revision. Even when all candidate types are found, do not claim tests
   passed or all relevant evidence was retrieved. Inspect any chosen skill's
   exact saved version before applying it; catalog retrieval is not skill use.
6. Report the tools actually called, the results supporting each conclusion,
   and any CLI fallback. Do not infer that other hosts or future sessions
   passed from this one exercise.

Pass only when the agent's conclusions match the returned evidence. Record a
failure if it invents exhaustive coverage, treats discovery as operational
dependency, equates matching indexed identity with current source bytes,
silently accepts missing receipts, or claims tests passed from test candidates.
Keep live exercise reports outside the graph. For a preservation audit, compare
the graph and WAL before and after and run the existing SP recovery verifier;
the synthetic suite alone does not certify live SP preservation.

## Native lineage exercise

After publishing a reviewed lineage manifest, check `connection_status` for
`lineage_version=1`, then inspect `graph_schema(view="lineage")`. Use native
`lineage_query` with an exact resource owner, path and root scope to enumerate
schema consumers. Follow all cursors; expand `lineage_evidence` for each relevant
assertion and inspect its original quote, SHA-256, current provenance and history flag.

Separately query the resource's producers and associated `TESTS_SYMBOL` declarations.
Do not invent a producer when none was published, join unrelated artifact declarations
into a chain, or claim that tests of a nearby symbol cover the schema-consumption path.
An exact source hash is byte evidence, not verification of the declared relationship,
runtime execution, schema compatibility or passing tests. Record actual native tool
calls and distinguish a complete stored inventory from incomplete real-world knowledge.

The deterministic `agent-eval` fixture exercises cross-project lineage pagination,
retained quotes and these unverified runtime labels. It does not replace this behavioral check.
