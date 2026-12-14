# Revision-aware handoffs and selective context

`handoff_create` captures an internally retrieved project task packet, evidence
handles, exact skill versions and full instructions, unresolved questions and
agent-reported test results. Optional `lineage_ids` retain scoped assertion quotes
and manifest identities. Only a graph-specific handoff sidecar is written.

`handoff_resume` rechecks the graph/project identity, graph/source/lineage/index
revisions, source bytes and pinned skill versions. It also checks lineage source
and target observations. `ready` means the saved selected evidence revalidated;
it never means exhaustive evidence, correct conclusions or passing tests.
`needs_refresh` includes explicit reasons and preserves the original packet.
Reconcile those reasons using current scoped queries and current skill instructions;
create a new handoff with a new request ID rather than rewriting history. Include
the old ID in the new summary when continuing a previous handoff.

CLI: `carto handoff create PROJECT --goal TEXT --summary TEXT --request-id KEY`.
Use repeated `--skill ID@SHA256`, `--lineage-id ID`, `--question` and `--test-result`
when relevant. `carto handoff read ID` reads the original; `carto handoff resume ID`
returns exit 2 when refresh is required. New request keys cannot silently reuse a
different task. Read-only MCP exposes read/resume but refuses creation.

## Reversible aliases

`carto aliases set KIND ALIAS CANONICAL --reason TEXT --evidence TEXT --request-id KEY`
records an explicit association between existing identities. It does not merge,
rename, delete or move graph/SP records. Cycles and conflicting active mappings
are rejected. `carto aliases retire` appends a retirement; history remains.

Native `alias_resolve` and `alias_list` are read-only. Always inspect the declared
association, its evidence and identity state before choosing a canonical query.
No automatic duplicate merging or automatic query redirection is performed.

## Outcome assessments

`skill_assess` records a separate reviewer report against a terminal skill run,
exact skill version and original outcome artifact hashes. A pass requires passing
criteria and unchanged available original artifacts. `skill_assessments` reads the
reports. CLI equivalents are `carto skills assess REPORT.json` and
`carto skills assessments RUN_ID`.

Reports remain `reviewer_reported`; reviewer identity and independence are not
authenticated. The API executes no tests and does not rewrite outcomes or train
ranking. Independently inspect artifacts and observed executions before claiming
verification or skill efficacy.

## Selective intake and indexing

Selective file intake currently requires POSIX directory handles and no-follow
opens (Linux/macOS). Unsupported hosts, including Windows, reject both preview
and apply before reading selected files or writing the graph. This restriction
does not apply to ordinary ingestion, querying or semantic indexing.

`carto ingest-selected --project NAME --root DIRECTORY --file RELATIVE_PATH` is
a bounded preview, not a crawl. Add `--apply` to append the selected text/code,
notebook or PDF files. No raw trajectories, checkpoints, binary datasets or ZIP
collections are accepted. Existing project roots cannot be reassigned; existing
files with changed hashes reject the batch. Existing rows remain unchanged.
New external projects are protected from automatic pruning. Explicit future
intakes may append files to those projects; SP imports remain protected separately.

`carto index --project NAME --work-dir EXISTING_DIRECTORY --batch 32 --threads 2
--batch-delay 0.1 --ann-every 0` embeds missing chunks only for explicitly selected
projects, retaining existing published rows. Global coverage may remain partial.
The final ANN accelerator still processes the combined index; `--ann-every 0`
disables intermediate builds, not the final one. Set BLAS thread environment limits
before launching Python when CPU usage must also be bounded for ANN construction.

External staging never relocates the graph. It requires a mounted existing work
directory, owned checkpoint markers and matching device identities. Publication
copies and verifies the completed index into a local staging directory, verifies
an external backup of the old index, then swaps locally. Interrupted builds retain
checkpoints and the old publication. An unavailable drive, graph revision change,
failed final ANN or insufficient local reserve prevents publication.

Legacy indexes without an embedding manifest require explicit
`--allow-legacy-reuse` for external work, after a separate compatibility check.
A sample is evidence of sampled compatibility, not proof of all embedding content.
Never use `--full` for a selective build. Keep raw data untouched and choose small,
relevant source/configuration/documentation/result-summary inputs.
