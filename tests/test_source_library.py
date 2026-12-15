import json
import sqlite3
import zipfile
from pathlib import Path
import pytest
from cartograph.storage import Store
from cartograph.config import Config
from cartograph import source_library as L, ingest, documents
from cartograph.retrieve import retrieve
from cartograph.evidence import expand_evidence
from cartograph.platform_support import supports_secure_file_ops


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("CARTOGRAPH_HOME", str(tmp_path / "home"))
    store = Store(tmp_path / "home/graph.sqlite")
    root = tmp_path / "docs"
    root.mkdir()
    (root / "private.txt").write_text("secretquasar private research evidence")
    (root / "public.txt").write_text("publicquasar reproducible research evidence")
    ingest.ingest_path(root, store, Config())
    with store.cursor() as db:
        files = {Path(r["path"]).name: dict(r) for r in db.execute("SELECT * FROM files")}
    return store, root, files


def test_hide_does_not_exclude_and_exclude_retains_rows(library):
    store, root, files = library
    fid = files["private.txt"]["id"]
    before = store.stats()
    L.set_preference(store, fid, hidden=True)
    assert not any(x["id"] == fid for x in L.files_page(store)["files"])
    assert any(x["id"] == fid for x in L.files_page(store, show_hidden=True)["files"])
    assert retrieve("secretquasar", store, Config()).chunks
    L.set_preference(store, fid, excluded=True)
    assert not retrieve("secretquasar", store, Config()).chunks
    assert store.stats() == before
    assert retrieve("publicquasar", store, Config()).chunks
    L.set_preference(store, fid, excluded=False)
    assert retrieve("secretquasar", store, Config()).chunks


def test_fts_semantic_and_direct_expansion_obey_exclusion(library, monkeypatch):
    store, root, files = library
    fid = files["private.txt"]["id"]
    with store.cursor() as db:
        cid = db.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchone()[0]
        name = db.execute("SELECT name FROM projects WHERE id=?", (files["private.txt"]["project_id"],)).fetchone()[0]
    L.set_preference(store, fid, excluded=True)
    monkeypatch.setattr("cartograph.retrieve._semantic_chunk_ids", lambda *a: [cid])
    assert not retrieve("secretquasar", store, Config()).chunks
    with pytest.raises(ValueError, match="not found"):
        expand_evidence(store, cid, project=name)


def test_excluded_files_not_ingested_or_pruned(library):
    store, root, files = library
    fid = files["private.txt"]["id"]
    L.set_preference(store, fid, excluded=True)
    (root / "private.txt").write_text("changed secretquasar")
    ingest.ingest_path(root, store, Config())
    assert (
        store.file_state(files["private.txt"]["project_id"], str(root / "private.txt"))["hash"]
        == files["private.txt"]["hash"]
    )
    (root / "private.txt").unlink()
    store.prune_files(files["private.txt"]["project_id"], set())
    assert store.file_state(files["private.txt"]["project_id"], str(root / "private.txt"))
    store.prune_projects_under(str(root), set())
    assert store.file_state(files["private.txt"]["project_id"], str(root / "private.txt"))


def test_policy_failure_is_closed_and_symlinks_refused(library, tmp_path):
    store, root, files = library
    p = L.policy_path(store.path)
    try:
        p.symlink_to(store.path)
    except OSError:
        pass  # Windows may disallow symlink creation; corruption check still runs.
    else:
        with pytest.raises(ValueError, match="unaliased"):
            retrieve("secretquasar", store, Config())
        p.unlink()
    p.write_text("corrupt")
    with pytest.raises(sqlite3.DatabaseError):
        retrieve("secretquasar", store, Config())


