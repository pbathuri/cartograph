"""Repeatable MCP workflow contract evaluations against a disposable graph.

These are deterministic tool replays, not a measurement of an LLM's judgment.
No live graph, user config, model, or skill catalog is read or changed.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import selectors
import queue
import threading
import sqlite3
import subprocess
import sys
import tempfile
import time


_THREADED_PIPE_READ = os.name == "nt"


def _snapshot(path: Path) -> tuple[str, str]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        logical = hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest(), logical


def _seed(root: Path) -> dict:
    from .storage import Store

    if root.resolve() != Path(os.environ["CARTOGRAPH_HOME"]).resolve():
        raise ValueError("Fixture home must match the isolated subprocess environment")
    store = Store(root / "graph.sqlite")
    projects = {}
    for name in ("active", "neighbor", "SP archive"):
        folder = root / "sources" / name
        folder.mkdir(parents=True)
        projects[name] = store.upsert_project(name, str(folder))
    anchors = []
    for project, filename in (("active", "transport.py"), ("active", "tests/test_transport.py"),
                              ("neighbor", "consumer.py"), ("SP archive", "historical.md")):
        path = root / "sources" / project / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        text = "Context transport retry implementation and regression checks. " + "Evidence boundary. " * 90
        path.write_text(text, encoding="utf-8", newline="\n")
        digest = hashlib.sha1(path.read_bytes()).hexdigest()
        fid = store.upsert_file(projects[project], str(path), path.suffix, digest)
        store.add_chunks(fid, [text, "Adjacent transport context.", "Final timeout edge case."], ["L1", "L2", "L3"])
        with store.cursor() as db:
            cid = db.execute("SELECT id FROM chunks WHERE file_id=? ORDER BY ordinal LIMIT 1", (fid,)).fetchone()[0]
        anchors.append({"project": project, "file_id": fid, "chunk_id": cid, "hash": digest, "path": str(path)})
    # Unavailable original is preserved as indexed evidence, not deleted.
    Path(anchors[-1]["path"]).unlink()
    # A changed original still has its old, explicit indexed identity.
    Path(anchors[2]["path"]).write_text("Changed consumer implementation", encoding="utf-8", newline="\n")
    with store.cursor() as db:
        db.execute("INSERT INTO entities(id,kind,name) VALUES(1,'package','pypi/context')")
        for anchor in anchors:
            db.execute("INSERT INTO mentions VALUES(1,?,'IMPORTS',1,?,0.9,'imports',1,2)",
                       (anchor["file_id"], anchor["chunk_id"]))
    store.add_edge(projects["active"], "PROJECT_SIMILAR", projects["neighbor"], '{"w":0.8}')
    store.add_edge(projects["SP archive"], "PROJECT_SHARES_ENTITY", projects["active"], '{"via":["pypi/context"]}')
    store.add_edge(projects["active"], "PROJECT_COACTIVE", projects["SP archive"], '{"w":0.4}')
    # Declarative lineage fixture: actual source bytes, no executed build or test claim.
    from .lineage_store import import_lineage
    source_root = root / "sources"
    files = {("active", "builder.py"): 'write_schema("schema.json")\n',
             ("active", "schema.json"): '{"fields": ["value"]}\n',
             ("neighbor", "consumer.py"): 'def load():\n    return read_schema("schema.json")\n',
             ("neighbor", "test_consumer.py"): 'from consumer import load\nassert load()["value"]\n'}
    for (project, name), text in files.items():
        (source_root / project / name).write_text(text, encoding="utf-8", newline="\n")
    def assertion(key, relation, project, filename, target):
        raw = (source_root / project / filename).read_bytes()
        return dict(id=key, relation=relation, source=dict(project=project, path=filename), target=target,
                    evidence=[dict(start_line=1, end_line=len(raw.decode().splitlines()),
                                   sha256=hashlib.sha256(raw).hexdigest(), quote="\n".join(raw.decode("utf-8").splitlines()))])
    schema = dict(project="active", path="schema.json", kind="schema")
    import_lineage(store, dict(schema_version=1, manifest_id="evaluation", assertions=[
        assertion("producer", "PRODUCES_ARTIFACT", "active", "builder.py", schema),
        assertion("consumer", "CONSUMES_SCHEMA", "neighbor", "consumer.py", schema),
        assertion("test", "TESTS_SYMBOL", "neighbor", "test_consumer.py",
                  dict(project="neighbor", path="consumer.py", kind="symbol", symbol="load"))]), apply=True)
    from .skill_catalog import sync_catalog, search_skills
    from .skill_outcomes import begin_skill, record_skill
    skill_root = root / "fixture_skills"
    skill_root.mkdir()
    for name, description in (("retry-audit", "Audit API retry timeout behavior and regression tests."),
                              ("azure-deploy", "Deploy applications to Azure cloud.")):
        folder = skill_root / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\nInspect the declared task scope.\n", encoding="utf-8", newline="\n")
    sync_catalog([str(skill_root)])
    item = search_skills("retry timeout", max_tokens=2000)["skills"][0]
    run = begin_skill(goal="retry timeout", skill_id=item["id"], version=item["version"],
                      workspace=str(source_root / "active"), reason="Fixture matches retry audit scope",
                      request_id="fixture-begin")
    record_skill(run["run_id"], stage="outcome", outcome="abandoned", summary="Fixture delivery only; no application claimed",
                 request_id="fixture-abandon")
    from .handoffs import create_handoff
    from .aliases import set_alias
    handoff_sources = {}
    for name in ("handoff-current", "handoff-stale"):
        folder = source_root / name
        folder.mkdir()
        path = folder / "example.py"
        body = "handoff boundary original evidence\n"
        path.write_text(body, encoding="utf-8", newline="\n")
        pid = store.upsert_project(name, str(folder))
        fid = store.upsert_file(pid, str(path), ".py", hashlib.sha1(path.read_bytes()).hexdigest())
        store.add_chunks(fid, [body], ["L1"])
        handoff_sources[name] = path
    handoffs = {name: create_handoff(store, project=name, goal="handoff boundary", summary="Synthetic resume fixture",
                                    request_id=name, max_tokens=2400)["handoff_id"] for name in handoff_sources}
    handoff_sources["handoff-stale"].write_text("later source bytes\n", encoding="utf-8", newline="\n")
    set_alias(store, kind="project", alias="neighbor", canonical="active", reason="Synthetic association fixture only",
              evidence=["Not a real-world identity claim"], request_id="fixture-alias")
    return {"anchors": anchors, "skill": item, "skill_run_id": run["run_id"], "handoffs": handoffs}


class _Client:
    """Small bounded stdio client; executes only our known local server command."""

    def __init__(self, env: dict, timeout: float):
        self.deadline = time.monotonic() + timeout
        self.process = subprocess.Popen([sys.executable, "-m", "cartograph.mcp_server", "--read-only"],
                                        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=0)
        self.selector = None
        self._reader = None
        self._reader_stop = threading.Event()
        if _THREADED_PIPE_READ:
            # Windows selectors accept sockets, not subprocess pipe handles.
            self._blocks = queue.Queue(maxsize=2)
            self._reader = threading.Thread(target=self._read_pipe, daemon=True)
            self._reader.start()
        else:
            self.selector = selectors.DefaultSelector()
            self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.buffer = b""
        self.sequence = 0
        self.trace = []

    def _read_pipe(self):
        while not self._reader_stop.is_set():
            try:
                block = os.read(self.process.stdout.fileno(), 65536)
            except (OSError, ValueError):
                block = b""
            while not self._reader_stop.is_set():
                try:
                    self._blocks.put(block, timeout=0.05)
                    break
                except queue.Full:
                    continue
            if not block:
                return

    def close(self):
        self._reader_stop.set()
        if self.selector is not None:
            self.selector.close()
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        if self._reader is not None:
            self._reader.join(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()

    def request(self, method: str, params: dict | None = None) -> dict:
        self.sequence += 1
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params or {}}
        self.process.stdin.write((json.dumps(request) + "\n").encode())
        while b"\n" not in self.buffer:
            remaining = min(15, self.deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError(f"MCP evaluation timed out at {method}")
            if self.selector is None:
                try:
                    block = self._blocks.get(timeout=remaining)
                except queue.Empty as exc:
                    raise TimeoutError(f"MCP evaluation timed out at {method}") from exc
            else:
                if not self.selector.select(remaining):
                    raise TimeoutError(f"MCP evaluation timed out at {method}")
                block = os.read(self.process.stdout.fileno(), 65536)
            if not block:
                raise RuntimeError("MCP server exited without a response")
            self.buffer += block
            if len(self.buffer) > 2_000_000:
                raise ValueError("MCP evaluation response exceeded its size bound")
        line, self.buffer = self.buffer.split(b"\n", 1)
        response = json.loads(line)
        if response.get("id") != self.sequence or "error" in response:
            raise ValueError(f"Invalid MCP response for {method}: {response}")
        self.trace.append({"method": method, "tool": (params or {}).get("name")})
        return response["result"]

    def call(self, name: str, args: dict | None = None, *, expect_error: bool = False) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": args or {}})
        if expect_error:
            if result.get("isError") is not True:
                raise ValueError(f"{name} accepted an invalid request")
            return result
        if result.get("isError"):
            raise ValueError(f"{name}: {result['content'][0]['text']}")
        return json.loads(result["content"][0]["text"])

    def initialized(self):
        self.process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.trace.append({"method": "notifications/initialized", "tool": None})


def _pages(client: _Client, tool: str, args: dict, key: str, expected: int) -> list[dict]:
    records, cursor, revision = [], None, None
    for _ in range(20):
        page = client.call(tool, {**args, "limit": 1, "max_tokens": 4000,
                                  **({"cursor": cursor} if cursor else {})})
        if revision is None:
            revision = page["revision"]
        if page["revision"] != revision or page["matched_count"] != expected:
            raise ValueError("Pagination changed revision or expected fixture count")
        if page["returned_count"] != len(page["items"]) or not page["items"]:
            raise ValueError("Pagination returned inconsistent counts or made no progress")
        if page["completeness"] != "partial":
            raise ValueError("A partial page incorrectly claimed whole-query completeness")
        records.extend(page["items"])
        if not page["has_more"]:
            if page["next_cursor"] is not None or len(records) != expected:
                raise ValueError("Pagination stopped before exhausting the fixture inventory")
            if len({row[key] for row in records}) != expected:
                raise ValueError("Pagination repeated records")
            return records
        if not page["next_cursor"] or page["next_cursor"] == cursor:
            raise ValueError("Pagination continuation did not advance")
        cursor = page["next_cursor"]
    raise ValueError("Pagination exceeded the fixture's page bound")


def _exercise(client: _Client, fixture: dict, check) -> None:
    from .capabilities import packet_issues

    initialized = client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                 "clientInfo": {"name": "cartograph-workflow-eval", "version": "1"}})
    check("initialize", initialized.get("serverInfo", {}).get("name") == "cartograph")
    client.initialized()
    tools = {tool["name"]: tool for tool in client.request("tools/list")["tools"]}
    required = {"connection_status", "graph_schema", "project_connections", "entity_evidence", "expand_evidence",
                "task_context", "skill_search", "skill_read", "skill_catalog_status"}
    check("current_tool_contract", required <= tools.keys() and
          "required_evidence" in tools.get("task_context", {}).get("inputSchema", {}).get("properties", {}))
    check("read_only_tools", all(tool["annotations"]["readOnlyHint"] is True for tool in tools.values()))
    check("skill_journal_writers_hidden", "skill_begin" not in tools and "skill_record" not in tools)
    found = client.call("skill_search", {"query": "retry timeout", "max_tokens": 2000})
    check("skill_relevance_exact_version", found["decision"] == "recommended" and
          found["skills"][0]["version"] == fixture["skill"]["version"])
    abstain = client.call("skill_search", {"query": "What is 2 plus 2?"})
    check("skill_relevance_abstains", abstain["decision"] == "no_suitable_skill" and not abstain["skills"])
    saved = client.call("skill_read", {"skill_id": fixture["skill"]["id"], "version": fixture["skill"]["version"]})
    check("skill_full_instructions_current", bool(saved["text"]) and
          saved["source_observation"]["selected_version_matches_source"] is True)
    journal = client.call("skill_run", {"run_id": fixture["skill_run_id"]})
    check("skill_delivery_not_application", journal["outcome"] == "abandoned" and
          journal["assessment"] == "agent_reported" and not any(e["stage"] == "applied" for e in journal["events"]))
    current = client.call("handoff_resume", {"handoff_id": fixture["handoffs"]["handoff-current"]})
    stale = client.call("handoff_resume", {"handoff_id": fixture["handoffs"]["handoff-stale"]})
    check("handoff_selected_evidence_ready", current["state"] == "ready")
    check("handoff_stale_source_blocks_resume", stale["state"] == "needs_refresh" and
          "original evidence" in json.dumps(stale["handoff"]["task_packet"]))
    alias = client.call("alias_resolve", {"kind": "project", "name": "neighbor"})
    check("alias_is_declared_not_merged", alias["state"] == "declared" and alias["canonical"] == "active"
          and alias["statement_truth"] == "unverified")
    assessments = client.call("skill_assessments", {"run_id": fixture["skill_run_id"]})
    check("missing_assessment_is_not_verified_success", assessments["total"] == 0)
    status = client.call("connection_status")
    check("connection_build_and_contract", status["state"] == "current" and status["contract_version"] == 1 and
          status["startup_source_fingerprint"] == status["installed_source_fingerprint"] and
          status["task_receipt_version"] == 1 and status["graph_schema_version"] == 1)
    schema = client.call("graph_schema")
    check("discovery_not_dependency", schema["registry"]["discovery"]["semantics"] == "discovery_not_dependency")
    check("unsupported_lineage_explicit", schema["registry"]["future"]["available"] is False)
    check("declared_lineage_schema", schema["registry"]["lineage"]["semantics"] ==
          "source_backed_declarations_not_runtime_verification")
    lineage = _pages(client, "lineage_query", {"project": "active"}, "assertion_id", 2)
    check("lineage_cross_project_pagination", {item["relation"] for item in lineage} ==
          {"PRODUCES_ARTIFACT", "CONSUMES_SCHEMA"})
    proof = client.call("lineage_evidence", {"assertion_id": lineage[0]["assertion_id"], "project": "active"})
    check("lineage_evidence_not_runtime_proof", proof["assertion_status"] == "declared" and
          proof["provenance_status"]["source_freshness"]["state"] == "current" and
          proof["receipt"]["runtime_verified"] is False and bool(proof["evidence"][0]["quote"]))
    tests = client.call("lineage_query", {"project": "neighbor", "relations": ["TESTS_SYMBOL"]})
    check("lineage_tests_not_execution", tests["matched_count"] == 1 and
          tests["items"][0]["runtime_status"] == "unverified")
    _pages(client, "project_connections", {"project": "active", "direction": "both"}, "edge_id", 3)
    check("connection_pagination", True)
    records = _pages(client, "entity_evidence", {"entity_kind": "package", "entity_name": "pypi/context"},
                     "file_id", 4)
    check("entity_pagination", True)
    scoped = client.call("entity_evidence", {"entity_kind": "package", "entity_name": "pypi/context",
                                            "project": "SP archive"})
    check("archived_scope", scoped["matched_count"] == 1 and scoped["items"][0]["project_name"] == "SP archive")
    for anchor, state in zip(fixture["anchors"], ["current", "current", "changed", "unavailable"]):
        expanded = client.call("expand_evidence", {"chunk_id": anchor["chunk_id"], "project": anchor["project"],
                                                   "expected_file_hash": anchor["hash"], "before": 0, "after": 1})
        check("source_" + state + "_" + str(anchor["file_id"]), expanded["source_freshness"]["state"] == state)
        check("window_not_whole_file_" + str(anchor["file_id"]),
              expanded["receipt"]["complete_within_requested_window"] is True and
              expanded["receipt"]["covers_entire_file"] is False and expanded["text_origin"] == "indexed_snapshot")
    anchor = fixture["anchors"][0]
    for name, args in (
        ("expand_evidence", {"chunk_id": anchor["chunk_id"], "project": "active", "expected_file_hash": "stale"}),
        ("expand_evidence", {"chunk_id": anchor["chunk_id"], "project": "SP archive"}),
        ("project_connections", {"project": "missing"}),
        ("project_connections", {"project": "active", "relations": ["PRODUCES_ARTIFACT"]}),
        ("task_context", {"goal": "transport", "project": "missing"}),
    ):
        client.call(name, args, expect_error=True)
    check("invalid_scope_hash_and_relation_rejected", True)
    packet = client.call("task_context", {"goal": "Review context transport implementation and tests", "project": "active",
                                          "required_evidence": ["implementation", "tests"], "max_tokens": 6000})
    receipt = packet["completeness"]
    check("task_packet_validator", not packet_issues(packet))
    check("task_completeness_not_test_execution", receipt["receipt_version"] == 1 and receipt["exhaustive"] is False and
          receipt["missing_candidate_types"] == [] and
          receipt["requirements_check"] == "types_only_not_relevance_or_test_execution" and bool(packet["corpus_revision"]))
    bounded = client.call("task_context", {"goal": "Review context transport implementation and tests", "project": "active",
                                           "required_evidence": ["implementation", "tests"], "max_tokens": 300})
    check("compact_packet_validator", not packet_issues(bounded))
    check("budget_reports_partial", bounded["completeness"]["status"] == "partial" and
          bounded["completeness"]["receipt_version"] == 1 and
          bounded["completeness"]["exhaustive"] is False and bounded["estimated_tokens"] <= 300)
    check("evidence_records_retained", len(records) == 4)


def run_evaluation(*, timeout: float = 90) -> dict:
    """Replay bounded workflows using isolated subprocesses, returning JSON-safe results.

    The report must not be presented as proof that every connected LLM agent
    selected these tools or understood the responses. A separate live-agent
    exercise is needed for that claim.
    """
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 600:
        raise ValueError("timeout must be 1..600 seconds")
    report = {"suite_version": 1, "evaluation_kind": "deterministic_tool_contract_replay", "transport": "mcp_stdio",
              "live_graph_accessed": False, "llm_behavior_verified": False, "checks": [], "trace": []}

    def check(name, passed):
        report["checks"].append({"name": name, "passed": bool(passed)})

    with tempfile.TemporaryDirectory(prefix="cartograph-workflow-eval-") as directory:
        root = Path(directory).resolve()
        env = {**os.environ, "CARTOGRAPH_HOME": str(root), "CARTOGRAPH_MCP_WARM": "0",
               "CARTOGRAPH_MCP_READ_ONLY": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        client = None
        before = None
        try:
            seed = subprocess.run([sys.executable, "-m", "cartograph.workflow_eval", "--seed", str(root)],
                                  env=env, capture_output=True, text=True, timeout=min(timeout, 20), check=True)
            fixture = json.loads(seed.stdout)
            before = _snapshot(root / "graph.sqlite")
            client = _Client(env, timeout)
            _exercise(client, fixture, check)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
            check("evaluation_completed", False)
            report["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if client is not None:
                report["trace"] = client.trace
                client.close()
            if before is not None:
                after = _snapshot(root / "graph.sqlite")
                check("fixture_graph_bytes_preserved", before[0] == after[0])
                check("fixture_graph_all_records_preserved", before[1] == after[1])
    report["passed"] = bool(report["checks"]) and all(item["passed"] for item in report["checks"])
    report["state"] = "passed" if report["passed"] else "failed"
    return report


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--seed":
        print(json.dumps(_seed(Path(sys.argv[2]))))
    else:
        result = run_evaluation()
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result["passed"] else 1)
