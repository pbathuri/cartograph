<!-- mcp-name: io.github.pbathuri/cartograph -->
<div align="center">

<img src="https://raw.githubusercontent.com/pbathuri/cartograph/main/docs/assets/banner.svg" alt="Cartograph, with Moley, Your Local Guide: your files, cited. Your agents, remembering." width="100%"/>

### Your AI agents can read your papers, docs and code, and cite the page.

Cartograph turns your folders (PDFs, Word, slides, spreadsheets, notebooks, notes and repos) into one
local index that Claude Code, Cursor, Codex and nine other AI clients search over MCP. Every answer says
where it came from (`paper.pdf p.12`, `deck.pptx slide 3`, `train.py:L40-88`), and every agent shares one
memory of what you decided.

[![CI](https://github.com/pbathuri/cartograph/actions/workflows/ci.yml/badge.svg)](https://github.com/pbathuri/cartograph/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/cartograph__v1?color=ffd166&label=pypi)](https://pypi.org/project/cartograph__v1/)
[![Python](https://img.shields.io/pypi/pyversions/cartograph__v1?color=5ea0ff)](https://pypi.org/project/cartograph__v1/)
[![License: MIT](https://img.shields.io/badge/license-MIT-3fb8af)](LICENSE)
![Local-first](https://img.shields.io/badge/data-stays%20on%20your%20machine-7ee787)

`pip install "cartograph__v1[docs]"` · nothing leaves your machine · no LLM needed to build it

[Quickstart](#quickstart) · [Upgrade & verify](docs/upgrade-existing-installation.md) · [Why not grep?](#why-not-claudemd-built-in-memory-or-grep) · [Works with](#works-with) ·
[Benchmarks](#benchmarks) · [Compared](#how-it-compares) · [Use cases](#use-cases) · [Atlas](#the-atlas)

</div>

<img src="https://raw.githubusercontent.com/pbathuri/cartograph/main/docs/assets/demo.svg" alt="carto demo: a question answered with citations to a Word section, a slide and a notebook cell; two projects linked because they cite the same paper; a decision saved to memory and flagged stale when its file changes" width="100%"/>

<sub>That's <code>carto demo</code>: a synthetic lab, start to finish, in under a second. Try it right after installing.</sub>


## Existing users: upgrade and verify

Already using Cartograph, or unsure whether an installation/download is complete? Give your agent the
[existing-installation upgrade and verification prompt](docs/upgrade-existing-installation.md).
Review its authorization paragraph, then paste the full prompt into your agent or attach the file as its task.

The guide covers environment repair, verified backups, missing text and embeddings, source exclusions,
measured GPU/CPU tuning, desktop search, real MCP connections, skill workflows and final acceptance checks.
It preserves existing work and requires checking the latest stable release rather than assuming a fixed
version. Powerful hardware is tuned using measurements; optional recording, remote access and destructive
changes retain separate authorization boundaries.

## File search with local assistance

```bash
carto files
carto files-search "corneal permeability" --type pdf
carto files-search "report.pdf" --keyword
```

Choose **PDFs only**, Word documents, Presentations, Spreadsheets, Images, Code or Text & notes in the file-search app. The same filters are available through `library_search` in MCP; reconnect an existing client to load its updated schema. Results retain citations and label stored project links as discovery evidence.

Optional local Ollama assistance can expand descriptions and rerank permitted file IDs. It requires an already installed local model and a configured loopback server; ordinary search remains available without either. See [local search setup and limits](docs/local-search.md). Graph records, files and index checkpoints remain unchanged by search.

## Sources, document context and visibility (2.2)

Launch `carto viz` and open **Sources**. Browse files by project, name or format; keep **Hide in this view** separate from **Exclude from assistants**. Choose a folder, preview selected documents, then add them without pruning old records. PowerPoint slide text and speaker notes, Word, Excel, OpenDocument, PDFs, EPUB, HTML, CSV/TSV, text and code retain source citations. Images and unsupported binary formats need separate extraction or conversion.

The Sources page provides read-only MCP configuration for local clients and reviewed context you can copy into ChatGPT or other chats. Reconnect existing MCP sessions before relying on the new exclusions. Exclusions do not erase earlier conversations or block other filesystem tools. The existing graph view also offers **Background → White / light**.

See [the Sources guide](docs/source-library.md) for format/size limits, preservation behavior and client compatibility. Direct remote ChatGPT MCP hosting is not included.


## Why Cartograph

- **Cited, not guessed.** In our benchmark the top result cites the exact page, slide or line 99.2% of
  the time, so your agent can quote `paper.pdf p.12` and you can check it.
- **Finds what grep can't.** On 30 real questions about a 373,000-file library, the right file was in the
  top 5 for 50% of them (ripgrep: 23%) and the right repo or document for 80%, in 0.18 s instead of
  14.6 s, as 1,800 cited tokens instead of a 50,000-file match list. [Details](#on-a-real-library).
- **All your files, not just code.** PDF, Word, PowerPoint, Excel, EPUB, notebooks, LaTeX, BibTeX and 70
  code, data and config formats. Run daily on a 373,000-file, 5-million-chunk library.
- **One memory for every agent.** A decision saved in Claude Code is there in Cursor's next session.
  When the files a memory points at change, it's flagged as possibly stale.
- **Local and light.** One SQLite file, a 43 MB install, no LLM calls to index, no server, no account.
- **Plugs into 12 AI clients with one command:** `carto connect all`.

## Why not CLAUDE.md, built-in memory, or grep?

- **CLAUDE.md, AGENTS.md and Claude's auto memory** are great for instructions and a few dozen notes,
  for one repo in one client. Cartograph is for what doesn't fit there: thousands of PDFs and Office
  files across many projects, searched with citations, and shared by every client. Use both.
- **grep** can't read PDFs, Word or slides, doesn't rank, and has no budget. Across hundreds of thousands
  of files an agent spends its context just finding one thing. `retrieve_context` returns ranked, cited
  passages under an estimated evidence-payload budget. `task_context` budgets the complete JSON packet.
  On a 5-million-chunk library a hybrid query takes 0.18 s
  (median); ripgrep over the same folders takes 14.6 s and matches a median of 50,000 files.
- **Do I need a GPU, an API key or Docker?** No. Keyword search works the moment `carto ingest`
  finishes. Semantic search is optional and runs locally.

<table><tr>
<td width="140"><img src="https://raw.githubusercontent.com/pbathuri/cartograph/main/docs/assets/moley.svg" width="128" alt="Moley, Your Local Guide"/></td>
<td>Meet <b>Moley, Your Local Guide</b>. Named for the mole in <i>The Wind in the Willows</i> who catches
the scent of a home he'd forgotten and finds his way back to it, he carries a brass lantern through
your files so your agents don't have to dig, and it only lights up what there's evidence for.
Local, because he never leaves your machine.</td>
</tr></table>

## Quickstart

```bash
pip install "cartograph__v1[docs]"     # core + PDF support. Command: carto. Import: cartograph
carto demo                             # one second, on a synthetic lab; your files untouched
carto ingest ~/research ~/code         # incremental: re-run anytime, only changed files are re-read
carto connect all                      # register the MCP server with every AI client it finds
carto viz                              # the Atlas: explore the map, search with citations
```

Add meaning-based search when you want it (uses your GPU if there is one):

```bash
pip install "cartograph__v1[semantic]" && carto index     # resumable; searchable while it builds
```

Then ask your agent anything about your work. It calls `retrieve_context` and gets passages with
citations, the relevant graph facts and your memories, under the token budget you set.

### Imported and archived project retention

Imported snapshots can be registered with `Store.protect_project(project_id, origin)`. The additive
`project_retention` table records their origin. Legacy `SP Laptop |` and `SP Laptop Recovery |`
projects are also protected before registration. Filesystem pruning, local re-ingestion, entity
backfill, and automatic relationship rebuilding leave protected snapshots intact. Intentional
deletion requires the explicit `delete_project(..., allow_protected=True)` override.

Nightly maintenance refuses to proceed when SP import markers point to missing evidence or orphaned
provenance. It checks protected inventories and relationships around ingestion and graph rebuilding;
an ingestion/integrity failure stops the pipeline before index publication. Retention is distinct
from semantic coverage: recovered chunks become full-text searchable immediately, while newly
allocated chunk IDs require a subsequent incremental embedding run.

### Versioned skill catalog

```bash
carto skills sync
carto skills search "review Python code and regression tests"
carto skills status
```

`sync` scans the user skill roots (`~/.agents/skills` and `~/.codex/skills`) or explicit repeatable
`--root` paths. It saves metadata and immutable versions in `~/.cartograph/skills/catalog.json`,
separately from the knowledge graph and semantic index. It never executes scripts, activates skills,
or changes existing skill files. No graph ingestion or reindexing is needed for this catalog.

Search returns candidate metadata and exact SHA-256 instruction versions. Use
`carto skills read SKILL_ID --version CONTENT_HASH` with values returned by search to inspect a
specific saved version. Earlier instructions remain available after updates or source removal.
Declared versions are metadata; the content hash identifies the exact `SKILL.md` bytes. Referenced
resources are not included in that hash, so check those resources when activating a skill.

Identical instruction copies are grouped with aliases. Same-name, different-content sources remain
explicit candidates; the catalog does not silently choose a precedence winner. A candidate's tool
declarations are informational and cannot grant execution permissions. Search and read are available
as read-only MCP tools `skill_search`, `skill_read`, and `skill_catalog_status`, even without a graph.
Task packets include a small budgeted set of candidate metadata when a saved catalog exists; full
instructions must be read before a host chooses to apply them. Search is lexical metadata retrieval,
not a learned router or evidence of improved agent success.

### Handoffs, aliases and selective computation context

`carto handoff create/read/resume` preserves selected evidence and exact skills and
detects stale context before another agent resumes. Reversible aliases preserve original
graph IDs; reviewer assessments stay separate from agent-reported outcomes. Explicit
`ingest-selected` and project-scoped indexing avoid whole-drive ingestion and preserve
existing records. See [the workflow and safety boundaries](docs/handoffs-and-selective-context.md).

### Choosing and tracking skills

Skill discovery now returns applicability reasons and can explicitly abstain. For tracked
use, `skill_begin` pins and delivers exact current instructions; `skill_record` separately
records actual application reports and outcomes. `skill_run`/`skill_runs` inspect the
append-only journal. Artifact hashes are observations, not verified task success; outcomes
do not train ranking automatically. Read-only MCP connections refuse journal writes.
See [the lifecycle and safeguards](docs/skill-outcomes.md).

### Querying cross-project lineage

`carto lineage-import manifest.json` previews explicit source-backed producers,
schema consumers and test-symbol associations; `--apply` publishes immutable revisions
in a separate sidecar. `carto query lineage PROJECT` and native `lineage_query` page
scoped declarations; `lineage_evidence` expands their retained source excerpts and hashes.
Declarations never imply executed production, schema compatibility or passing tests.
See [manifest format and preservation rules](docs/provenance-lineage.md).

### Repairing source context

Nightly extraction now retains malformed Unicode code units as visible `\\uXXXX`
escapes and reports their count. File/chunk replacement is transactional; prior
file, chunk and mention records are retained in `file_content_history`. Failed or
empty extraction leaves prior content intact and remains retriable. This does not
claim that damaged PDF text has been semantically reconstructed; original files
remain unchanged.

```bash
carto repair-sources --project cartograph          # inspect a bounded dry run
carto repair-sources --project cartograph --apply  # save changed local source snapshots
carto task-context "Review connection_status implementation and tests" --project cartograph
```

Repair only scans existing indexed text/code files in the selected local project.
It writes immutable versions to `<graph filename>.sources.sqlite` beside the graph, retaining
raw source bytes and citations. The graph, original chunk IDs, relationships and semantic
vectors are unchanged. Imported/protected SP projects, unavailable originals, unsupported
formats and paths outside the project are skipped, never pruned. Inspect the report for
limits and skipped files; this is not whole-library ingestion or discovery of new files.

`task_context` prefers repaired text only after checking its hash against the local source.
Each item has `text_origin=source_snapshot`, a distinct snapshot ID, a separate revision,
and an `expand_source_snapshot` handle. Old graph `expand_evidence` handles retain their
original meaning. `carto query snapshot ID --project NAME` also reads historical snapshots.
Latest captured does not automatically mean current; changed-again or unavailable files
are not returned as current snapshots. A damaged sidecar falls back to historical graph
evidence with an explicit warning.

This repair updates the scoped task-context channel, not generic `retrieve_context`, entity
extraction, new-file discovery or semantic vectors. Repaired text is retrieved lexically;
`semantic_freshness=not_indexed` must not be interpreted as refreshed embeddings. Keep the
sidecar with your graph backups to retain repair history. Reads never initiate repair.

### Checking connections

Before relying on an MCP session, call `connection_status`. Contract version 1 reports the
server's startup source fingerprint, installed source fingerprint, and tool-schema fingerprint.
`restart_required` means this process predates source changes: reconnect only Cartograph.
Also inspect the actual task response: `completeness.receipt_version` must be 1, with
`exhaustive: false`, omission/missing-type/truncation fields, and a `corpus_revision`.
Missing receipts are degraded capability, not proof of complete evidence.

```bash
carto mcp-check --cwd /path/to/indexed/repo
carto mcp-check --cwd /path/to/indexed/repo --packet saved-task-response.json
carto agent-eval
```

`mcp-check` launches a fresh read-only installed server with a bounded timeout and exits 2
on incompatibility or a failed probe. Without a project/cwd it checks capabilities only.
It does **not** certify or restart an existing host connection. `--packet` additionally
validates a raw task response saved from that host. Use scoped CLI task/query commands
as a fallback until that host reconnects; never stop a rebuild to refresh MCP.

`agent-eval` runs deterministic MCP stdio workflows against a disposable graph, checking
pagination, scope, source freshness, evidence windows, completeness and preservation.
It does not read the live graph or prove an LLM's judgment. See
[the evaluation rubric](docs/agent-workflow-evaluation.md) for repeatable live-agent checks.

### Schema-guided queries and evidence expansion

Use `graph_schema` over MCP, or `carto query schema`, to see the conceptual types and supported
relations. The first stage queries existing project discovery links and per-file entity evidence,
including imported topic/person mentions. The lineage view separately describes explicitly
published producer/consumer and symbol-test declarations; runtime verification remains unavailable.

```bash
carto query schema --view evidence
carto query connections cartograph --relation PROJECT_SHARES_ENTITY --limit 3 --max-tokens 3000
carto query entity package pypi/numpy --project cartograph --limit 3 --max-tokens 3000
carto task-context "Review retrieval implementation and tests" --project cartograph --require implementation --require tests
```

`project_connections` and `entity_evidence` use fixed parameterized queries, exact names, allowlisted
relations, and bounded pagination. Each response includes its scope, matched/returned counts, offset,
and continuation cursor. Continue with the same query filters and `cursor` until `has_more=false`.
The cursor is tied to the database/WAL file-stat revision; a changed query or database requires
restarting pagination. `complete_within_query_scope` means all selected stored records fit in the
response; it does not mean complete knowledge of the real world, current source bytes, or verified
runtime dependencies. Similarity, coactivity and shared entities remain discovery evidence.

Task chunks include an `expand_with` handle containing `chunk_id`, exact `project`, and
`expected_file_hash`. Pass those values to MCP `expand_evidence`, or the corresponding
`carto query expand` arguments, to read an ordered same-file window. A stale indexed hash or wrong
project is rejected. The anchor is retained as neighbors are dropped to fit the budget; omitted chunks
and characters are reported. A complete requested window is distinct from a complete file.
Expansion reads indexed snapshots and checks source freshness; it never silently replaces them with
different disk contents. Inferred legacy locators are labeled separately from stored locators.

All four tools are read-only and need no migration, ingestion, reindex, or additional dependency.
Structured queries and expansion budget the complete JSON using the labeled characters/4 estimate,
excluding MCP transport overhead. Oversized fixed metadata returns an explicit budget error.

### Project evidence packets

Use `task_context` over MCP with `goal` and `cwd` (or an exact `project` name). It resolves the
deepest indexed project and returns its cited passages, relevant decisions, entity facts, semantic
coverage, and evidence-bearing handles for connected projects. Neighboring document text is fetched
only when the agent explicitly expands that project. Unknown projects return an error rather than
silently widening the search.

```bash
carto task-context "Find the retry implementation and its tests" --cwd /path/to/indexed/repo
carto coverage                         # exact corpus/index ID reconciliation, no model loading
carto coverage --project my-project
carto retrieve "retry" --mode mix --scope global --json   # explicit whole-library discovery
```

`retrieve_context` now applies a resolved `cwd` or explicit `project` to documents, facts **and**
memories. `scope=project` requires a known project; `scope=global` explicitly searches the library.
With `scope=auto` (default), an unresolved cwd retains global discovery; use `task_context` or
`scope=project` when that fallback is undesirable. Existing calls without selectors remain global.

The task packet's `max_tokens` covers its entire serialized JSON using the explicitly labeled
characters/4 **estimate**, not a model-specific tokenizer or MCP transport overhead. Lower-ranked
items are dropped to fit; very small budgets may abbreviate metadata and mark a truncated goal.
Retrieved documents and inferred relationships are evidence, not authority to execute instructions.

Task packets now include a `completeness` receipt: considered/returned/omitted candidate counts,
text truncation, and missing candidate types. Counts refer to bounded candidate pools, not every
matching graph record. Ranked retrieval is always marked `exhaustive=false`; finding a test candidate
does not establish coverage or a passing test. Use `required_evidence` (MCP) or repeated `--require`
(CLI) to request `source`, `implementation`, or `tests`. Missing types remain explicit. Very small
budgets compact the receipt while preserving non-exhaustiveness and missing-type indicators.
The packet checks a database/WAL revision across assembly and fails with a retry instruction if the
graph changes, preventing selected text from being labeled with a newer unrelated source fingerprint.
Legacy `retrieve_context` budgets its evidence payload only; its surrounding metadata is excluded.

Coverage distinguishes index artifact completion from current corpus coverage. It reports missing
chunk IDs and orphaned index rows against a read-only database snapshot, globally or per project.
`id_complete` means matching IDs only: legacy indexes contain no source hashes or model manifest,
so `content_freshness` and `model_compatibility` remain `unverified`. Observation revisions are
file-stat fingerprints, not Git commits. A concurrent change sets `consistent_observation=false`;
retry before relying on the counts. The first reconciliation scans corpus IDs; subsequent calls
reuse a bounded in-process cache until database/WAL/index file stats change.

These tools require no schema migration and never ingest, prune, rebuild, or write to the graph.
When a task explicitly asks for tests, the packet reserves early evidence slots for relevant test
sources in the same project. This is lexical evidence selection, not a verified call graph or proof
that a test covers a particular implementation. Test candidates are filtered before ranking.

Each selected passage includes `source_freshness`: a bounded read-only comparison of the local
file's SHA-1 against its indexed fingerprint. `current` describes matching file bytes at observation
time; it does not verify the semantic vector or a legacy hash algorithm. Changed, missing, foreign,
oversized, or unrecognized sources remain explicitly labeled. `text_origin=indexed_snapshot` keeps
the provenance clear; read current files before editing stale passages or using their line numbers.
After updating a running MCP server, reconnect the client to discover the new tools. For agents
whose tool list is cached, `carto task-context` provides the same packet immediately.

## What you get

| | |
|---|---|
| **Documents with citations** | PDF (pypdf or PyMuPDF, optional OCR), DOCX, PPTX, XLSX, EPUB, HTML, Jupyter, Markdown, LaTeX, BibTeX and 70 code, data and config formats. Chunks never cross page or slide boundaries. |
| **A graph with provenance** | Dependencies from manifests, imports, papers (DOI and arXiv), GitHub repos and Hugging Face models and datasets. Each fact has evidence (a citable chunk), confidence, the extractor that found it, and first and last seen dates. Projects are linked by what they share, weighted by rarity, and each link lists the shared entities. |
| **Temporal memory** | `remember`, `recall`, `supersede` and `brief`. Nothing is overwritten: validity intervals keep the history. You get conflict hints when a new memory contradicts an old one, and staleness flags when anchored files change. Files on an unplugged drive show as *unavailable*, not deleted. |
| **Automatic session capture** | `carto hooks install` for Claude Code, Cursor, Gemini CLI and Codex. Session start injects the project brief. Session end saves the goal, files touched and commands run. Saying `decision: …` or `rejected: …` in chat becomes a memory. |
| **Hybrid retrieval with explicit budgets** | Reciprocal-rank fusion of BM25 and embeddings. Modes: `mix`, `chunks`, `projects`, `graph`, `memory`. Budgets use a characters/4 estimate: evidence payload for legacy retrieval, complete JSON for task packets and structured queries. |
| **Scales to millions of chunks** | A pure-NumPy IVF-PQ index: 7 ms p50 at 6.5M chunks instead of 8–10 s brute force, with no FAISS and no OpenMP conflicts. Index builds resume after a crash, and you can search while they run. |
| **Honest MCP** | Real JSON Schemas, `readOnlyHint` and `destructiveHint` annotations, `isError` results. `--read-only` hides every tool that writes. |
| **The Atlas** | An offline, interactive map of your graph: headlamp exploration, cited search, project panels with evidence, and a memory timeline. |

## Works with

`carto connect` writes the right config for each client. It backs up the file first and never
rewrites a file that contains comments:

| Client | | Client | |
|---|---|---|---|
| Claude Code | `carto connect claude-code` | Gemini CLI | `carto connect gemini` |
| Claude Desktop | `carto connect claude-desktop` | OpenAI Codex | `carto connect codex` |
| Cursor | `carto connect cursor` | Zed | `carto connect zed` |
| Windsurf | `carto connect windsurf` | Continue | `carto connect continue` |
| VS Code (Copilot agent mode) | `carto connect vscode` | LM Studio | `carto connect lm-studio` |
| Cline | `carto connect cline` | Goose | `carto connect goose --print` |

Any other MCP client: `carto connect cursor --print` shows the JSON to paste. ChatGPT and Gemini on
the web: `carto serve` plus the userscript in [docs/BROWSER.md](docs/BROWSER.md).
Runs on macOS, Linux and Windows with Python 3.10+; CI tests all three operating systems.

<details><summary><b>MCP tools</b></summary>

| Tool | Writes? | What the agent gets |
|---|---|---|
| `graph_schema` | no | conceptual types, relation semantics, supported queries and explicit unavailable capabilities |
| `project_connections` | no | exact scoped discovery links with counts and revision-bound pagination |
| `entity_evidence` | no | exact canonical entity usage and per-file provenance, including imported mentions |
| `expand_evidence` | no | same-file neighboring chunks with source checks and a completeness receipt |
| `task_context` | no | project-scoped task evidence, decisions, coverage and connected-project handles under a complete JSON budget |
| `coverage_report` | no | corpus/index ID reconciliation; content freshness remains explicitly unverified for legacy indexes |
| `retrieve_context` | no | cited passages, or `mode: mix` for memories + facts + passages under `max_tokens` |
| `brief` | no | session-start digest for the project at `cwd`: decisions, rejected approaches, todos, recent sessions |
| `recall` | no | memories by query, project or kind; `history: true` includes superseded ones |
| `entities` | no | what a project depends on, imports, cites; or which projects mention an entity — with evidence |
| `relevant_projects` | no | your projects that relate to a task |
| `personalize` | no | a steering brief from your field and feedback |
| `elevate_task`, `frontier_status`, `frontier_hints` | no | top-of-field reference repos and playbooks |
| `graph_stats` | no | sizes of the graph, entities and memory |
| `remember`, `supersede` | yes | save a decision, preference, fact or todo, or replace one |
| `record_use` | yes | report what helped, so ranking adapts |

</details>

## Benchmarks

Everything below is reproducible with `carto bench`. It runs in a throwaway home and never
touches your graph.

| Suite | Mode | Quality | Latency p50 / p95 |
|---|---|---|---|
| BEIR SciFact (300 queries, 5,183 abstracts) | keyword | nDCG@10 **0.658** · R@100 0.883 · MRR@10 0.625 | 5 / 8 ms |
| BEIR SciFact | hybrid (nomic-embed v1.5) | nDCG@10 **0.714** · R@100 0.948 · MRR@10 0.676 | 23 / 38 ms |
| Citations (240 planted facts in PDF, DOCX, PPTX, MD and PY) | keyword | exact citation@1 **0.992** · hit@5 1.000 | 1 / 2 ms |

For reference, BEIR reports BM25 at 0.665 nDCG@10 on SciFact. The citation suite checks that the top
result is the right file *and* that its citation points at the right page, slide or line. That's what
you need before you trust an answer, and most RAG benchmarks don't measure it.

At scale, on a real 6.5M-vector index on an M-series Mac: approximate semantic search takes
**7 ms p50 / 11 ms p95** (brute force: 8–10 s) with tie-aware recall@10 of 0.99. Extracting entities
from all 6.5M chunks takes about 15 minutes.

### On a real library

Public benchmarks don't tell you whether your agent finds *your* files. So we wrote 30 questions about
the author's own library (373k files, 5.0M chunks: research papers and manuscripts as PDF and Word, lab
code, and 57 cloned reference repos), phrased the way you'd ask them, without file names. Each one has a
known right file. Then we scored exactly what `retrieve_context` returns, and ripgrep over the same folders
for comparison. To be generous to grep, its matches were ranked by how many of the question's keywords
each file contains.

| | Right file 1st | Right file in top 5 | Right repo or doc in top 5 | Median time | What the agent reads |
|---|---|---|---|---|---|
| **Cartograph (hybrid)** | **27%** | **50%** | **80%** | **0.18 s** | ~1,800 tokens, every passage cited |
| Cartograph (keyword only) | 30% | 60% | 83% | 0.14 s | ~1,800 tokens |
| ripgrep, ranked | 10% | 23% | — | 14.6 s | a 50,000-file match list (13M tokens of output) |

Questions about papers did best: the right PDF came first for 4 of 5 and was in the top 5 for all 5.
ripgrep can't read PDF or Word, so it found none of them. Conceptual questions about large code repos
are the weak spot: the right repo was in the top 5 for 16 of 17, the exact source file for 7 of 17
(see [Limits](#limits)). This is one author's library and one author's questions, so
treat it as a measurement you can repeat, not a leaderboard. Run it on your own files:
`python scripts/workflow_eval.py questions.jsonl --grep` ([format](examples/workflow_questions.jsonl)).

## How it compares

All of these projects are good, and several inspired parts of Cartograph. They make different
trade-offs. This summary is based on each project's own docs at the time of writing; corrections welcome.

| | Graph built without an LLM | Runs with no servers | Main focus |
|---|---|---|---|
| **Cartograph** | yes | yes (one SQLite file) | your files plus agent memory, with citations |
| Claude Code auto memory | n/a (notes, no graph) | yes (Markdown files) | notes Claude keeps per repo, in Claude Code |
| Mem0 / OpenMemory | no (LLM extracts memories) | optional | chat and agent memory |
| Graphiti (Zep) | no | no (Neo4j or FalkorDB) | temporal knowledge graph of conversations |
| Cognee | no | yes (embedded defaults) | LLM-built knowledge graphs from data |
| LightRAG | no | yes | graph plus vector RAG |
| Microsoft GraphRAG | no (LLM-heavy indexing) | yes | community summaries over a corpus |
| RAGFlow | partly (parsing is not LLM-based) | no (Docker stack) | deep document understanding |
| Khoj | yes for search; chat needs an LLM | self-hosted server | personal AI assistant |
| Claude Context | yes | no (Milvus or Zilliz + embedding API) | semantic code search over MCP |

Pick Cartograph when you want your agents grounded in *your* documents and decisions, locally, with
citations, at zero indexing cost. Pick an LLM-extraction system when you need open-ended relation
extraction from prose and can pay for it.

## Use cases

- **Research.** Search a library of papers and lab notes; answers cite `paper.pdf p.7`. Projects
  sharing an arXiv paper or dataset are linked automatically. Agents remember which protocol you settled on.
- **Software.** Your repos, their dependencies and imports, and your past decisions: "we rejected
  Redis for this, see the session from March". `brief` greets every new agent session with the
  project's state.
- **Data science.** Notebooks are indexed by cell (`analysis.ipynb cell 4-6`), and spreadsheets by sheet.
  Hugging Face models and datasets become graph entities.
- **Law, policy and consulting.** Long Word and PDF documents with section and page citations you can
  paste into a memo.
- **Students and teaching.** Lecture slides (`slide 12`), readings and assignments in one searchable
  map; works offline.
- **Finance and operations.** Workbooks are searchable by sheet and the reports by page, all on your own machine.

It works the same across fields because nothing is tuned to one domain. Field labels are learned from
your folders (`carto fields`), and the graph is built from file structure, not from a prompt.

## The Atlas

```bash
carto viz
```

An interactive map of your graph that works offline: no CDN, no tracking.

<img src="https://raw.githubusercontent.com/pbathuri/cartograph/main/docs/assets/atlas.jpg" alt="Atlas: a search lights up matching projects; results show memories and cited passages" width="100%"/>

<table><tr>
<td width="50%"><img src="https://raw.githubusercontent.com/pbathuri/cartograph/main/docs/assets/atlas-project.jpg" alt="Project panel: linked projects and why, dependencies with evidence"/></td>
<td width="50%"><img src="https://raw.githubusercontent.com/pbathuri/cartograph/main/docs/assets/atlas-timeline.jpg" alt="Memory timeline with superseded decisions"/></td>
</tr></table>

<sub>Screenshots use a synthetic lab (<code>python scripts/atlas_showcase.py</code>), not anyone's real files.</sub>

- **Headlamp** (`L`): the map stays dark and lights up where you point. Labels appear under the lamp.
- **Search** (`/`): matching projects glow and pulse. Results show memories, graph facts and passages,
  each with a citation chip; click it to copy `path:L12-48`.
- **Project panel**: click a node to see its dependencies, citations and references with evidence,
  linked projects and the entities that link them, and its memories.
- **Memory timeline**: every decision, rejection and session in order. Superseded entries are struck through.
- Entity hubs (papers, repos, models, datasets shared by several projects) show as diamonds (`E` toggles them).

## Robustness

- **Incremental and exact.** Files are hashed in full. Unchanged files are skipped by size and mtime
  without being read, and older graphs migrate in place.
- **Crash-safe indexing.** A killed `carto index` resumes from the rows already written.
  `carto index --background` detaches it, and `carto index --status --watch` shows progress.
- **External drives.** Files on an unmounted drive are reported as unavailable rather than deleted,
  so memory anchors and citations survive a missing USB disk.
- **Bad files.** An unreadable PDF or a corrupt DOCX is skipped without stopping the ingest.
- **Safe config edits.** `connect` and `hooks` back up every file they touch, are idempotent, and
  can be undone (`--remove`, `hooks uninstall`).

## Limits

- The graph is built from structure, not from an LLM reading your prose: dependencies, imports, papers
  (DOI, arXiv), repos, models, datasets and the links they imply. If you need open-ended relations
  extracted from text, an LLM-built graph (GraphRAG, Graphiti, Cognee) does that, at a cost.
- Conceptual questions about big code repos are the weakest case. Ask "where does pysystemtrade scale
  positions to a volatility target" (naming the repo searches inside it), not just "how do I size positions".
  On a library with 57 large cloned repos, the right repo was in the top 5 for 16 of 17 such questions,
  the exact source file for 7 of 17.
- Embeddings cover the first 600 characters of each ~1,200-character chunk, to keep laptop indexing
  fast. `CARTOGRAPH_EMBED_CHARS=1200 carto index --full` embeds whole chunks: SciFact nDCG@10 0.723 instead
  of 0.714, at about twice the indexing time. On code-heavy libraries keyword search alone can rank as well as hybrid.
- Scanned PDFs need OCR: install PyMuPDF and Tesseract and set `ocr: true`.
- Embedding millions of chunks takes hours on a laptop. Keyword search works immediately, and you can
  search while the semantic index builds.
- It's a context layer, not a chat app. Bring your own agent or model.

## Install options

| Install | Adds |
|---|---|
| `pip install cartograph__v1` | graph, keyword search, Office, EPUB and HTML, memory, MCP, Atlas. A small install with no ML. |
| `[docs]` | PDF text with page citations (`pypdf`; PyMuPDF is used if present, plus OCR with `ocr: true`) |
| `[semantic]` | embeddings and hybrid search (sentence-transformers; CUDA or Apple GPU if available) |
| `[ml]`, `[vision]`, `[secure]` | train models on your graph, screen capture to OCR, at-rest encryption |
| `[full]` | everything |

Put the graph on a roomy drive with `CARTOGRAPH_HOME=/path`. See [docs/SCALING.md](docs/SCALING.md)
and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Commands

```
ingest · index · retrieve · entities · memory add|recall|supersede|forget|brief · hooks install|status
connect · viz · studio · serve · bench · stats · doctor · mcp-server · demo · init · improve · eval
```

Run `carto <command> --help` for details. Changes are in [CHANGELOG.md](CHANGELOG.md).

## Privacy

Everything lives in `~/.cartograph` (or `CARTOGRAPH_HOME`). Your files are never uploaded, and there is
no telemetry. The network is used only when you ask for it: downloading the embedding model for
`[semantic]`, downloading SciFact for `carto bench`, and `carto scout` (also run by `carto improve`),
which sends topic keywords, never file contents, to the arXiv and GitHub search APIs.
The local web server binds to loopback, checks the Host header against DNS rebinding, and requires a
token for anything that writes.

## License

MIT. See [LICENSE](LICENSE).


## Versioned skills and paired evidence

The [Cartograph workflow skill](skills/cartograph-workflow/SKILL.md) and
[skill-evaluation skill](skills/cartograph-skill-evaluation/SKILL.md) provide portable,
first-party instructions. From a source checkout, register them locally:

```bash
carto skills sync --root ./skills
carto skills search cartograph-workflow
carto skills benchmark-prepare --help
carto tasks health
```

Catalog refresh reads already-local roots; it does not download or activate skills.
[Real-task logging](docs/real-task-logging.md) retains exact versions and separate
selection, application and outcome events. [Paired replay evaluation](docs/paired-skill-replays.md)
and [effectiveness evidence](docs/skill-effectiveness.md) require fixed, hash-bound
inputs and baseline/assisted answers. Preparation does not run an actor. Evaluation
recomputes every case rather than accepting submitted scores or success flags.

The initial six-pair pilot scored **48/48 in both conditions**. No improvement was
established, so no ranking boost was applied. The checklist has a ceiling effect;
this does not establish that skills are useless or that results generalize to code
changes, other models or production workflows. Private evaluation artifacts are not
part of this repository. Broader task execution and held-out evaluations are still
needed before stronger utility claims.

Any influence remains bounded to an applicable task family and the exact current
skill version. New errors, stale evidence or changed instructions block a boost.
Descriptor-protected evaluation/intake and artifact-backed completion require POSIX
filesystem capabilities; unsupported platforms fail closed. See the workflow docs
for the available read/start paths and explicit limitations.

## Desktop file search

Run `carto files` for a simple local search box with saved-text previews and macOS Open, Quick Look and Reveal in Folder actions. `carto init` creates a macOS **Cartograph.app** desktop launcher automatically; opt out with `--no-desktop-shortcut`. Existing users can install it with `carto desktop-shortcut`. No graph rebuild or file reorganization is required. See [desktop file search](docs/desktop-file-search.md) for platform support, safety and limitations.
