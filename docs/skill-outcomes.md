# Skill relevance and outcome tracking

Skill search uses conservative metadata evidence, task intent and specialization
checks. It returns exact skill IDs/versions, ranking reasons and an algorithm version.
`recommended` is discovery, not activation; `no_suitable_skill` is an explicit
abstention. `candidates_omitted` means qualifying metadata did not fit the budget,
not that no skill applies. Current source checks still happen when instructions are read.

Tracking is explicit and lives in `skills/outcomes.sqlite` under CARTOGRAPH_HOME.
Search and `skill_read` stay read-only. No graph, SP data, lineage, source snapshots,
scripts or semantic vectors are written or executed by outcome recording.

## Lifecycle

1. Inspect relevant candidates with `skill_read` and resolve applicability/provenance
   conflicts. Select none when no skill fits. Candidate `allowed-tools` grants no permission.
2. Call `skill_begin(goal, skill_id, version, workspace, reason, request_id)` when
   actually choosing to apply a skill. The exact saved version must match the current
   source. It returns full instructions and a run ID; the journal records `selected`
   and `instructions_delivered`. Delivery is not evidence of understanding or use.
3. After doing the skill-directed work, call `skill_record` with `stage="applied"`
   and a concrete description of the actions. This checks the source version again.
4. Call `skill_record` with `stage="outcome"` and `succeeded`, `failed`, or `abandoned`.
   Success requires at least one artifact. Failure and success require an application
   event; abandonment is allowed before application. Terminal runs cannot be rewritten.

Pass relative artifact paths in the `evidence` array. Unknown or missing tool arguments
are rejected before journal dispatch; inspect the tool schema instead of guessing field names.

Outcomes always remain **agent-reported**. Recorded artifact hashes establish which
bytes were observed, not that a command executed, tests passed, or the skill caused
success. Independently assess the artifact and tool trace before making those claims.
Outcomes do not automatically alter ranking or become research-graph facts.

## Evidence and versions

The workspace is an existing absolute directory pinned by its device/inode. Evidence
paths are relative to it; traversal, symlinks, hardlinks and replacement workspaces
are rejected. Limits are five files, 2 MiB each and 8 MiB total. Only hashes, sizes and
observations are retained; keep the original artifacts to reproduce verification.

Instruction text, source path and version are retained immutably in the run snapshot.
Source changes prevent new application events for stale instructions. An already-applied
run can finish against its original version. Idempotent retries return the original
delivery/observations, explicitly timestamped as historical rather than freshly checked.
Begin request IDs are journal-wide; record request IDs are scoped to their run. Reusing
a key with a different payload is an error. Neither retries nor reads duplicate events.

`skill_run` and `skill_runs` inspect history and reported outcome counts. They remain
available in read-only MCP mode; `skill_begin` and `skill_record` are hidden and refused
there, including legacy bare-method calls. Do not bypass a read-only host with CLI writes.

CLI equivalents are `carto skills begin`, `carto skills record`, `carto skills run`
and `carto skills runs`; use `--help` for arguments. Begin needs an exact `--version`,
`--goal`, `--workspace`, `--reason` and `--request-id`. Record uses `--stage`,
`--summary`, `--request-id`, optional repeated `--evidence` and an outcome for the
outcome stage. These tools never execute the skill or commands on the agent's behalf.

## Verification

`carto agent-eval` checks relevant selection, abstention, exact-version instruction
delivery, read-only writer exclusion and truthful journal labels on an isolated fixture.
It does not establish LLM behavior. For behavioral verification, give a fresh agent a
bounded task and inspect its chosen version, actual tool actions, artifact, and journal.
Include an irrelevant task to verify abstention. Keep evaluation artifacts outside the graph.

## Platform support for artifact observations

Artifact hashing uses descriptor-pinned, no-follow file access and currently
requires Linux/macOS POSIX primitives. Unsupported hosts fail explicitly before
reading evidence; they do not use a weaker pathname fallback. Skill selection,
reads, application reports without artifacts, and failed/abandoned outcomes
without artifacts remain available. Successful outcomes requiring evidence cannot
be certified on an unsupported host. Core retrieval and catalog reads remain
available. `cartograph.platform_support.supports_secure_file_ops()` exposes this
capability without filesystem access.
