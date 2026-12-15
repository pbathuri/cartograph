# Cartograph: restore, upgrade and verify an existing installation

You are working on **my existing Cartograph installation** and the official repository **https://github.com/pbathuri/cartograph**. My installation may be old, incomplete, split across environments, partially downloaded, partially ingested or partially indexed.

Bring it to the latest appropriate stable release, recover its intended capabilities, and configure it to make effective use of my powerful hardware. Preserve all existing source files, graph records, imported collections, annotations, memories, skill history, configuration and unfinished development work.

This is an installation, integration and verification task. Reuse released functionality first. Make narrowly scoped repairs when necessary; do not turn it into an unrelated redesign. Define “full capability” as applicable features working end to end with evidence, including features deliberately kept disabled or unavailable—not a blanket claim that every file or feature is covered.

Work autonomously through clear, reversible steps. Do not stop at an audit or a proposed plan. I authorize trusted stable-package upgrades, compatible dependencies, verified local-model weight downloads, backups, approved-root incremental processing and repairs needed for this task. Inspect any requirement to execute downloaded model code; do not execute unreviewed model/skill code. Ask only for missing scope, necessary permissions, unresolved trust decisions, external spending/data exposure or destructive actions. Do not publish repository changes or packages without separate authorization.

## 1. Establish the real installation and workspace

Start read-only. Identify:
- OS, architecture, Python interpreter(s), virtual environments, pip/pipx/uv installations, repository checkouts and every `carto` executable on PATH.
- Installed distribution and import location, CLI version, Git revision/branch, editable-install state, local modifications and the version advertised by each active MCP process.
- The actual `CARTOGRAPH_HOME`, configuration, graph, indexes/checkpoints, source/lineage/handoff sidecars, skill catalogs/journals, retention rules, exclusions and desktop-service configuration.
- Active ingestion, embedding, indexing, maintenance and file-search processes; lock ownership and scheduled jobs.

Resolve multiple installations and mismatched environments deliberately. A shell, desktop launcher and MCP client can invoke different interpreters. Never select an empty default workspace merely because it is easier to initialize. Treat a relative workspace path carefully when launchers change directories.

Discover paths from my machine and configuration. Do not copy another user's paths, data, IDs or graph. Do not run documentation placeholders literally. Keep an initial inventory and concise issue list.

## 2. Select and verify the upgrade

Check official GitHub releases, package metadata, release notes and platform requirements. The baseline known when this prompt was prepared was **v2.3.0**; verify the latest stable version at execution time. Do not blindly downgrade a newer installation or replace unreleased local work.

Distinguish incomplete package installation, interrupted repository checkout, missing optional dependencies, incomplete model downloads, failed extraction and incomplete indexes. Repair the actual failure:
- Upgrade/reinstall the intended environment from official sources; verify imports, CLI entry points and packaged UI assets.
- Preserve dirty repositories and use an isolated checkout/worktree for necessary development or comparisons.
- Resume or repair verified model/cache downloads using supported mechanisms. Do not erase unrelated environments or entire caches.
- Respect declared dependency constraints and validate GPU-runtime compatibility. Do not indiscriminately upgrade every package in a shared environment.

Cross-check documentation against the selected release's CLI help and implementation. Older scaling advice may describe superseded behavior. For example, do not add a second ANN engine simply because an old document predates the built-in accelerator.

## 3. Create a preservation and rollback baseline

Before modifying a populated graph, schema, index publication or configuration, create a consistent backup appropriate to the operation. Use SQLite-aware backup/snapshot methods; copying only a live SQLite main file can omit WAL contents. Verify the backup is readable and record its location.

Capture IDs, table counts, protected/imported collections, representative content checks, model/index manifests, sidecar revisions and configuration. Use sufficiently strong comparisons to detect unintended loss; counts alone are insufficient. Back up client configuration before editing it.

Preserve original IDs, provenance, retained historical evidence and original files. Do not reset the graph, replace it with a demo, silently merge project identities, delete copies, prune unavailable volumes or overwrite newer work. A source, drive or permission becoming unavailable is not proof of deletion.

Document a rollback procedure that preserves changes made after the backup. Do not blindly restore an old database over newer user work. Retain the currently serving index until a replacement is validated and safely published.

## 4. Build a capability matrix

For each applicable capability, record its current state, prerequisite, evidence, repair and final state:
1. Package/environment health and workspace identity.
2. Supported document extraction and page/slide/sheet/line citations.
3. Incremental ingestion, imported-data retention and source exclusions.
4. Keyword, filename, semantic and hybrid retrieval.
5. Missing-vector reconciliation, ANN acceleration and resumable publication.
6. Source freshness, evidence expansion and scoped completeness reporting.
7. Project relationships and provenance-backed lineage.
8. Shared memory, revision-aware handoffs and appropriate workflow hooks.
9. Versioned skill discovery, refresh, application/outcome logging and evaluation.
10. Atlas, Sources controls, desktop file search and supported launcher/actions.
11. Actual MCP use from the clients I use.
12. Maintenance, monitoring, recovery and performance.

