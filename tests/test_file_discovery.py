import hashlib
from pathlib import Path
import time

import pytest

from cartograph.config import db_path
from cartograph.file_coverage import audit_files
from cartograph.file_relations import inspect_relations, revision_key, stable_hash
from cartograph.storage import Store


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    store = Store(db_path())
    pid = store.upsert_project("work", str(root))

    def add(name, text="content", indexed=True, chunk=True, project=None):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if not indexed:
            return None, p
        f = store.upsert_file(
            project or pid, str(p), p.suffix, "old-hash", size=p.stat().st_size, mtime=p.stat().st_mtime
        )
        if chunk:
            store.add_chunks(f, [text])
        return f, p

    return root, store, add


def test_metadata_audit_separates_coverage_and_never_mutates(corpus):
    root, store, add = corpus
    add("current.md")
    add("missing.md", indexed=False)
    add("empty.pdf", chunk=False)
    _, changed = add("changed.txt")
    changed.write_text("new larger content")
    add("huge.txt", "x" * (3 * 1024 * 1024), indexed=False)
    add("photo.xyz", indexed=False)
    add(".env", "secret", indexed=False)
    add("node_modules/ignore.js", indexed=False)
    add("Library/private.md", indexed=False)
    linked = True
    try:
        (root / "alias").symlink_to(root / "current.md")
    except OSError:
        linked = False
    before = hashlib.sha256(db_path().read_bytes()).hexdigest()
    report = audit_files(Store(db_path(), read_only=True), [root])
    assert report["counts"]["eligible_files"] == 4
    for key in [
        "not_in_graph",
        "inventory_without_text",
        "text_present_metadata_matches",
        "text_present_metadata_changed_or_unknown",
    ]:
        assert report["counts"][key] == 1
    assert report["counts"]["over_configured_size_limit"] == 1
    assert report["source_freshness"] == "metadata_only_not_content_verified"
    assert report["exclusions"].get("symlinks_not_followed", 0) == int(linked)
    assert hashlib.sha256(db_path().read_bytes()).hexdigest() == before


def test_audit_limits_unavailable_and_overlapping_roots(corpus):
    root, store, add = corpus
    add("nested/a.txt")
    report = audit_files(store, [root, root / "nested"])
    assert report["counts"]["files_seen"] == 1
    assert audit_files(store, [root], max_files=0)["state"] == "partial"
    assert audit_files(store, [root / "absent"])["counts"]["access_errors"] == 1


def test_live_bytes_not_stored_hash_determine_copies(corpus):
    root, store, add = corpus
    a, _ = add("budget v1.txt", "same")
    b, _ = add("budget v2.txt", "same")
    c, _ = add("budget final.txt", "different")
    before = hashlib.sha256(db_path().read_bytes()).hexdigest()
    result = inspect_relations(store, [a, b, c])
    assert result["exact_duplicate_groups"] == [[a, b]]
    assert result["possible_revision_families"][0]["file_ids"] == [a, b, c]
    assert result["possible_revision_families"][0]["recommended_version"] is None
    assert hashlib.sha256(db_path().read_bytes()).hexdigest() == before


def test_unrelated_project_names_not_revision_families(corpus):
    root, store, add = corpus
    a, _ = add("report v1.txt", "aaa")
    p = store.upsert_project("other", str(root / "other"))
    b, _ = add("other/report v2.txt", "bbb", project=p)
    assert not inspect_relations(store, [a, b])["possible_revision_families"]


def test_same_path_two_records_is_not_two_copies(corpus):
    root, store, add = corpus
    a, path = add("report.txt")
    p = store.upsert_project("import", str(root / "import"))
    b = store.upsert_file(p, str(path), ".txt", "old")
    assert not inspect_relations(store, [a, b])["exact_duplicate_groups"]


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Report revision 2.pdf", "report"),
        ("Budget v1 final.docx", "budget"),
        ("Sample (2).txt", "sample"),
        ("Report 2026.pdf", "report 2026"),
    ],
)
def test_revision_names_are_conservative(name, expected):
    assert revision_key(name) == expected


def test_byte_verification_bounds_and_links(corpus):
    root, store, add = corpus
    _, p = add("small.txt")

    def budget(n):
        return {"bytes": n, "deadline": time.monotonic() + 5}

    assert stable_hash(str(p), budget(1))[1] == "verification_budget_exceeded"
    link = root / "link.txt"
    try:
        link.symlink_to(p)
    except OSError:
        pass
    else:
        assert stable_hash(str(link), budget(100))[0] is None
    assert stable_hash("C:/Storage/file.pdf", budget(100))[0] is None
    with pytest.raises(ValueError):
        inspect_relations(store, [True])
    with pytest.raises(ValueError):
        inspect_relations(store, list(range(31)))


def test_html_comparison_controls_and_safe_rendering():
    html = (Path(__file__).parents[1] / "cartograph/viz/files.html").read_text()
    assert "Check copies &amp; versions" in html
    assert "api('/relations'" in html
    assert "innerHTML" not in html
    assert "history unverified" in html


def test_coverage_retains_excluded_inventory_without_false_gaps(corpus):
    from cartograph.source_library import set_preference

    root, store, add = corpus
    fid, _ = add('private.md')
    set_preference(store, fid, excluded=True)
    result = audit_files(Store(store.path, read_only=True), [root])
    assert result['corpus']['files'] == 1
    assert result['exclusions']['assistant_excluded_sources'] == 1
    assert result['counts'].get('not_in_graph', 0) == 0


def test_incomplete_inventory_never_claims_missing(corpus):
    root, store, add = corpus
    add('first.txt')
    add('second.txt')
    report = audit_files(store, [root], max_files=1)
    assert report['state'] == 'partial'
    assert report['inventory_lookup_complete'] is False
    assert report['observed_inventory_ratio'] is None
    assert report['counts'].get('not_in_graph', 0) == 0