def test_pptx_manifest_order_and_notes_relationships(tmp_path):
    p = tmp_path / "deck.pptx"

    def text(s):
        return f'<slide xmlns:a="a"><a:p><a:t>{s}</a:t></a:p></slide>'

    with zipfile.ZipFile(p, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst><p:sldId id="1" r:id="b"/><p:sldId id="2" r:id="a"/></p:sldIdLst></p:presentation>',
        )
        z.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="a" Target="slides/slide2.xml"/><Relationship Id="b" Target="slides/slide9.xml"/></Relationships>',
        )
        z.writestr("ppt/slides/slide2.xml", text("Second slide"))
        z.writestr("ppt/slides/slide9.xml", text("First slide"))
        z.writestr(
            "ppt/slides/_rels/slide9.xml.rels",
            '<Relationships><Relationship Id="n" Type="x/notesSlide" Target="../notesSlides/notesSlide3.xml"/></Relationships>',
        )
        z.writestr("ppt/notesSlides/notesSlide3.xml", text("Actual notes"))
        z.writestr("ppt/notesSlides/notesSlide9.xml", text("Wrong notes"))
    sections = documents.extract(p)
    assert [s.locator for s in sections] == ["slide 1", "slide 2"]
    assert sections[0].text == "First slide\n[notes] Actual notes"
    assert sections[1].text == "Second slide"


@pytest.mark.skipif(not supports_secure_file_ops(), reason="Descriptor-pinned intake/repair requires POSIX")
def test_selective_office_intake_is_additive(library, tmp_path):
    from test_documents import make_pptx, make_docx, make_xlsx

    store, root, files = library
    new = tmp_path / "new"
    new.mkdir()
    for fn, name in [(make_pptx, "deck.pptx"), (make_docx, "doc.docx"), (make_xlsx, "book.xlsx")]:
        fn(new / name)
    before = store.stats()
    preview = L.intake(store, project="New docs", root=str(new), paths=["deck.pptx", "doc.docx", "book.xlsx"])
    assert preview["files_planned"] == 3 and store.stats() == before
    result = L.intake(
        store, project="New docs", root=str(new), paths=["deck.pptx", "doc.docx", "book.xlsx"], apply=True
    )
    assert result["chunks_added"] > 0 and "linking_error" not in result
    for f in files.values():
        assert store.file_state(f["project_id"], f["path"]) == f
    assert retrieve("Pharmacokinetic", store, Config()).chunks
    assert not L.intake(store, project="New docs", root=str(new), paths=["deck.pptx"], apply=True)["new_file_ids"]


def test_mcp_filter_and_historical_response_guard(library):
    from cartograph.mcp_server import _handle

    store, root, files = library
    L.set_preference(store, files["private.txt"]["id"], excluded=True)
    reply = json.loads(
        _handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "library_files", "arguments": {}}}
        )
    )
    assert "private.txt" not in json.dumps(reply) and "public.txt" in json.dumps(reply)
    with pytest.raises(ValueError, match="excluded"):
        L.guard_response(store.path, {"saved": {"cite": str(root / "private.txt")}})


def test_no_plaintext_exclusion_bypass_by_duplicate_path(library):
    store, root, files = library
    fid = files["private.txt"]["id"]
    other = store.upsert_project("Duplicate", "/other")
    store.replace_file_content(other, str(root / "private.txt"), ".txt", "h", ["secretquasar second copy"], ["L1"])
    L.set_preference(store, fid, excluded=True)
    assert not retrieve("secretquasar", store, Config()).chunks


@pytest.mark.skipif(not supports_secure_file_ops(), reason="Descriptor-pinned intake/repair requires POSIX")
def test_snapshot_and_pagination_policy_changes(library):
    from cartograph.source_snapshots import repair_sources, expand_snapshot, snapshot_candidates
    from cartograph.graph_queries import _revision

    store, root, files = library
    fid = files["private.txt"]["id"]
    pid = files["private.txt"]["project_id"]
    with store.cursor() as db:
        name = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
    (root / "private.txt").write_text("secretquasar updated text")
    repair_sources(store, project=name, apply=True)
    candidates = snapshot_candidates(store, pid, "secretquasar")
    assert candidates["items"]
    sid = candidates["items"][0]["snapshot_id"]
    revision = _revision(store.path)
    L.set_preference(store, fid, excluded=True)
    assert _revision(store.path) != revision
    assert not snapshot_candidates(store, pid, "secretquasar")["items"]
    with pytest.raises(ValueError, match="excluded"):
        expand_snapshot(store, sid, project=name)
    assert all(not x["excluded"] for x in L.files_page(store, assistant_only=True)["files"])