Use explicit states such as verified, partial, blocked, unsupported on this platform or intentionally disabled. A successful install, tool listing or health ping does not establish working retrieval or complete coverage.

Install appropriate document and semantic extras. Evaluate optional learned models, OCR and other capabilities against my workflows. Installing `[full]` does not demonstrate that everything works. Screen capture, session recording, login startup, public serving, tunnels and outbound scouting require their own applicable authorization; do not enable them merely because dependencies are installed.

## 5. Audit and repair source coverage

Inventory approved user-file roots, configured project locations and relevant accessible/shared sources using metadata first. Use `carto audit-files` where supported with explicit bounds. Report scanned, excluded, permission-blocked, unavailable and unvisited locations, including when inventory lookup itself is incomplete.

Distinguish:
- Eligible files missing from the graph.
- Inventory records with no extracted text.
- Text with missing embeddings.
- Changed metadata versus verified current content.
- Unsupported formats, extraction failures, truncation and size limits.
- Excluded sources and unavailable imported originals.

Do not describe 100% coverage of stored chunk IDs as coverage of the whole computer. Do not classify unvisited files as absent. Avoid system internals, dependency/cache trees, credentials, cloud placeholders and unknown external volumes. Do not expand bulk archives or crawl another user's private folders automatically.

Prioritize useful documents, slide decks, notes, code and notebooks within approved roots. Use previewed, incremental or append-only paths and inspect their actual pruning behavior. Repair changed sources only through a supported, preservation-aware workflow. If a file was indexed with an older extractor, check whether unchanged fingerprints would prevent re-extraction; do not mark the upgrade effective without testing that case.

Verify supported PPTX slide order and speaker-note association, PDF page citations, spreadsheet limits, OpenDocument extraction and code/notebook locators. Text extraction does not establish understanding of slide images, charts, handwriting, audio or video. Report missing OCR/backends and unsupported legacy formats explicitly. Retained text is not a restored original file.

## 6. Configure a measured high-performance profile

Assume substantial processing resources are available, then measure what this process can actually access: CPU cores, usable RAM, GPU type/count, available VRAM or unified memory, acceleration backend, storage speed/free space, power conditions and other workloads.

Use the fastest supported stable backend that preserves correctness. Verify real CUDA/MPS/CPU execution, rather than accepting an installed accelerator package as proof. Follow scheduler/resource allocations on shared machines. Do not assume multiple GPUs are used automatically or start concurrent writers against one graph/index.

Benchmark a representative disposable sample before a long production run. Increase supported batch/concurrency settings progressively until throughput stops improving or memory, latency, thermal or stability constraints appear. Reserve capacity for the OS, desktop and other workloads; sustained useful throughput matters more than 100% utilization. Reduce batches on allocation failures, and avoid swapping or repeated failed retries.

The v2.3 CLI exposes controls including `--device`, `--batch`, `--threads`, `--batch-delay`, `--ann-every`, `--project` and `--work-dir` on `carto index`. Confirm current help, defaults and bounds before using them. Do not invent flags or assume thread, batch and worker settings are interchangeable. Record the exact effective profile and why it was selected.

Use local SSD/NVMe capacity where practical. Estimate space for the existing index, staging/replacement, temporary artifacts, caches and recovery copies before starting. Do not move a live workspace just to optimize placement.

Separate speed tuning from retrieval-quality changes. More characters sent to an embedder do not necessarily mean more tokens are embedded: inspect tokenizer/model limits, truncation, model revision, dimensions, normalization, precision and preprocessing. Benchmark quality before changing them. Preserve compatibility contracts and never silently mix incompatible vectors or mislabel an old index as built with new settings.

## 7. Finish indexing and validate publication

Reconcile corpus IDs with the serving index and inspect interrupted builds/checkpoints. Resume a compatible build or embed missing chunks using supported incremental/project-scoped mechanisms. Keep a single controlled writer. Verify a lock's owner/process before changing it; a stale progress display alone does not prove the worker stopped.

Do not delete completed vectors, force a full rebuild, reuse manifestless vectors or change model contracts merely to obtain a clean progress bar. If a full rebuild is genuinely required, explain the compatibility reason, cost, staging/rollback method and impact; obtain approval for any destructive replacement.

Provide live status, measured throughput, remaining work, estimated completion, logs and documented safe pause/resume instructions. Monitor resource pressure and reserve disk space throughout. Avoid unsupported “pause” commands or abrupt termination.

Validate final index publication and ANN readiness. Completed embedding batches are not proof that the new index is serving. Report missing/orphaned IDs, project mismatches, model compatibility and source/vector freshness separately. Respect deliberate exclusions; do not override them to force a coverage percentage.

## 8. Verify retrieval quality and connected context

Use representative real tasks from my corpus, not only synthetic tests or demos. Cover exact filenames, vague descriptions, slide/document citations, code questions, cross-project context, duplicates/revisions, unavailable originals and excluded sources.

