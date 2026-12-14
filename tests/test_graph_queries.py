import json
import sqlite3

import pytest

from cartograph.config import db_path
from cartograph.graph_queries import entity_evidence, project_connections, schema_view
from cartograph.storage import Store


@pytest.fixture
def graph():
    store = Store(db_path())
    ids = {}
    for name in ("active", "neighbor", "SP Laptop | archived"):
        ids[name] = store.upsert_project(name, "/absent/" + name)
    with store.cursor() as db:
        db.execute("INSERT INTO entities(id,kind,name) VALUES(1,'package','pypi/context')")
        db.execute("INSERT INTO entities(id,kind,name) VALUES(2,'package','pypi/context-extra')")
    for i in range(7):
        name = "active" if i < 4 else "SP Laptop | archived"
        fid = store.upsert_file(ids[name], f"/absent/file{i}.py", ".py", f"hash{i}")
        store.add_chunks(fid, ["context evidence"], [f"L{i+1}-{i+2}"])
        with store.cursor() as db:
            chunk = db.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchone()[0]
            db.execute("INSERT INTO mentions VALUES(1,?,'IMPORTS',1,?,0.9,'imports',1,2)", (fid,chunk))
    store.add_edge(ids["active"], "PROJECT_SIMILAR", ids["neighbor"], '{"via":"context"}')
    store.add_edge(ids["SP Laptop | archived"], "PROJECT_SHARES_ENTITY", ids["active"], '{"via":"archived"}')
    return store, ids


def test_schema_reports_discovery_and_future_relations_honestly():
    view = schema_view()
    assert view["registry"]["discovery"]["semantics"] == "discovery_not_dependency"
    assert view["registry"]["future"]["available"] is False
    assert "PRODUCES_ARTIFACT" in view["registry"]["lineage"]["relations"]
    assert view["registry"]["lineage"]["available"] is True
    assert view["registry"]["lineage"]["population"] == "explicitly_published_manifests_only"
    assert list(schema_view("evidence")["registry"]) == ["evidence"]
    with pytest.raises(ValueError):
        schema_view("execute")


@pytest.mark.parametrize("direction,count", [("both",2),("incoming",1),("outgoing",1)])
def test_project_direction_and_exact_counts(graph, direction, count):
    store, _ = graph
    report = project_connections(store,"active",direction=direction,max_tokens=3000)
    assert report["matched_count"] == report["returned_count"] == count
    assert report["completeness"] == "complete_within_query_scope"
    assert not report["has_more"] and report["next_cursor"] is None
    assert all(item["semantics"] == "discovery_not_dependency" for item in report["items"])


def test_project_relation_filter_and_archive_are_not_filtered_out(graph):
    store, _ = graph
    report = project_connections(store,"active",relations=["PROJECT_SHARES_ENTITY"])
    assert report["matched_count"] == 1
    assert report["items"][0]["source_project"]["name"] == "SP Laptop | archived"
    assert report["items"][0]["provenance"] == "stored_edge_metadata_only"


def test_exact_entity_returns_per_file_citations_and_source_hash(graph):
    store, _ = graph
    report = entity_evidence(store,"package","pypi/context",max_tokens=7000)
    assert report["matched_count"] == report["returned_count"] == 7
    assert report["matched_project_count"] == 2
    assert all(item["cite"] and item["source_hash"].startswith("hash") for item in report["items"])
    assert all(item["source_freshness"] == "unverified" for item in report["items"])
    exact = entity_evidence(store,"package","pypi/context-extra")
    assert exact["matched_count"] == 0 and exact["completeness"] == "complete_within_query_scope"


def test_project_and_relation_scope_of_entity_facts(graph):
    store, _ = graph
    local = entity_evidence(store,"package","pypi/context",project="active",max_tokens=5000)
    assert local["matched_count"] == 4 and local["matched_project_count"] == 1
    assert all(item["project_name"] == "active" for item in local["items"])
    assert entity_evidence(store,"package","pypi/context",relations=["CITES"])["matched_count"] == 0


def test_imported_topic_mentions_remain_queryable(graph):
    store, ids = graph
    with store.cursor() as db:
        db.execute("INSERT INTO entities(id,kind,name) VALUES(3,'topic','corneal endothelium')")
        fid, cid = db.execute("SELECT f.id,c.id FROM files f JOIN chunks c ON c.file_id=f.id "
                              "WHERE f.project_id=? LIMIT 1", (ids['SP Laptop | archived'],)).fetchone()
        db.execute("INSERT INTO mentions VALUES(3,?,'MENTIONS',1,?,0.8,'imported',1,2)", (fid,cid))
    result = entity_evidence(store,'topic','corneal endothelium',project='SP Laptop | archived',relations=['MENTIONS'])
    assert result['matched_count'] == 1
    assert result['items'][0]['evidence_state'] == 'recorded'


def test_pagination_is_exact_and_never_repeats_when_budget_shrinks(graph):
    store, _ = graph
    seen, cursor = [], None
    while True:
        report = entity_evidence(store,"package","pypi/context",limit=7,cursor=cursor,max_tokens=1000)
        seen += [item["file_id"] for item in report["items"]]
        assert report["returned_count"] == len(report["items"])
        assert report["estimated_tokens"] == (len(json.dumps(report)) + 3) // 4
        if not report["has_more"]:
            assert report["next_cursor"] is None
            break
        assert report["completeness"] == "partial"
        cursor = report["next_cursor"]
    assert len(seen) == len(set(seen)) == 7


