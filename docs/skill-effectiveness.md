# Evidence-gated skill recommendations

Ordinary skill outcomes and reviewer assessments remain reports. Neither can
increase recommendation scores. The optional utility layer uses a complete,
fixed paired replay suite adapted from real Cartograph workflow incidents.
Its mechanical criteria cover source freshness, handoff identity, lineage and
three test-planning scenarios. These are bounded checklist results, not a
randomized field study or authenticated proof of actor independence.

## Reproduce a comparison

Catalog the first-party `cartograph-workflow` skill and a locally available
`testing-strategy` skill, then discover and read their exact IDs and content
versions with `carto skills search` / `carto skills read`. The preparation command
requires current source-matching versions and an existing empty absolute output
directory:

```text
carto skills benchmark-prepare /absolute/empty-suite --workflow-skill-id ID --workflow-version SHA256 --testing-skill-id ID --testing-version SHA256
```

Preparation creates twelve fixed inputs: three cases per skill family, each with
a baseline and assisted arm. It does not launch agents or run arbitrary commands.
Use the same agent/model configuration and task budget for both arms, keep actors
blind to the other arm and grading key, and retain every answer. The assisted arm
receives the exact saved skill instructions. Record experimental configuration
and deviations alongside the private results. Do not publish user skill contents
or private task data accidentally.

After all twelve actors have written their required `answer.json` files:

```text
carto skills evaluate /absolute/empty-suite --request-id unique-evaluation
carto skills effectiveness
```

Native equivalents are `skill_evaluate` (explicit writer) and
`skill_effectiveness` (read-only summary). Read-only MCP hosts hide/refuse the
writer. Preparation and artifact verification require supported secure local
file operations; no unsafe platform fallback is used.

The evaluator recomputes structured decision correctness from fixed code-owned
criteria. Summary prose is retained but not semantically graded. It validates
input, instruction and output hashes, exact skill versions, all compulsory cases,
and both arms. A caller cannot supply scores, a grader command or `verified=true`.
Local artifacts still do not authenticate who produced an answer or whether an
actor followed the experimental instructions. Hand-authored unit fixtures are
not live-agent results.

## Conservative recommendation influence

Only a candidate already admitted by metadata applicability, platform and
abstention gates can receive an adjustment. The evidence must match its exact
skill ID, content version and a fixed relevant task family. Every recommendation
read regrades the retained artifacts and checks their stored digest. Source bytes
are checked again before a positive adjustment. Evidence from an old skill
version never transfers automatically to a new one or to a same-name skill.

A positive adjustment requires at least three distinct cases, positive mean
normalized paired gain, and no observed score or criterion regression. Any
baseline-correct decision becoming incorrect blocks influence, even when another
fix preserves the aggregate score; newly introduced false claims are reported
separately. It is capped at five percent
of the candidate's metadata score. Explicitly named skills retain priority.
Repeated identical rubric outcomes do not multiply the weight; case identities,
recorded pairs and unique outcomes are disclosed. Ties, insufficient cases,
regressions and unavailable/changed evidence are reported without a boost.

The journal is append-only at `~/.cartograph/skills/effectiveness.sqlite`, separate
from graph, outcome and assessment databases. Re-recording one suite does not
multiply its evidence; changing its artifacts cannot replace historical results.
All stored suites must remain available. To bound read work, more than twenty
receipts disables influence rather than silently dropping older regressions.
Corrupt journals and oversized receipts also disable influence without overwrite.

This layer does not download, execute or activate skills, infer an outcome from
instruction delivery, measure real-world task efficacy, or train a model. A
positive replay result warrants a small, local preference—not a universal claim
that a skill improves future work. Broader independent and held-out task results
are needed before strengthening the policy.

## Disable recommendation influence

Set `CARTOGRAPH_SKILL_UTILITY=0` in a process or MCP server environment to disable
all utility influence before profile or artifact reads. Metadata scores are left
unchanged. For a single CLI query:

```sh
CARTOGRAPH_SKILL_UTILITY=0 carto skills search "test strategy regression coverage"
```

`carto skills effectiveness` still reads retained history and exposes the
`influence_enabled` configuration flag; eligibility checks remain separate from
that flag. Explicit evaluation recording remains available. Unsetting the variable
re-enables the same conservative evidence gates without deleting or replacing any
history. No production environment setting is changed by installing this feature.