Check that retrieved evidence belongs to the intended project and supports the answer. Inspect source freshness, expand evidence and retain citations. Distinguish ranked candidates from exhaustive inventories. Verify both a useful positive match and an appropriate no-match/abstention case.

Inspect existing schema queries, shared-entity links and provenance-backed lineage before adding relationships. Add links only when supported by specific evidence; preserve original identities. Label discovery similarity, shared documents/entities, declared dependencies and verified runtime facts distinctly. Never manufacture connections to remove isolated nodes.

Treat equal stored hashes, equal available text, verified current-byte copies and possible revisions as different claims. Keep comparisons bounded. Do not pick the authoritative/latest version solely from names, timestamps or similarity, and never delete or merge originals as part of this task.

## 9. Verify actual assistant connections

Identify the clients I use and their existing Cartograph configuration. Update those connections to the correct interpreter, package and workspace with recoverable config edits; do not configure every installed application automatically.

For each relevant active host, verify `connection_status`, actual tool discovery and a real scoped retrieval call with its completeness receipt and corpus revision. Refresh only Cartograph when stale, without stopping an index builder or unrelated services. Clearly label CLI fallback. A fresh `carto mcp-check` process does not certify an existing host connection.

Check current support for Claude Desktop/Code, Codex, Cursor and other applicable MCP clients. Test their available read/write permissions rather than assuming all hosts expose the same tools. A read-only host must not be bypassed through CLI writers.

For ChatGPT, inspect its current official connector/plugin/tunnel and transport requirements. Local stdio is not automatically a ChatGPT web connection. Use reviewed copyable context when a direct supported connection is absent; disclose that limitation. Do not open a public listener, expose the graph, create a tunnel or weaken authentication without explicit authorization for that access.

## 10. Verify skills and agent lifecycle behavior

Refresh only already-local approved skill roots using supported catalog operations. Confirm exact instruction hashes, current source bytes and version history. Do not download, activate or execute arbitrary skills based solely on a task match or recommendation.

For representative tasks, verify the agent selects a relevant skill or explicitly abstains, reads its complete pinned instructions and applies them appropriately. When writable lifecycle tools are available, use the real task's goal/workspace consistently across `task_begin`, `skill_begin`, `task_link_skill`, application/outcome recording and `task_finish`; read back the records. Use actual evidence and honest results. Never fabricate skill use or passing tests.

Test handoff resume and stale-context detection with the correct evidence and skill versions. Preserve historical packets instead of silently replacing their meaning. Automated scenario passes do not prove real-agent judgment. Successful task logs or artifact hashes alone do not prove skill benefit; change recommendations only from qualifying verified comparative evidence.

## 11. Verify human-facing controls

Check Atlas, Sources and `carto files` where supported, packaged assets, search, saved-text previews, keyboard operation, narrow layouts and readable light/dark themes.

Keep “hide in this view” separate from assistant exclusion. Verify excluded sources cannot reappear through filename/semantic retrieval, direct expansion, source snapshots, desktop comparisons or stale result actions. Explain the scope: exclusions cannot erase previous conversations or prevent separate filesystem tools from reading files.

Install or repair an owned desktop launcher where supported and desired, without reinitializing the graph or overwriting unrelated/modified shortcuts. Verify interpreter/workspace binding, service reuse, restart behavior and unavailable originals. Check supported native actions on disposable files. Never launch scripts/macros through ordinary document-opening actions. Report unsupported platforms and untested reboot/Finder behavior honestly.

## 12. Tune maintenance, test and hand over

Inspect existing schedules before adding anything. Keep ingestion, embeddings, local skill refresh and monitoring coordinated; prevent duplicate jobs. Separate local maintenance from outbound research/scouting, which can transmit task terms. Preserve exclusions and imported retention rules. Persistent monitoring or startup additions need appropriate authorization.

Run relevant isolated regression tests, supported workflow evaluations and representative live-client checks. If code changes were required, run applicable lint, packaging and compatibility checks. Never use the real graph as a destructive test fixture.

Measure retrieval latency, embedding throughput and memory consumption before/after. Promote quality/performance changes only when supported by observed results; do not assert speedups from hardware specifications. Recheck preservation evidence and account for every intended change. Keep unfinished long jobs explicitly in progress and provide a durable handoff instead of claiming completion.

Deliver:
1. Exact installed release/commit, interpreter, workspace and active-client versions.
2. A before/after capability matrix with evidence and remaining blockers.
3. Source/text/embedding coverage, freshness and exclusion reports with clear denominators and limits.
4. Selected hardware/profile settings, measured results, remaining jobs and monitoring/resume commands.
5. Preservation comparison, verified backup locations and rollback/recovery instructions.
6. Demonstrated searches, citations, native MCP calls, skill/task records and stale-handoff behavior.
7. Working UI/launcher instructions, changed files/configurations and prioritized remaining improvements.

Complete all authorized feasible repairs. Make the system useful now, while clearly distinguishing supported and verified capabilities from missing originals, unsupported platforms, permission blocks and future work. Do not push or publish any changes without separate authorization.