def test_project_cursor_pages_without_duplicates(graph):
    store, _ = graph
    first = project_connections(store,"active",limit=1)
    second = project_connections(store,"active",cursor=first["next_cursor"],limit=1)
    assert first["matched_count"] == second["matched_count"] == 2
    assert first["items"][0]["edge_id"] != second["items"][0]["edge_id"]
    assert not second["has_more"]


def test_cursor_rejects_changed_scope_or_corpus(graph):
    store, _ = graph
    first = entity_evidence(store,"package","pypi/context",limit=1)
    with pytest.raises(ValueError,match="cursor|Cursor"):
        entity_evidence(store,"package","pypi/context",project="active",cursor=first["next_cursor"])
    store.upsert_project("added","/added")
    with pytest.raises(ValueError,match="cursor|Cursor"):
        entity_evidence(store,"package","pypi/context",cursor=first["next_cursor"])


@pytest.mark.parametrize("cursor", ["not-a-cursor","e30=", "!"*5000])
def test_invalid_cursor_is_rejected(graph, cursor):
    store, _ = graph
    with pytest.raises(ValueError,match="cursor|Cursor"):
        project_connections(store,"active",cursor=cursor)


def test_hostile_text_is_parameterized_and_unknown_project_fails(graph):
    store, _ = graph
    assert entity_evidence(store,"package","x' OR 1=1 --")["matched_count"] == 0
    with pytest.raises(ValueError,match="Project not found"):
        project_connections(store,"active' OR 1=1 --")
    with pytest.raises(ValueError,match="Project not found"):
        entity_evidence(store,"package","pypi/context",project="missing")
    with store.cursor() as db:
        assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 3


@pytest.mark.parametrize("kwargs", [{"relations":["PRODUCES_ARTIFACT"]},{"direction":"execute"},
                                     {"limit":0},{"limit":True},{"max_tokens":499}])
def test_project_rejects_invalid_filters_and_bounds(graph, kwargs):
    store, _ = graph
    with pytest.raises(ValueError):
        project_connections(store,"active",**kwargs)


def test_entity_rejects_invalid_kind_and_relation(graph):
    store, _ = graph
    with pytest.raises(ValueError):
        entity_evidence(store,"sql","pypi/context")
    with pytest.raises(ValueError):
        entity_evidence(store,"package","pypi/context",relations=["PROJECT_SIMILAR"])


def test_missing_chunk_does_not_fabricate_citation(graph):
    store, _ = graph
    with store.cursor() as db:
        db.execute("UPDATE mentions SET evidence_chunk=99999 WHERE file_id=1")
    report = entity_evidence(store,"package","pypi/context",limit=1,max_tokens=3000)
    assert report["items"][0]["evidence_state"] == "missing_or_mismatched"
    assert report["items"][0]["cite"] is None


def test_oversized_record_fails_instead_of_silently_truncating(graph):
    store, _ = graph
    with store.cursor() as db:
        db.execute("UPDATE edges SET metadata=? WHERE id=1", ("😀"*17000,))
    with pytest.raises(ValueError,match="without truncation"):
        project_connections(store,"active",limit=1)


def test_too_small_budget_for_single_complete_record_is_explicit(graph):
    store, _ = graph
    with store.cursor() as db:
        db.execute("UPDATE edges SET metadata=? WHERE id=1", ("研究結果😀"*500,))
    with pytest.raises(ValueError,match="Budget"):
        project_connections(store,"active",limit=1,max_tokens=500)


def test_read_queries_preserve_database_bytes_and_schema(graph):
    store, _ = graph
    before = store.path.read_bytes()
    with sqlite3.connect(store.path) as db:
        schema = db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
    project_connections(store,"active",max_tokens=5000)
    entity_evidence(store,"package","pypi/context",max_tokens=7000)
    assert store.path.read_bytes() == before
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall() == schema


def test_dangling_project_edges_are_reported_not_silently_omitted(graph):
    store, ids = graph
    store.add_edge(ids["active"],"PROJECT_SIMILAR",99999,"orphan endpoint")
    report = project_connections(store,"active",max_tokens=4000)
    assert report["matched_count"] == report["returned_count"] == 3
    orphan = [item for item in report["items"] if item["target_project"]["id"] == 99999][0]
    assert orphan["target_project"]["name"] is None
    assert orphan["endpoint_state"] == "missing_project"


def test_global_entity_scope_reports_dangling_source_records(graph):
    store, _ = graph
    with store.cursor() as db:
        db.execute("DELETE FROM files WHERE id=1")
    report = entity_evidence(store,"package","pypi/context",limit=1,max_tokens=3000)
    assert report["matched_count"] == 7
    item = report["items"][0]
    assert item["source_record_state"] == "missing_file_or_path"
    assert item["cite"] is None


def test_unicode_metadata_whole_json_budget_and_empty_scope(graph):
    store, ids = graph
    special = store.upsert_project("研究😀","/研究")
    store.add_edge(special,"PROJECT_SIMILAR",ids["active"],"研究結果😀"*10)
    report = project_connections(store,"研究😀",max_tokens=2000)
    assert report["estimated_tokens"] == (len(json.dumps(report)) + 3) // 4
    assert report["estimated_tokens"] <= 2000
    empty = project_connections(store,"neighbor",direction="outgoing")
    assert empty["matched_count"] == empty["returned_count"] == 0
    assert empty["completeness"] == "complete_within_query_scope"
    assert "real_world_absence" in empty["absence_semantics"]
