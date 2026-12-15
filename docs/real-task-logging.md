# Real-task skill logging

For substantive work on a writable host, use `connection_status`, then `task_begin`
with the real goal, exact indexed project (or cwd), an existing artifact workspace,
and a stable request ID. It refreshes already-local catalog inputs and returns a
`task_id`, scoped `context`, its completeness receipt and the next action. There is
no second `task_context` call required. The task starts **open**, not successful.
Optional `required_evidence` (`--require` in the CLI) retains source, implementation
and test-candidate requirements in the scoped completeness receipt. Missing types
remain explicit; retrieving test source does not establish passing tests.

For an applicable skill, inspect its exact version, call `skill_begin` with the
same goal and workspace, then `task_link_skill(task_id, run_id, reason, request_id)`.
The skill run must have been created after the task and cannot be counted against
two tasks. The link records selection/delivery only. Record `skill_record` applied
only after actually using the instructions, and an honest outcome afterward.

Finally call `task_finish` with `succeeded`, `failed`, or `abandoned`, a concrete
summary, a new request ID and relative evidence paths. Success needs an evidence
artifact and succeeded outcomes for every linked skill. If no skill was relevant
or needed, provide `no_skill_reason`; recommendation abstention does not fabricate
an application. Failed or abandoned tasks retain unresolved skill states. A task
left unfinished remains visible through `task_runs` and `task_read`.
A failed or abandoned task can close without evidence after its workspace disappears
or is replaced; the event retains the original identity and an explicit workspace
status. Success or any artifact observation still requires the original workspace.

The CLI equivalents are:

```text
carto tasks begin "actual goal" --project "indexed project" --workspace /absolute/workspace --request-id unique-task
carto tasks link TASK_ID RUN_ID --reason "why applicable" --request-id unique-link
carto tasks finish TASK_ID --outcome succeeded --summary "observed result" --evidence report.md --request-id unique-finish
carto tasks read TASK_ID
carto tasks list
```

`task_context`, `skill_read`, `task_read`, and `task_runs` remain read-only. A
read-only server hides/refuses all task writers and performs no automatic catalog
refresh. Such agents use `task_context` and explicitly state that work is untracked;
they must not bypass the host restriction with CLI writes.

Task records live in `~/.cartograph/skills/tasks.sqlite`, separately from the graph
and the existing skill outcome journal. Snapshots and events are append-only.
Retries with the same request and payload return the original receipt, even if
sources later change; they do not certify freshness again. Conflicting retries
are rejected. Context is capped at 512 KiB; a task may link at most twenty skill
runs and record up to five bounded artifact files. No transcript scraping, skill
downloading, skill execution, automatic application claims or automatic outcome
learning is performed. Reports and artifact hashes are observations, not proof of
execution, current evidence, passing tests, or general skill efficacy.

Local catalog refresh is attempted once on writable MCP startup and at task begin,
with a shared debounce. `connection_status.catalog_refresh` reports the startup
attempt; a task stores its own attempt. Partial or failed refresh is explicit and
does not imply all skills are current. The existing nightly `carto improve` also
refreshes the local catalog. Refresh retains saved versions and never downloads or
activates instructions.

## Read-only workflow health

`carto tasks health` and native `workflow_health` summarize the latest 50 tracked
tasks (configurable up to 100). They return total/sample/omitted counts, observed
open and reported outcome states, explicit no-skill decisions, unresolved linked
skill stages, captured context limits, and the last local catalog refresh receipt.
The nightly report includes the same read-only summary after catalog refresh.

These readers never refresh, download, activate, close tasks or update rankings.
They return counts, not source text, goals or full skill instructions. Missing
history means no tracked tasks; corrupt or unreadable history returns unavailable
with unknown counts. `ok` describes readable journal observations, not task success
or skill efficacy. Partial context packets are normal bounded retrieval results,
not failed tasks. Untracked-agent adoption and current source freshness remain
unknown. Task and skill journals have separate read snapshots, so the report
explicitly disclaims atomic observations across those journals.

Artifact-backed task success currently requires POSIX descriptor-pinned file
access (Linux/macOS). On unsupported platforms, task start/read/link and honest
no-artifact failed/abandoned closure remain available; artifact observations fail
explicitly rather than bypassing their path-safety requirements.

The `attention` section exposes at most 20 open/unknown task IDs and 20 linked
skill runs needing inspection, with independent omission counts. Task entries
include captured evidence freshness states and truncation counts over at most 50
chunks. Skill entries include the recorded skill ID/version and observed lifecycle
stage, or explicitly unavailable pins. These references support `task_read` and
`skill_run`; they do not close tasks, check installed skill bytes, revalidate source
files, authenticate a recorded pin, or establish that a reported outcome passed.
Goals, source bodies and skill instructions are omitted. A partial packet alone
does not place a finished task on the task attention list.

Noncompact task-context completeness receipts include bounded `follow_up`
suggestions: retrieve missing candidate types in the same actual scope with a larger budget or bounded targeted query, validate
changed/unavailable cited sources, and expand a truncated source using its exact
saved handle and hash precondition. At most three suggestions are returned;
compact receipts omit them to preserve strict token budgets. Suggestions never
execute tools or authorize writes. Agents must judge task relevance and verify
actual test execution; merely receiving every evidence type is insufficient.

If skill-journal reading fails, attention explicitly marks it unavailable and uses null skill entries/omission count rather than presenting an empty successful result. Real captured freshness labels (`current`, `changed`, `unavailable`, `unverified`) remain distinct.
