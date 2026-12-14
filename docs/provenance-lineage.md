# Provenance-backed lineage

This first stage stores explicit, source-backed declarations in
`<graph filename>.lineage.sqlite`. It never changes the main graph, source files,
source-snapshot sidecar, imported SP records or semantic vectors. Native MCP
exposes only `lineage_query` and `lineage_evidence`; publishing is an explicit CLI action.

Supported relationships:

- `PRODUCES_ARTIFACT`: a source file declares production of an artifact/schema resource.
- `CONSUMES_SCHEMA`: a source file declares consumption of a project-owned schema resource.
- `TESTS_SYMBOL`: a test source declares an association with a symbol in another file.

All have `assertion_status=declared` and `runtime_status=unverified`. Validation
establishes exact source bytes, line ranges and project identity. It does not prove
the assertion's semantics, production execution, schema compatibility, test success,
coverage or transitive change impact. Review the quoted code before drawing conclusions.

## Publish

```sh
carto lineage-import manifest.json
carto lineage-import manifest.json --apply
```

The first command validates without creating a sidecar. The second publishes one
manifest atomically. Repeating identical input is a no-op. Reusing a manifest ID
publishes a new immutable revision; it supersedes only that manifest's active head.
Publishing an empty `assertions` array retires its active declarations while keeping
all previous assertions, raw evidence bytes and evidence IDs available.

Manifest version 1 uses the following shape (replace illustrative values with exact
indexed projects, real relative paths, full-file SHA-256 and literal line excerpts):

```json
{
  "schema_version": 1,
  "manifest_id": "shared-contract",
  "assertions": [{
    "id": "reader-consumes-schema",
    "relation": "CONSUMES_SCHEMA",
    "source": {"project": "reader", "path": "src/read.py"},
    "target": {"project": "producer", "path": "schema.json", "kind": "schema"},
    "evidence": [{
      "start_line": 10,
      "end_line": 12,
      "sha256": "FULL_FILE_SHA256",
      "quote": "EXACT_NORMALIZED_LINES_10_THROUGH_12"
    }]
  }]
}
```

Targets use kind `artifact`, `schema`, or `symbol`; symbol targets additionally require
`symbol`. Sources are always relative to the registered project root. Targets default
to the same kind of root. For nested package projects, optional target
`"scope": "repository"` selects the nearest validated Git ancestor (at most eight
parents), while retaining the original project registration. This requires local Git
and a valid repository marker; arbitrary roots, `..`, absolute paths and symlink escapes
are rejected. Schema/symbol targets must exist; an artifact may not yet exist and is
then explicitly unverified. Imported/protected projects are rejected on either endpoint.

Limits: 100 assertions, four evidence ranges per assertion, 100 lines per range,
12,000 excerpt characters per assertion, 2 MiB per source/target and 8 MiB of unique
captured bytes per manifest. CLI manifest JSON is limited to 2 MiB. Changes during
validation reject publication. No missing source is silently removed or replaced.

## Query and interpret

```sh
carto query schema --view lineage
carto query lineage cartograph --relation CONSUMES_SCHEMA --limit 1
carto query lineage project_context_engine --resource-project project_context_engine \
  --resource-scope repository --resource-path config/user_direction.yaml
carto query lineage-evidence 1 --project cartograph
```

Native equivalents are `graph_schema(view="lineage")`, `lineage_query(...)` and
`lineage_evidence(...)`. Use exact returned assertion IDs and project names. Query scope
includes direction, relation filters, resource owner/path/root scope and history mode.
Follow cursors to exhaustion; a page is not a complete inventory. Cursors bind the
main graph and lineage revisions and reject mixed revisions. Resource identity includes
the root scope: project-relative and repository-relative paths are not interchangeable.

Task packets expose a `lineage_context` query handle when a sidecar exists. Existing
project similarity/shared-entity links remain discovery hints and do not become lineage.
An empty result means no matching published declarations, not no dependency in reality.

`lineage_evidence` returns retained quotes plus current source/target hash observations.
Historical endpoint names continue to scope old evidence after registration changes.
Changed/unavailable bytes do not erase history. Freshness checks are bounded by an
8 MiB per-query budget; exhausted checks remain unknown. Evidence windows may be
truncated to the requested JSON budget, with explicit receipts. Keep the lineage sidecar
with graph backups. `carto agent-eval` replays the core native protocol scenarios on fixtures;
a separate live-agent exercise is still needed to assess interpretation.