def test_excluded_project_still_ingests_allowed_new_file(library):
    store, root, files = library
    L.set_preference(store, files["private.txt"]["id"], excluded=True)
    (root / "new.txt").write_text("newquasar allowed content")
    ingest.ingest_path(root, store, Config())
    assert retrieve("newquasar", store, Config()).chunks


@pytest.mark.skipif(not supports_secure_file_ops(), reason="Descriptor-pinned intake/repair requires POSIX")
def test_new_document_links_have_chunk_evidence(library, tmp_path):
    store, root, files = library
    (root / "reference.md").write_text("We use https://github.com/example/researchengine in this experiment.")
    ingest.ingest_path(root, store, Config())
    new = tmp_path / "slides"
    new.mkdir()
    with zipfile.ZipFile(new / "deck.pptx", "w") as z:
        z.writestr(
            "ppt/slides/slide1.xml",
            '<slide xmlns:a="a"><a:p><a:t>We use https://github.com/example/researchengine for our measurements.</a:t></a:p></slide>',
        )
    result = L.intake(store, project="Slide project", root=str(new), paths=["deck.pptx"], apply=True)
    assert result["connections_added"] == 1
    with store.cursor() as db:
        row = db.execute("SELECT metadata FROM edges WHERE relation='PROJECT_SHARES_ENTITY'").fetchone()
        evidence = json.loads(row[0])["evidence"][0]
        assert db.execute("SELECT chunk_text FROM chunks WHERE id=?", (evidence["source_chunk_id"],)).fetchone()
        assert db.execute("SELECT chunk_text FROM chunks WHERE id=?", (evidence["target_chunk_id"],)).fetchone()


def test_opendocument_slides_and_csv(tmp_path):
    p = tmp_path / "deck.odp"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(
            "content.xml",
            '<doc xmlns:draw="draw" xmlns:text="text"><draw:page><text:p>First</text:p></draw:page><draw:page><text:p>Second</text:p></draw:page></doc>',
        )
    assert [(s.text, s.locator) for s in documents.extract(p)] == [("First", "slide 1"), ("Second", "slide 2")]
    assert ingest.wanted(tmp_path / "measurements.csv")


def test_scan_is_bounded_and_does_not_follow_links(library, tmp_path):
    store, root, files = library
    hidden = root / ".hidden"
    hidden.mkdir()
    (hidden / "secret.txt").write_text("secret")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.txt").write_text("outside")
    try:
        (root / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pass  # Filename bounds and exclusion remain tested without symlink privileges.
    L.set_preference(store, files["private.txt"]["id"], excluded=True)
    result = L.scan_folder(store, root=str(root))
    assert {f["relative_path"] for f in result["files"]} == {"public.txt", "private.txt"}
    assert next(f for f in result["files"] if f["relative_path"] == "private.txt")["excluded"]
    for i in range(205):
        (root / f"item{i}.txt").touch()
    result = L.scan_folder(store, root=str(root))
    assert result["partial"] and len(result["files"]) == 200


def test_exclusion_does_not_change_physical_coverage(library):
    from cartograph.coverage import coverage_report

    store, root, files = library
    before = coverage_report(store, Config())
    L.set_preference(store, files["private.txt"]["id"], excluded=True)
    after = coverage_report(store, Config())
    assert before["corpus_chunks"] == after["corpus_chunks"] == 2
