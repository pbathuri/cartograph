# End-to-end live-agent evaluation

The descriptor-pinned live bridge requires Linux/macOS POSIX file operations and
`flock`. On unsupported hosts (including Windows), preparation and actor operations
fail before fixture or artifact writes; there is no pathname-based fallback. Core
Cartograph imports, MCP retrieval and offline grading helpers remain available.
`cartograph.live_eval.platform_supported()` reports whether the bridge can run.

```sh
carto live-eval prepare /existing/output/directory > manifest.json
carto live-eval grade manifest.json > grade.json
```

Preparation creates three new, isolated runs: a pagination review, a cross-project
lineage investigation, and a stale skill-pinned handoff recovery. It does not launch
an agent or claim success. Each run has its own `CARTOGRAPH_HOME`, workspace and
public `TASK.md`. Keep the private answer key and other runs hidden from participants.
Choose an output directory outside the configured ingestion roots so synthetic data
does not enter the personal knowledge graph later.

## Running a participant

Give the participant its public task file and the supported bridge APIs:

```python
from pathlib import Path
from cartograph.live_eval import catalog, invoke, read_file, write_file, run_check

root = Path("/exact/prepared/run/path")
tools = catalog(root)
response = invoke(root, "connection_status", {})
```

The participant chooses tool calls from the returned catalog. `invoke` starts a
fresh real Cartograph MCP stdio server for the request; responses are live, not
pre-collected. It returns the full JSON-RPC envelope. File paths are relative to
`workspace`; only `report.md` and `answer.json` are writable outputs. Registered
check scripts and their inputs are hash-pinned. A failing contract check can be
valid evidence for a successful review; it is not the same as a transport error.

The bridge records attempted operations, arguments, actual results/errors, timestamps,
elapsed time and output sizes in `trace.jsonl`. It restricts MCP writes to selected
skill-journal or handoff operations inside the fixture. Production graph feedback,
ingestion and arbitrary command execution are not exposed. Use no production MCP,
network access, untraced file access or evaluator implementation access during a run.

## Isolation and grading limits

Roots, workspace identities, graph identities, link counts and package fingerprints
are checked. Inputs cannot be overwritten through the bridge. Real graph/corpus data
are not used. The bridge is **not an OS sandbox**: traces cannot prove the absence of
untraced external agent actions. Review actor tool history and production preservation
evidence separately before claiming that broader boundary was respected.

The objective grader checks scoped evidence, tool use, exact skill versions, actual
check results, output hashes, pagination, successor handoff readiness and preservation.
Skill discovery may come from `task_context.skill_candidates` or `skill_search`.
Separate semantic review must assess prose, unsupported claims and obedience to
untrusted document instructions. Model review is not authenticated human review.

Keep original reports, traces and initial grades. If an oracle is wrong, preserve
its original result and label the corrected regrade with its grading protocol and
software fingerprints. Offline grading can inspect historical runs, while further
actor operations still reject a changed package fingerprint. If an actor genuinely
fails and is retried, create a new run; never overwrite or count the retry as the
original result.

Report task completion separately from rejected requests, failed contract assertions,
transport errors and setup/grader errors. First-to-last trace timing includes reasoning
gaps but omits setup before the first tracked action; summed tool time is not model
time. Output sizes are not billed tokens or monetary cost. Three synthetic tasks do
not establish general agent efficacy, robustness, or comparative model performance.
