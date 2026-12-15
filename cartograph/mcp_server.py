"""Cartograph MCP server — plug your graph into any MCP client (Claude Code, Cursor, Codex, Windsurf, ...).
Stdio JSON-RPC; speaks the standard `initialize` / `tools/list` / `tools/call` methods.

Retrieval tools only read your graph. Tools that write local state (persona feedback, memories) say so
in their MCP `annotations` (readOnlyHint=false); `carto mcp-server --read-only` hides them entirely.

Register (Claude Code / Cursor `mcp.json`):
    { "mcpServers": { "cartograph": { "command": "carto", "args": ["mcp-server"], "type": "stdio" } } }
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from typing import Any

from .config import db_path, load_config
from .storage import Store
from .capabilities import connection_status, source_fingerprint

# Capture once: a long-lived connection must not present edited disk sources as its loaded build.
_STARTUP_BUILD = source_fingerprint()
_CATALOG_REFRESH = {"state": "not_started", "local_only": True}

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_STR = {"type": "string"}
_INT = {"type": "integer"}
_STRS = {"type": "array", "items": {"type": "string"}}


def _obj(props: dict, required: tuple[str, ...] = ()) -> dict:
    schema: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return schema


def _d(schema: dict, description: str, **extra) -> dict:
    return {**schema, "description": description, **extra}


TOOLS = [
    {"name": "library_search", "description": "Find existing indexed files using literal, keyword and vector search, optional bounded local LLM query expansion/reranking, and stored project connections. Local inference/cache only; never moves files or writes graph records. Assistant suggestions and shared references are not dependencies or verified freshness.",
     "schema": _obj({"query": _STR, "semantic": {"type": "boolean"}, "local_assistant": {"type": "boolean"},
                     "file_type": _d(_STR, "File kind, e.g. pdf for PDFs only.", enum=["all", "pdf", "word", "presentations", "spreadsheets", "images", "code", "text"]),
                     "limit": _d(_INT, "Maximum ranked files.", minimum=1, maximum=100)}, ("query",))},
    {"name": "library_files", "description": "Browse indexed source filenames by project, filename or format. Excluded and hidden sources are omitted. No file contents or writes. Use task_context for cited evidence.",
     "schema": _obj({"project_id": _INT, "query": _STR, "extension": _STR, "offset": _INT, "limit": _INT})},
    {"name": "library_context", "description": "Build portable cited context for a task from allowed sources. No upload, no automatic activation of document instructions. Exclusion controls apply; old chat history is not erased.",
     "schema": _obj({"query": _STR, "project": _STR}, ("query",))},
    {"name": "skill_evaluate", "writes": True,
     "description": "Regrade a recognized fixed paired workflow suite and append utility evidence. Never accepts caller scores or verified flags. Mechanical replay results do not authenticate actors or establish general efficacy.",
     "schema": _obj({"root": _d(_STR, "Existing absolute prepared benchmark directory."),
                     "request_id": _d(_STR, "Idempotency key.")}, ("root", "request_id"))},
    {"name": "skill_effectiveness", "description": "Read stored paired-workflow evidence summaries. No writes; recommendations regrade retained artifacts before bounded influence.",
     "schema": _obj({})},
    {"name": "workflow_health", "description": "Read bounded counts of explicitly tracked tasks, unresolved skill lifecycles and catalog refresh status. No writes, efficacy score or inference about untracked agents.",
     "schema": _obj({"limit": _d(_INT, "Latest tasks to summarize (1..100, default 50).", minimum=1, maximum=100)})},
    {"name": "task_begin", "writes": True,
     "description": "Start a real task: refresh local skills, retrieve scoped context, and append a task record. Recommendations never imply skill application. Returns task_id for linking exact skill runs and explicit completion.",
     "schema": _obj({"goal": _d(_STR, "Actual task goal; use the same goal for linked skill_begin runs."),
                     "workspace": _d(_STR, "Existing absolute artifact workspace."), "request_id": _d(_STR, "Idempotency key."),
                     "cwd": _d(_STR, "Indexed working directory; defaults to workspace."), "project": _d(_STR, "Exact indexed project, overrides cwd."),
                     "max_tokens": _d(_INT, "Scoped context budget (500..12000).", minimum=500, maximum=12000),
                     "required_evidence": _d({"type": "array", "maxItems": 3, "uniqueItems": True, "items": {"type": "string", "enum": ["source", "implementation", "tests"]}},
                                              "Required candidate types; omissions remain explicit, not assumed satisfied.")},
                    ("goal", "workspace", "request_id"))},
    {"name": "task_link_skill", "writes": True,
     "description": "Link an exact-version skill_begin run to a task with matching goal/workspace. Records selection, not application or success.",
     "schema": _obj({"task_id": _d(_STR, "Task from task_begin."), "run_id": _d(_STR, "Skill run created after this task began."),
                     "reason": _d(_STR, "Applicability or conflict-resolution rationale."), "request_id": _d(_STR, "Idempotency key.")},
                    ("task_id", "run_id", "reason", "request_id"))},
    {"name": "task_finish", "writes": True,
     "description": "Append an explicit task outcome with artifact hashes. Success requires evidence and succeeded linked skill runs; no skills requires a reason. Failure/abandonment retains unresolved runs. Reports are agent-reported.",
     "schema": _obj({"task_id": _d(_STR, "Task from task_begin."), "outcome": _d({"type": "string", "enum": ["succeeded", "failed", "abandoned"]}, "Reported outcome."),
                     "summary": _d(_STR, "Concrete work and observed result."), "request_id": _d(_STR, "Idempotency key."),
                     "evidence": _d(_STRS, "Up to five relative files inside the task workspace."),
                     "no_skill_reason": _d(_STR, "Required only when no skill run is linked; explain abstention or unavailability.")},
                    ("task_id", "outcome", "summary", "request_id"))},
    {"name": "task_read", "description": "Read immutable task context and linked skill lifecycle states; open tasks remain explicitly incomplete.",
     "schema": _obj({"task_id": _d(_STR, "Task ID.")}, ("task_id",))},
    {"name": "task_runs", "description": "List bounded real-task records and count open tasks. Agent-reported outcomes do not establish efficacy.",
     "schema": _obj({"limit": _d(_INT, "Page size 1..50.", minimum=1, maximum=50), "offset": _d(_INT, "Offset.", minimum=0)})},
    {"name": "handoff_create", "writes": True,
     "description": "Capture an immutable, revision-bound agent handoff from internally retrieved scoped evidence "
                    "and exact current skill versions. Writes only its sidecar; summary and test reports are agent-reported.",
     "schema": _obj({"project": _d(_STR, "Exact indexed project."), "goal": _d(_STR, "Task to resume."),
                     "summary": _d(_STR, "Work completed and next actions, not verified truth."),
                     "request_id": _d(_STR, "Idempotency key."),
                     "open_questions": _d(_STRS, "Unresolved questions."),
                     "test_results": _d(_STRS, "Reported test results; not independently verified."),
                     "lineage_ids": _d({"type": "array", "items": {"type": "integer", "minimum": 1}},
                                        "Up to twenty scoped lineage assertions to retain and revalidate."),
                     "skills": _d({"type": "array", "items": _obj({"skill_id": _STR, "version": _STR},
                                      ("skill_id", "version"))}, "Exact skill IDs and SHA-256 versions to pin."),
                     "max_tokens": _d(_INT, "Captured task packet budget (default 4000).", minimum=500, maximum=12000)},
                    ("project", "goal", "summary", "request_id"))},
    {"name": "handoff_read", "description": "Read original handoff evidence and pinned instructions; does not certify freshness.",
     "schema": _obj({"handoff_id": _d(_STR, "Saved handoff ID.")}, ("handoff_id",))},
    {"name": "handoff_resume", "description": "Revalidate saved revisions, exact evidence and skill versions before resuming. "
                    "needs_refresh blocks trusting stale context; ready applies only to selected evidence, not exhaustive task proof.",
     "schema": _obj({"handoff_id": _d(_STR, "Saved handoff ID.")}, ("handoff_id",))},
    {"name": "alias_resolve", "description": "Resolve explicit reversible project/entity aliases without merging original IDs. "
                    "A declared alias is not independently verified identity.",
     "schema": _obj({"kind": _d(_STR, "project or existing entity kind."), "name": _d(_STR, "Exact stored name.")}, ("kind", "name"))},
    {"name": "alias_list", "description": "List explicit alias associations or their history; read-only.",
     "schema": _obj({"kind": _d(_STR, "Optional kind."), "limit": _d(_INT, "Page size.", minimum=1, maximum=100),
                     "offset": _d(_INT, "Offset.", minimum=0), "history": _d({"type": "boolean"}, "Include retired events.")})},
    {"name": "skill_assess", "writes": True,
     "description": "Record a separate reviewer-reported assessment pinned to original skill outcome and artifact hashes. "
                    "Does not authenticate reviewer independence, execute tests, alter the outcome, or train ranking.",
     "schema": _obj({"run_id": _STR, "verdict": _d(_STR, "Assessment verdict.", enum=["pass", "fail", "inconclusive"]),
                     "reviewer": _STR, "reason": _STR, "request_id": _STR, "evidence": _STRS,
                     "criteria": {"type": "array", "items": _obj({"name": _STR,
                         "result": _d(_STR, "Criterion result.", enum=["pass", "fail", "unknown"]),
                         "explanation": _STR}, ("name", "result", "explanation"))}},
                    ("run_id", "verdict", "reviewer", "reason", "request_id", "evidence", "criteria"))},
    {"name": "skill_assessments", "description": "Read reviewer-reported assessments, separate from original skill outcomes.",
     "schema": _obj({"run_id": _STR, "limit": _d(_INT, "Maximum assessments.", minimum=1, maximum=100)}, ("run_id",))},
    {"name": "skill_begin", "writes": True,
     "description": "Begin explicitly tracked skill use: pins an exact current version and returns its full "
                    "instructions. Writes only the separate outcome journal. Delivery is not application or success.",
     "schema": _obj({"goal": _d(_STR, "Task goal."), "skill_id": _d(_STR, "Exact catalog skill ID."),
                     "version": _d(_STR, "Exact saved SHA-256 version, matching current source."),
                     "workspace": _d(_STR, "Existing absolute task workspace; evidence stays within it."),
                     "reason": _d(_STR, "Why this skill is applicable, including any conflict resolution."),
                     "request_id": _d(_STR, "Unique idempotency key; repeat the same request safely.")},
                    ("goal", "skill_id", "version", "workspace", "reason", "request_id"))},
    {"name": "skill_record", "writes": True,
     "description": "Append an application or outcome report to a pinned skill run. Outcome is agent-reported; "
                    "artifact hashes do not prove execution or success. Never runs commands or edits graph/source files.",
     "schema": _obj({"run_id": _d(_STR, "Run returned by skill_begin."),
                     "stage": _d(_STR, "applied, then outcome.", enum=["applied", "outcome"]),
                     "summary": _d(_STR, "Concrete actions taken or outcome, not a generic success assertion."),
                     "request_id": _d(_STR, "Idempotency key unique within this run."),
                     "evidence": _d(_STRS, "Up to five relative artifact paths under the run workspace."),
                     "outcome": _d(_STR, "For outcome stage only.", enum=["succeeded", "failed", "abandoned"])},
                    ("run_id", "stage", "summary", "request_id"))},
    {"name": "skill_run",
     "description": "Read a pinned skill run and its reported application/outcome evidence; no writes.",
     "schema": _obj({"run_id": _d(_STR, "Exact run ID.")}, ("run_id",))},
    {"name": "skill_runs",
     "description": "List recorded skill runs and agent-reported outcome counts. Not verified efficacy or ranking feedback.",
     "schema": _obj({"skill_id": _d(_STR, "Optional exact skill ID."),
                     "limit": _d(_INT, "Page size (default 20).", minimum=1, maximum=50),
                     "offset": _d(_INT, "Offset (default 0).", minimum=0)})},
    {"name": "lineage_query",
     "description": "Query source-backed declarations of artifact producers, schema consumers and test-symbol "
                    "associations. Exact project scope and revision-bound pagination; never proof of runtime "
                    "execution, schema compatibility, passing tests or exhaustive extraction.",
     "schema": _obj({"project": _d(_STR, "Exact indexed project name."),
                     "relations": _d(_STRS, "PRODUCES_ARTIFACT | CONSUMES_SCHEMA | TESTS_SYMBOL."),
                     "direction": _d(_STR, "Scope source/target projects (default both).", enum=["both", "incoming", "outgoing"]),
                     "resource_project": _d(_STR, "Exact owning project of resource; requires resource_path."),
                     "resource_path": _d(_STR, "Exact project-relative resource path; requires resource_project."),
                     "resource_scope": _d(_STR, "Resource root scope (default project).", enum=["project", "repository"]),
                     "include_history": _d({"type": "boolean"}, "Include superseded declaration revisions (default false)."),
                     "limit": _d(_INT, "Maximum records (default 20).", minimum=1, maximum=100),
                     "cursor": _d(_STR, "Continuation cursor from this same scoped query."),
                     "max_tokens": _d(_INT, "Whole JSON chars/4 budget (default 4000).", minimum=500, maximum=50000)}, ("project",))},
    {"name": "lineage_evidence",
     "description": "Read immutable source excerpts and current provenance observations for a declared lineage "
                    "assertion. Historical IDs stay readable; source-byte verification is not statement or runtime verification.",
     "schema": _obj({"assertion_id": _d(_INT, "ID from lineage_query.", minimum=1),
                     "project": _d(_STR, "Exact source or target indexed project."),
                     "max_tokens": _d(_INT, "Whole JSON chars/4 budget (default 4000).", minimum=500, maximum=50000)},
                    ("assertion_id", "project"))},
    {"name": "expand_source_snapshot",
     "description": "Expand an immutable repaired local source snapshot returned by task_context. "
                    "Separate from graph chunk IDs; reports current source freshness and unindexed semantics. "
                    "Historical snapshots stay accessible. This tool never repairs or writes sources.",
     "schema": _obj({"snapshot_id": _d(_INT, "Source snapshot ID, not a graph chunk ID.", minimum=1),
                     "project": _d(_STR, "Exact indexed project name."),
                     "ordinal": _d(_INT, "Chunk ordinal within this snapshot (default 0).", minimum=0),
                     "before": _d(_INT, "Previous chunks (default 1).", minimum=0, maximum=5),
                     "after": _d(_INT, "Following chunks (default 1).", minimum=0, maximum=5),
                     "max_tokens": _d(_INT, "Whole JSON chars/4 budget (default 2000).", minimum=500, maximum=20000),
                     "expected_source_hash": _d(_STR, "Expected SHA-1 of this immutable snapshot.")},
                    ("snapshot_id", "project"))},
    {"name": "connection_status",
     "description": "Check this server's contract version, startup build and source drift before a task. "
                    "No graph access. Also inspect task_context completeness; tool discovery alone is insufficient.",
     "schema": _obj({})},
    {"name": "graph_schema",
     "description": "Describe the conceptual graph schema and allowed query relations. Separates discovery "
                    "from recorded dependencies and explicit lineage declarations; runtime proof remains unavailable.",
     "schema": _obj({"view": _d(_STR, "Schema view (default all).", enum=["all", "discovery", "evidence", "lineage", "future"])})},
    {"name": "project_connections",
     "description": "Query exact stored project connections with relation/direction filters, scoped counts and "
                    "revision-bound pagination. Discovery links are not proof of operational dependency.",
     "schema": _obj({"project": _d(_STR, "Exact indexed project name."),
                     "relations": _d(_STRS, "Allowed discovery relation types; see graph_schema."),
                     "direction": _d(_STR, "Stored edge direction (default both).", enum=["both", "incoming", "outgoing"]),
                     "limit": _d(_INT, "Maximum records (default 20).", minimum=1, maximum=100),
                     "cursor": _d(_STR, "Continuation cursor from the same query and corpus revision."),
                     "max_tokens": _d(_INT, "Whole JSON characters/4 budget (default 2000).", minimum=500, maximum=50000)},
                    ("project",))},
    {"name": "entity_evidence",
     "description": "Query exact canonical entity usage with per-file provenance, counts and pagination. "
                    "Supports project-scoped or deliberate global inventories; no substring guessing.",
     "schema": _obj({"entity_kind": _d(_STR, "Entity kind.", enum=["package", "paper", "repo", "model", "dataset", "person", "topic"]),
                     "entity_name": _d(_STR, "Exact canonical name, e.g. pypi/numpy."),
                     "project": _d(_STR, "Optional exact indexed project name."),
                     "relations": _d(_STRS, "Allowed entity relation types; see graph_schema."),
                     "limit": _d(_INT, "Maximum records (default 20).", minimum=1, maximum=100),
                     "cursor": _d(_STR, "Continuation cursor from the same query and corpus revision."),
                     "max_tokens": _d(_INT, "Whole JSON characters/4 budget (default 2000).", minimum=500, maximum=50000)},
                    ("entity_kind", "entity_name"))},
    {"name": "expand_evidence",
     "description": "Read adjacent indexed chunks around an evidence handle within one exact project/file. "
                    "Preserves citations and the anchor; reports omissions, truncation and source freshness.",
     "schema": _obj({"chunk_id": _d(_INT, "Anchor chunk ID.", minimum=1),
                     "project": _d(_STR, "Exact indexed project name."),
                     "before": _d(_INT, "Previous chunks (default 1).", minimum=0, maximum=5),
                     "after": _d(_INT, "Following chunks (default 1).", minimum=0, maximum=5),
                     "expected_file_hash": _d(_STR, "Stored file hash from the evidence handle, to reject stale IDs."),
                     "max_tokens": _d(_INT, "Whole JSON characters/4 budget (default 2000).", minimum=500, maximum=20000)},
                    ("chunk_id", "project"))},
    {"name": "skill_search",
     "description": "Find versioned skill candidates by task. Returns metadata and content hashes only; "
                    "does not activate instructions or execute scripts. Inspect selected versions with skill_read.",
     "schema": _obj({"query": _d(_STR, "Task or capability to find."),
                     "limit": _d(_INT, "Maximum candidates (default 5).", minimum=1, maximum=20),
                     "max_tokens": _d(_INT, "Whole JSON budget, characters/4 estimate (default 1000).",
                                      minimum=200, maximum=50000)}, ("query",))},
    {"name": "skill_read",
     "description": "Read a saved skill version with its provenance and source freshness. Full instructions "
                    "are returned for inspection, not automatically activated. Tool declarations grant no permission.",
     "schema": _obj({"skill_id": _d(_STR, "Canonical skill ID from skill_search."),
                     "version": _d(_STR, "Optional exact content hash; defaults to latest saved version.")},
                    ("skill_id",))},
    {"name": "skill_catalog_status",
     "description": "Inspect the separate versioned skill catalog, collisions, and history without changing the graph.",
     "schema": _obj({})},
    {"name": "task_context",
     "description": "Start a development task here: cited evidence and decisions scoped to an indexed project, "
                    "semantic coverage, and explicit handles for connected projects. Read-only; unknown projects "
                    "fail rather than silently searching globally. Budget covers the complete JSON (chars/4 estimate).",
     "schema": _obj({"goal": _d(_STR, "Current task."),
                     "cwd": _d(_STR, "Working directory; resolves the deepest indexed project."),
                     "project": _d(_STR, "Exact indexed project name; overrides cwd."),
                     "max_tokens": _d(_INT, "Whole JSON budget estimated as characters/4 (default 2000).",
                                      minimum=200, maximum=50000),
                     "top_k": _d(_INT, "Maximum local snippets (default 8).", minimum=1, maximum=50),
                     "required_evidence": _d({"type": "array", "items": {"type": "string", "enum": ["source", "implementation", "tests"]}},
                                             "Optional required candidate types; missing types are reported, not assumed satisfied.")}, ("goal",))},
    {"name": "coverage_report",
     "description": "Read-only reconciliation of corpus chunk IDs with the serving semantic index. Reports "
                    "missing and orphaned IDs; legacy content freshness remains explicitly unverified.",
     "schema": _obj({"project": _d(_STR, "Optional exact indexed project name.")})},
    {"name": "retrieve_context",
     "description": "BEST retrieval for injecting context: hybrid (semantic + keyword) over the user's whole "
                    "graph — code, notes, PDFs, Office docs. Every snippet has a `cite` (file:L40-88, paper.pdf "
                    "p.12). Set mode=mix with max_tokens for one budgeted bundle of relevant memories, entity "
                    "facts and snippets.",
     "schema": _obj({"query": _d(_STR, "What to find."),
                     "top_k": _d(_INT, "How many snippets (default 8).", minimum=1, maximum=50),
                     "mode": _d(_STR, "chunks (default): snippets. mix: memories + entity facts + snippets. "
                                      "graph: entity facts. memory: agent memories. projects: ranked projects.",
                                enum=["chunks", "mix", "graph", "memory", "projects"]),
                     "max_tokens": _d(_INT, "Evidence-payload characters/4 estimate; excludes envelope metadata. task_context budgets the full JSON.",
                                      minimum=200, maximum=50000),
                     "cwd": _d(_STR, "Working directory, scopes documents, facts and memories to its project."),
                     "project": _d(_STR, "Exact indexed project name; overrides cwd."),
                     "scope": _d(_STR, "auto scopes known projects; project requires a match; global searches all.",
                                 enum=["auto", "project", "global"])}, ("query",))},
    {"name": "relevant_projects",
     "description": "Which of your projects/repos are most relevant to a query (hybrid ranked).",
     "schema": _obj({"query": _d(_STR, "What the task is about."),
                     "top_k": _d(_INT, "How many projects (default 8).", minimum=1, maximum=50)}, ("query",))},
    {"name": "elevate_task",
     "description": "One-shot top-of-field briefing for a build task: elite bar, reference repos, the "
                    "frontier playbook (process), adjoining-field moves, and your most relevant existing repos.",
     "schema": _obj({"task": _d(_STR, "The build task."),
                     "project_path": _d(_STR, "Optional path of the project being built.")}, ("task",))},
    {"name": "frontier_status",
     "description": "Coverage of each field's top-tier reference repos in your graph + the prioritized "
                    "acquisition backlog.",
     "schema": _obj({"top": _d(_INT, "How many fields to report (default 8).", minimum=1, maximum=50)})},
    {"name": "personalize",
     "description": "THE personalization hook — call FIRST on any user prompt. Returns a steering brief "
                    "(the user's persona/field focus, output guidance, the compass constellation of "
                    "ambitions, ventures, inquiries, sparks, and sorties, and persona-ranked snippets) "
                    "to prepend so your answer fits this specific user. They hold many directions at "
                    "once; do not collapse them onto one project. Adapts as feedback accrues.",
     "schema": _obj({"prompt": _d(_STR, "The user's request."),
                     "top_k": _d(_INT, "How many snippets (default 6).", minimum=1, maximum=50),
                     "max_chars": _d(_INT, "Context budget in characters (0 = unlimited).", minimum=0)},
                    ("prompt",))},
    {"name": "constellation",
     "description": "The user's compass: slow ambitions, warm ventures and inquiries, new sparks, "
                    "temporary sorties and their residue, threads they returned to, and resting work "
                    "that is memory rather than a to-do. Pass a prompt to mark which threads it touches, "
                    "including quiet ones. Built by `carto compass --sync` from AutoLog.",
     "schema": _obj({"prompt": _d(_STR, "Optional prompt to mark which threads it touches.")})},
    {"name": "record_use", "writes": True,
     "description": "Close the learning loop: after answering, report which projects actually helped "
                    "(and which didn't) so the persona adapts to what the user responds to. Call when you "
                    "used Cartograph context in a useful answer. Writes local persona feedback.",
     "schema": _obj({"query": _d(_STR, "The query the feedback is about."),
                     "helped": _d(_STRS, "Project names that helped."),
                     "not_helpful": _d(_STRS, "Project names that did not help.")}, ("helped",))},
    {"name": "frontier_hints",
     "description": "Reasoning hints for the task at hand: the textbook method for its technical area "
                    "(CUDA, time series, MD, signals, sparse, HPC, quant, ML), one worth-trying tangent with "
                    "when-to-try, frontier papers/repos the scout pulled for the user's active topics, and "
                    "related projects from the user's graph. Use when planning an implementation.",
     "schema": _obj({"prompt": _d(_STR, "The task or question.")}, ("prompt",))},
    {"name": "entities",
     "description": "Facts read deterministically from the user's files, each with evidence (a citable "
                    "chunk), extractor, confidence and first/last seen: dependencies, imports, cited papers "
                    "(DOI/arXiv), GitHub repos, Hugging Face models/datasets. Give `find` to see which "
                    "projects use/cite something (e.g. 'pydantic', '1706.03762'); give `project` to list "
                    "what one project depends on and which projects it shares entities with.",
     "schema": _obj({"find": _d(_STR, "Entity name or fragment to look up across projects."),
                     "project": _d(_STR, "Project name to describe."),
                     "kind": _d(_STR, "Restrict to one kind.", enum=["package", "paper", "repo", "model", "dataset"]),
                     "limit": _d(_INT, "Max facts (default 20).", minimum=1, maximum=200)})},
    {"name": "brief",
     "description": "Session-start memory digest for the project being worked on: its active decisions, "
                    "rejected approaches (don't retry them), preferences, open todos, recent sessions, and "
                    "memories whose anchored files changed. Call at the start of a task. Bounded by max_chars.",
     "schema": _obj({"cwd": _d(_STR, "The working directory (picks the project)."),
                     "project": _d(_STR, "Project name, if known."),
                     "max_chars": _d(_INT, "Character budget (default 2000).", minimum=200, maximum=20000)})},
    {"name": "recall",
     "description": "Search the user's shared agent memory (decisions, rejected approaches, preferences, facts, "
                    "todos, session logs). Active memories only unless history=true; each result says if it "
                    "may be stale because a file it depends on changed.",
     "schema": _obj({"query": _d(_STR, "Keywords (empty = newest)."),
                     "project": _d(_STR, "Project name."), "cwd": _d(_STR, "Working directory (picks the project)."),
                     "kinds": _d(_STRS, "Restrict to kinds: decision, rejected, preference, fact, todo, note, session."),
                     "history": _d({"type": "boolean"}, "Include superseded memories."),
                     "limit": _d(_INT, "Max results (default 10).", minimum=1, maximum=100),
                     "max_chars": _d(_INT, "Cap on total text returned (0 = none).", minimum=0)})},
    {"name": "remember", "writes": True,
     "description": "Save something every future session (in any client) should know: a decision and why, an "
                    "approach that was tried and rejected, a user preference, a fact, a todo. Anchor it to the "
                    "files it depends on so it's flagged stale when they change. Returns similar existing "
                    "memories; supersede them if this one replaces them.",
     "schema": _obj({"text": _d(_STR, "The memory, self-contained (include the why)."),
                     "kind": _d(_STR, "Memory kind.", enum=["decision", "rejected", "preference", "fact", "todo", "note"]),
                     "project": _d(_STR, "Project name."), "cwd": _d(_STR, "Working directory (picks the project)."),
                     "anchors": _d(_STRS, "File paths this memory depends on."),
                     "supersedes": _d({"type": "array", "items": {"type": "integer"}}, "Memory ids this replaces."),
                     "source": _d(_STR, "Client name, e.g. claude-code, cursor.")}, ("text",))},
    {"name": "supersede", "writes": True,
     "description": "Mark a memory as no longer true (kept as history with its validity interval), optionally "
                    "pointing at the memory that replaces it.",
     "schema": _obj({"id": _d(_INT, "Memory to close."), "by": _d(_INT, "Replacement memory id."),
                     "reason": _d(_STR, "Why it no longer holds.")}, ("id",))},
    {"name": "graph_stats",
     "description": "Counts in your graph (projects/files/chunks/edges/entities) and the semantic index state.",
     "schema": _obj({})},
]
_BY_NAME = {t["name"]: t for t in TOOLS}
_VALID = set(_BY_NAME)


def _annotations(t: dict) -> dict:
    writes = bool(t.get("writes"))
    return {"title": t["name"].replace("_", " "), "readOnlyHint": not writes, "destructiveHint": False,
            "idempotentHint": not writes, "openWorldHint": False}


def read_only() -> bool:
    return os.environ.get("CARTOGRAPH_MCP_READ_ONLY", "").strip().lower() in ("1", "true", "yes")


def tool_list() -> list[dict]:
    ro = read_only()
    return [{"name": t["name"], "description": t["description"], "inputSchema": t["schema"],
             "annotations": _annotations(t)} for t in TOOLS if not (ro and t.get("writes"))]


def _resp(req_id: Any, result: Any = None, error: str | None = None, code: int = -32000) -> str:
    body: dict = {"jsonrpc": "2.0", "id": req_id}
    if error:
        body["error"] = {"code": code, "message": error}
    else:
        body["result"] = result
    return json.dumps(body)


def _names(v) -> list[str]:
    """Accept a list, a JSON-array string or a comma-separated string (lenient clients send all three)."""
    if v is None:
        return []
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("["):
            try:
                v = json.loads(s)
            except json.JSONDecodeError:
                v = s.strip("[]").split(",")
        else:
            v = s.split(",")
    return [str(x).strip().strip('"') for x in v if str(x).strip()]


def _negotiate(requested: Any) -> str:
    return requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]


def _handle(req: dict) -> str | None:
    method = req.get("method")
    params = req.get("params") or {}
    rid = req.get("id")

    if method == "initialize":
        from . import __version__
        return _resp(rid, {"protocolVersion": _negotiate(params.get("protocolVersion")),
                           "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": "cartograph", "version": __version__},
                           "instructions": "For a supplied handoff call handoff_resume and reconcile needs_refresh "
                                           "before relying on saved context. Before scoped tasks call connection_status. If stale, reconnect only "
                                           "Cartograph. For substantive writable tasks use task_begin and its context receipt, link exact skill runs with task_link_skill, "
                                           "then task_finish honestly. Read-only tasks use task_context. Require a completeness receipt; "
                                           "bounded candidates never establish exhaustive evidence or passing tests."})
    if isinstance(method, str) and method.startswith("notifications/"):
        return None                                       # JSON-RPC notifications get no response
    if method == "ping":
        return _resp(rid, {})
    if method == "tools/list":
        return _resp(rid, {"tools": tool_list()})
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments", {}) or {}
        if name not in _VALID:
            return _resp(rid, error=f"unknown tool: {name}", code=-32602)
        if read_only() and _BY_NAME[name].get("writes"):
            return _resp(rid, error=f"{name} writes local state; this server runs read-only", code=-32602)
        obj = json.loads(_dispatch(rid, name, args))
        if "error" in obj:                                # tool failures are results, not protocol errors
            return _resp(rid, {"content": [{"type": "text", "text": obj["error"].get("message", "tool error")}],
                               "isError": True})
        return _resp(rid, {"content": [{"type": "text", "text": json.dumps(obj.get("result"))}]})
    if method in _VALID:  # allow bare method calls too
        return _dispatch(rid, method, params)
    return _resp(rid, error=f"unknown method: {method}", code=-32601)


def _dispatch(rid: Any, name: str, args: dict) -> str:
    """Run a tool. A long-lived server can outlive a `git pull`/reinstall of Cartograph; if an import
    then fails on stale finder caches, invalidate them and retry once instead of failing forever."""
    if read_only() and _BY_NAME.get(name, {}).get("writes"):
        return _resp(rid, error=f"{name} writes local state; this server runs read-only", code=-32602)
    if name in {"library_search", "library_files", "library_context", "skill_begin", "skill_record", "skill_run", "skill_runs", "skill_assess", "skill_assessments",
                "handoff_create", "handoff_read", "handoff_resume", "alias_resolve", "alias_list",
                "task_begin", "task_link_skill", "task_finish", "task_read", "task_runs", "workflow_health",
                "skill_evaluate", "skill_effectiveness"}:
        schema = _BY_NAME[name]["schema"]
        if not isinstance(args, dict) or set(args) - set(schema["properties"]):
            return _resp(rid, error=f"{name}: unknown arguments; use the advertised input schema", code=-32602)
        if set(schema.get("required", [])) - set(args):
            return _resp(rid, error=f"{name}: missing required arguments", code=-32602)
    try:
        return _run(rid, name, args)
    except ImportError:
        importlib.invalidate_caches()
        for mod in [m for m in sys.modules if m.startswith("cartograph.") and sys.modules[m] is None]:
            del sys.modules[mod]
        try:
            return _run(rid, name, args)
        except Exception as e:  # noqa: BLE001 - never hang the client
            return _resp(rid, error=f"{name} failed: {e}")
    except Exception as e:  # noqa: BLE001 - never hang the client
        return _resp(rid, error=f"{name} failed: {e}")


def _run(rid: Any, name: str, args: dict) -> str:
    from .source_library import guard_response
    raw = _run_unfiltered(rid, name, args)
    guard_response(db_path(), json.loads(raw))
    return raw


def _run_unfiltered(rid: Any, name: str, args: dict) -> str:
    if name == "library_search":
        from .file_search import search_for_agents
        return _resp(rid, search_for_agents(Store(db_path(), read_only=True), **args))
    if name in ('library_files', 'library_context'):
        from .source_library import files_page, context_export
        store = Store(db_path(), read_only=True)
        if name == 'library_context':
            return _resp(rid, context_export(store, **args))
        result = files_page(store, assistant_only=True, **args)
        return _resp(rid, result)
    if name in ("skill_evaluate", "skill_effectiveness"):
        from .skill_effectiveness import record_suite, effectiveness_status
        return _resp(rid, record_suite(**args) if name == "skill_evaluate" else effectiveness_status())
    if name == "workflow_health":
        from .workflow_health import workflow_health
        return _resp(rid, workflow_health(**args))
    if name in ("task_begin", "task_link_skill", "task_finish", "task_read", "task_runs"):
        from .task_logging import begin_task, link_skill, finish_task, read_task, list_tasks
        if name == "task_begin":
            if not db_path().exists():
                raise ValueError("No graph available; task_begin needs an indexed project")
            return _resp(rid, begin_task(Store(db_path(), read_only=True), load_config(), **args))
        if name == "task_link_skill":
            return _resp(rid, link_skill(**args))
        if name == "task_finish":
            return _resp(rid, finish_task(**args))
        if name == "task_read":
            return _resp(rid, read_task(**args))
        return _resp(rid, list_tasks(**args))
    if name in ("skill_assess", "skill_assessments"):
        from .skill_assessments import assess_skill_run, read_skill_assessments
        if name == "skill_assess":
            return _resp(rid, assess_skill_run(**args))
        return _resp(rid, read_skill_assessments(args.get("run_id"), limit=args.get("limit", 20)))
    if name in ("skill_begin", "skill_record", "skill_run", "skill_runs"):
        from .skill_outcomes import begin_skill, record_skill, read_skill_run, list_skill_runs
        if name == "skill_begin":
            return _resp(rid, begin_skill(goal=args.get("goal"), skill_id=args.get("skill_id"),
                                         version=args.get("version"), workspace=args.get("workspace"),
                                         reason=args.get("reason"), request_id=args.get("request_id")))
        if name == "skill_record":
            return _resp(rid, record_skill(args.get("run_id"), stage=args.get("stage"),
                                          summary=args.get("summary"), request_id=args.get("request_id"),
                                          evidence=args.get("evidence"), outcome=args.get("outcome")))
        if name == "skill_run":
            return _resp(rid, read_skill_run(args.get("run_id")))
        return _resp(rid, list_skill_runs(skill_id=args.get("skill_id"), limit=args.get("limit", 20),
                                         offset=args.get("offset", 0)))
    if name == "connection_status":
        return _resp(rid, {**connection_status(tool_list(), _STARTUP_BUILD), "task_logging_version": 1,
                           "catalog_refresh": _CATALOG_REFRESH})
    if name == "graph_schema":
        from .graph_queries import schema_view
        return _resp(rid, schema_view(args.get("view", "all")))
    # Catalog reads are independent of graph availability and never initialize a database.
    if name in ("skill_search", "skill_read", "skill_catalog_status"):
        from .skill_catalog import search_skills, read_skill, catalog_status
        if name == "skill_search":
            return _resp(rid, search_skills(args.get("query", ""), limit=int(args.get("limit", 5)),
                                           max_tokens=int(args.get("max_tokens", 1000))))
        if name == "skill_read":
            return _resp(rid, read_skill(args.get("skill_id", ""), version=args.get("version")))
        return _resp(rid, catalog_status())
    if not db_path().exists():
        return _resp(rid, error="No Cartograph graph yet. Run `carto init` and `carto ingest` first.")
    cfg = load_config()
    store = Store(db_path(), read_only=True)
    if name in ("handoff_create", "handoff_read", "handoff_resume"):
        from .handoffs import create_handoff, read_handoff, resume_handoff
        if name == "handoff_create":
            return _resp(rid, create_handoff(store, **args))
        operation = read_handoff if name == "handoff_read" else resume_handoff
        return _resp(rid, operation(store, args.get("handoff_id")))
    if name in ("alias_resolve", "alias_list"):
        from .aliases import resolve_alias, list_aliases
        operation = resolve_alias if name == "alias_resolve" else list_aliases
        return _resp(rid, operation(store, **args))
    if name in ("lineage_query", "lineage_evidence"):
        from .lineage_queries import lineage_query, lineage_evidence
        if name == "lineage_evidence":
            return _resp(rid, lineage_evidence(store, args.get("assertion_id"), project=args.get("project"),
                                               max_tokens=args.get("max_tokens", 4000)))
        return _resp(rid, lineage_query(store, args.get("project"), relations=args.get("relations"),
                                        direction=args.get("direction", "both"),
                                        resource_project=args.get("resource_project"), resource_path=args.get("resource_path"),
                                        resource_scope=args.get("resource_scope", "project"),
                                        include_history=args.get("include_history", False), limit=args.get("limit", 20),
                                        cursor=args.get("cursor"), max_tokens=args.get("max_tokens", 4000)))
    if name == "expand_source_snapshot":
        from .source_snapshots import expand_snapshot
        return _resp(rid, expand_snapshot(store, args.get("snapshot_id"), project=args.get("project"),
                                         ordinal=args.get("ordinal", 0), before=args.get("before", 1),
                                         after=args.get("after", 1), max_tokens=args.get("max_tokens", 2000),
                                         expected_source_hash=args.get("expected_source_hash")))
    if name in ("project_connections", "entity_evidence", "expand_evidence"):
        if name == "expand_evidence":
            from .evidence import expand_evidence
            return _resp(rid, expand_evidence(store, args.get("chunk_id"), project=args.get("project"),
                                             before=args.get("before", 1), after=args.get("after", 1),
                                             max_tokens=args.get("max_tokens", 2000),
                                             expected_file_hash=args.get("expected_file_hash")))
        from .graph_queries import project_connections, entity_evidence
        options = {key: args[key] for key in ("relations", "limit", "cursor", "max_tokens") if key in args}
        if name == "project_connections":
            return _resp(rid, project_connections(store, args.get("project"),
                                                 direction=args.get("direction", "both"), **options))
        return _resp(rid, entity_evidence(store, args.get("entity_kind"), args.get("entity_name"),
                                         project=args.get("project"), **options))
    if name in ("task_context", "coverage_report"):
        if name == "task_context":
            from .retrieve import task_context
            return _resp(rid, task_context(args.get("goal", ""), store, cfg, cwd=args.get("cwd"),
                                          project=args.get("project"), max_tokens=int(args.get("max_tokens", 2000)),
                                          top_k=int(args.get("top_k", 8)), required_evidence=args.get("required_evidence")))
        from .coverage import coverage_report
        pid = store.project_id_by_name(args["project"]) if args.get("project") else None
        if args.get("project") and pid is None:
            raise ValueError("Project not found")
        return _resp(rid, coverage_report(store, cfg, project_id=pid))
    if name == "graph_stats":
        from .embed import index_status
        st = index_status()
        from .entities import counts
        from .memory import stats as mstats
        from .coverage import coverage_report
        return _resp(rid, {**store.stats(), **counts(store), **mstats(store),
                           "index": {k: st.get(k) for k in ("state", "done", "total", "running")},
                           "coverage": coverage_report(store, cfg)})
    if name == "entities":
        from . import entities as E
        limit, kind = int(args.get("limit", 20)), args.get("kind") or None
        if args.get("find"):
            return _resp(rid, {"facts": E.find(store, args["find"], kind=kind, limit=limit)})
        if args.get("project"):
            pid = store.project_id_by_name(args["project"])
            if pid is None:
                return _resp(rid, error=f"no project named {args['project']!r}")
            return _resp(rid, {"facts": E.project_entities(store, pid, kind=kind, limit=limit),
                               "related": E.related_projects(store, pid)})
        return _resp(rid, error="give `find` or `project`")
    if name in ("retrieve_context", "relevant_projects"):
        from .retrieve import retrieve
        query = args.get("query", "")
        if not query:
            return _resp(rid, error="query is required")
        if name == "retrieve_context" and any(args.get(k) for k in
                                               ("mode", "max_tokens", "cwd", "project", "scope")):
            from .retrieve import context
            return _resp(rid, context(query, store, cfg, mode=args.get("mode") or "chunks",
                                      max_tokens=int(args.get("max_tokens") or 2000),
                                      top_k=int(args.get("top_k", 8)), cwd=args.get("cwd"),
                                      project=args.get("project"), scope=args.get("scope", "auto")))
        res = retrieve(query, store, cfg, top_k=int(args.get("top_k", 8)))
        if name == "relevant_projects":
            return _resp(rid, {"method": res.method, "projects": res.projects})
        return _resp(rid, {"method": res.method, "chunks": res.chunks})
    if name == "elevate_task":
        from .elite import elevate
        task = args.get("task", "")
        if not task:
            return _resp(rid, error="task is required")
        return _resp(rid, elevate(task, store, cfg, project=args.get("project_path")))
    if name == "frontier_status":
        from .elite import frontier_report
        return _resp(rid, frontier_report(store, top=int(args.get("top", 8))))
    if name == "personalize":
        from .persona import build_brief
        from .persona.profile import load_persona
        prompt = args.get("prompt", "")
        if not prompt:
            return _resp(rid, error="prompt is required")
        return _resp(rid, build_brief(prompt, store, cfg, load_persona(store),
                                      top_k=int(args.get("top_k", 6)),
                                      max_chars=int(args.get("max_chars", 0))))
    if name == "frontier_hints":
        from .elite.methods import match_methods
        from .scout import frontier_cards
        prompt = args.get("prompt", "")
        out = {"methods": match_methods(prompt), "frontier": frontier_cards(store, prompt, limit=4)}
        try:
            from .persona import personalized_retrieve
            from .persona.profile import load_persona
            out["related"] = personalized_retrieve(prompt, store, cfg, load_persona(store), top_k=6).get("related", [])
        except Exception:
            out["related"] = []
        return _resp(rid, out)
    if name == "constellation":
        from .compass import compass_for_prompt
        return _resp(rid, compass_for_prompt(store, args.get("prompt") or ""))
    if name in ("brief", "recall", "remember", "supersede"):
        from . import memory as M
        if name == "brief":
            return _resp(rid, M.brief(store, project=args.get("project"), cwd=args.get("cwd"),
                                      max_chars=int(args.get("max_chars", 2000))))
        if name == "recall":
            return _resp(rid, M.recall(store, args.get("query") or "", project=args.get("project"),
                                       cwd=args.get("cwd"), kinds=_names(args.get("kinds")) or None,
                                       history=bool(args.get("history")), limit=int(args.get("limit", 10)),
                                       max_chars=int(args.get("max_chars", 0))))
        rw = Store(db_path())
        if name == "remember":
            return _resp(rid, M.remember(rw, args.get("text", ""), args.get("kind") or "note",
                                         project=args.get("project"), cwd=args.get("cwd"),
                                         anchors=_names(args.get("anchors")), source=args.get("source") or "mcp",
                                         supersedes=[int(x) for x in _names(args.get("supersedes"))]))
        return _resp(rid, M.supersede(rw, int(args["id"]), args.get("by"), args.get("reason") or ""))
    if name == "record_use":
        from .persona import record_feedback
        from .persona.profile import load_persona
        p = record_feedback(load_persona(store), store, cfg, query=args.get("query", ""),
                            liked_projects=_names(args.get("helped")),
                            disliked_projects=_names(args.get("not_helpful")))
        return _resp(rid, {"ok": True, "n_signals": p.n_signals, "persona": p.summary()})
    return _resp(rid, error=f"unhandled: {name}")


def _warm() -> None:
    """Load the embedding model and vector index before the first tool call asks for them (8-10 s cold)."""
    try:
        from .retrieve import _semantic_chunk_ids
        _semantic_chunk_ids(load_config(), "warm up", 1)
    except Exception:
        pass


def serve(read_only_mode: bool = False) -> None:
    global _CATALOG_REFRESH
    # Model warmup may temporarily redirect process stdout; retain the protocol stream.
    output = sys.stdout
    if read_only_mode:
        os.environ["CARTOGRAPH_MCP_READ_ONLY"] = "1"
    from .skill_catalog import ensure_catalog_refresh
    _CATALOG_REFRESH = ensure_catalog_refresh(allow_write=not read_only())
    if not _CATALOG_REFRESH.get("ok", True):
        print("Cartograph local skill refresh: " + json.dumps(_CATALOG_REFRESH), file=sys.stderr)
    if os.environ.get("CARTOGRAPH_MCP_WARM", "1") != "0":
        import threading
        threading.Thread(target=_warm, daemon=True).start()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            output.write(_resp(None, error="parse error", code=-32700) + "\n")
            output.flush()
            continue
        is_notification = "id" not in req                 # JSON-RPC notifications get no response
        out = _handle(req)
        if out is not None and not is_notification:
            output.write(out + "\n")
            output.flush()


if __name__ == "__main__":
    serve("--read-only" in sys.argv)
