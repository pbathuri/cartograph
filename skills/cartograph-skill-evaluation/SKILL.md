---
name: cartograph-skill-evaluation
description: Evaluate whether versioned skills improve Cartograph-backed tasks using paired task replays, fixed checks and evidence-gated recommendation updates. Use for skill effectiveness audits, not ordinary task completion.
metadata:
  version: "2.1.0"
---

# Evaluate skill usefulness

Start from a real task failure or uncertainty. A successful logged run establishes observed use, not incremental benefit from its skill.

Before actors run, freeze the task input, exact skill bytes/version, answer format and objective checks. Compare the same task without the skill and with it, under equivalent tool access, model conditions and resource limits. Keep the grader and expected answers out of actor inputs. Record all cases, including ties, regressions, missing answers and failures; do not select only favorable runs.

Use existing deterministic checks for correctness, preservation, false claims and meaningful task requirements. Separate replay evidence from live production behavior, and mechanical verification from human or statistical validation. Record hashes for input, output, skill and evaluator versions. A caller-supplied success or verified flag is not evidence.

Promote a recommendation only when the installed evaluator rechecks the artifacts and the evidence meets its minimum paired-case and no-regression criteria. Keep influence small and scoped to the tested task family and exact skill version. Preserve metadata applicability gates, explicit user choices and abstention. Evidence for an older or changed skill cannot silently transfer to a new version.

If the comparison is tied, incomplete or adverse, retain that result and leave ranking unchanged. Explain sample size, observed differences and remaining uncertainty. A small replay set does not establish general skill efficacy. Do not train recommendations directly from agent-reported outcomes, activate skills automatically or download additional skills as a side effect.

Keep personal task inputs, graph data and local evidence journals out of public releases. Publish portable instructions, reproducible sanitized cases, evaluation code and candid aggregate findings. Re-evaluate revised instruction bytes before claiming their measured benefit.
