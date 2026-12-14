# Paired skill replay evaluations

The fixed `paired-workflow-replay-v1` evaluator compares six sanitized scenarios
adapted from real Cartograph workflow incidents. Three exercise scoped context,
source freshness, stale handoffs and lineage completeness using the first-party
`cartograph-workflow` skill. Three exercise catalog, task-journal and incremental
index test planning using an already-installed `testing-strategy` skill.

Each scenario has a control arm and a skill-assisted arm. Both receive the same
facts, task and decision questions. Only the assisted arm receives the exact
saved skill instructions. Use independent actors with the same model, effort
and budget. Give each actor only its assigned `task.json` and the accompanying
`skill.md` when present; it writes only `answer.json`. Do not expose other arms or
the grader's expected decisions. This is an experimental control, not an
instruction to bypass normal production workflow policy.

`prepare_suite(root, skills)` requires an empty existing absolute directory and
the two exact skill ID/version/text records. It validates each instruction hash
and skill name, creates all twelve inputs before actors run, and records fixed
case and input hashes. Preparation pins directory handles, uses exclusive no-follow
creation, revalidates root/child identity, and leaves partial owned output for
inspection on failure rather than deleting possibly replaced paths. Reads also
traverse pinned directory handles. Preparation never copies production graph data. Vendor
skill text belongs only in private evaluation directories, not release fixtures.

`verify_suite(root)` reads every arm and mechanically scores the fixed Boolean
decisions. Missing arms, altered task inputs, changed instruction versions,
malformed answers, aliases and oversized files fail closed. A caller-supplied
`verified` flag or score is not accepted. All ties and regressions are retained.
The freeform summary is preserved but is not semantically graded. Input and
answer hashes let an evidence consumer regrade the same artifacts before use.

Preparation and verification currently require POSIX ownership and no-follow
file operations. Unsupported platforms fail explicitly rather than claiming
that unavailable checks succeeded. The harness is not an operating-system
sandbox and does not authenticate actor independence or prevent the local owner
from manufacturing answers. Keep actors away from expected keys and review their
recorded behavior separately.

These are bounded checklist replays, not randomized field evidence. A ceiling
score in both arms does not demonstrate that skills are useless; it means this
suite did not establish incremental benefit. General skill efficacy, changes in
cost or latency, actual implementation quality, and long-term workflow outcomes
need additional task-specific evaluations. Recommendation adjustments must stay
limited to exact current skill versions, the measured family, and sufficiently
supported gains without observed regressions.
