import hashlib
import json
import os
from pathlib import Path

import pytest

from cartograph import skill_catalog as C


def skill(root, folder="first", *, name="compiler", description="Build compiler context", version="1", body="Instructions"):
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = f"---\nname: {name}\ndescription: {description}\nmetadata:\n  version: '{version}'\n---\n{body}\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_append_versions_idempotence_and_exact_history(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    raw1 = path.read_bytes()
    first = C.sync_catalog([str(root)])
    assert first["sources"] == first["versions"] == 1
    assert C.sync_catalog([str(root)])["changed"] is False
    candidate = C.search_skills("compiler")["skills"][0]
    sid, first_hash = candidate["id"], candidate["version"]
    assert first_hash == hashlib.sha256(raw1).hexdigest()
    assert candidate["declared_version"] == "1"
    skill(root, body="Changed instructions", version="2")
    second = C.sync_catalog([str(root)])
    assert second["versions"] == 2 and second["versions_added"] == 1
    latest = C.read_skill(sid)
    assert latest["text"].endswith("Changed instructions\n")
    assert C.read_skill(sid, first_hash)["text"].encode() == raw1
    assert len(latest["history"]) == 2
    assert latest["activation"] == "manual"
    historical = C.read_skill(sid, first_hash)["source_observation"]
    assert historical["selected_version_matches_source"] is False
    assert historical["latest_saved_version_matches_source"] is True
    assert historical["status"] == "changed"


def test_crlf_instructions_are_preserved_exactly(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    raw = path.read_bytes().replace(b"\n", b"\r\n")
    path.write_bytes(raw)
    C.sync_catalog([str(root)])
    candidate = C.search_skills("compiler")["skills"][0]
    assert C.read_skill(candidate["id"])["text"].encode() == raw


def test_same_content_duplicates_aliases_and_name_conflicts(tmp_path):
    root = tmp_path / "skills"
    first = skill(root)
    second = root / "second" / "SKILL.md"
    second.parent.mkdir()
    second.write_bytes(first.read_bytes())
    skill(root, "third", body="Other compiler instructions")
    summary = C.sync_catalog([str(root)])
    assert summary["sources"] == 3 and summary["content_duplicates"]
    result = C.search_skills("compiler")
    assert len(result["skills"]) == 2
    assert all(item["name_conflict"] for item in result["skills"])
    assert sum(item["alias_count"] for item in result["skills"]) == 1
    assert result["selection"] == "none"


def test_symlink_alias_and_cycle_are_deduplicated(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    (root / "alias").symlink_to(path.parent, target_is_directory=True)
    (path.parent / "cycle").symlink_to(root, target_is_directory=True)
    result = C.sync_catalog([str(root)])
    assert result["sources"] == result["versions"] == 1


def test_missing_file_retains_history_and_source_observation(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    C.sync_catalog([str(root)])
    sid = C.search_skills("compiler")["skills"][0]["id"]
    path.unlink()
    result = C.sync_catalog([str(root)])
    assert result["missing"] == 1 and result["versions"] == 1
    read = C.read_skill(sid)
    assert read["source_observation"]["status"] == "missing"
    assert read["text"].endswith("Instructions\n")


def test_unavailable_root_never_deletes_history(tmp_path):
    root = tmp_path / "skills"
    skill(root)
    C.sync_catalog([str(root)])
    root.rename(tmp_path / "unmounted")
    result = C.sync_catalog([str(root)])
    assert result["unavailable"] == 1 and result["missing"] == 0
    assert result["versions"] == 1 and result["errors"]


def test_partial_root_scan_does_not_falsely_mark_missing(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    skill(root)
    C.sync_catalog([str(root)])
    real = C.os.scandir

    def denied(path):
        if Path(path) == root:
            raise PermissionError("test denied")
        return real(path)

    monkeypatch.setattr(C.os, "scandir", denied)
    result = C.sync_catalog([str(root)])
    assert result["unavailable"] == 1 and result["missing"] == 0


@pytest.mark.parametrize("frontmatter", [
    "name: 4\ndescription: valid", "name: compiler", "name: compiler\ndescription: []",
    "name: compiler\ndescription: valid\nmetadata: {version: [1, 2]}",
    "name: compiler\ndescription: valid\nreferences: [https://example.com]",
    "name: compiler\ndescription: valid\ncompatibility: 2026-01-01",
    "&x {name: *x, description: valid}", "!!python/object/apply:os.system ['touch /tmp/never-run']",
])
def test_malformed_frontmatter_retains_previous_valid_version(tmp_path, frontmatter):
    root = tmp_path / "skills"
    path = skill(root)
    C.sync_catalog([str(root)])
    old = C.search_skills("compiler")["skills"][0]
    path.write_text("---\n" + frontmatter + "\n---\nBody", encoding="utf-8", newline="\n")
    result = C.sync_catalog([str(root)])
    assert result["unavailable"] == 1 and result["versions"] == 1
    assert C.read_skill(old["id"])["version"] == old["version"]


def test_unknown_optional_metadata_never_serializes_dates_or_executes_refs(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    path.write_text("---\nname: compiler\ndescription: Build compiler\nunknown: 2026-01-01\n"
                    "allowed-tools: [Bash, Read]\ncompatibility: local\nreferences: [references/a.md]\n---\nFull text", encoding="utf-8", newline="\n")
    C.sync_catalog([str(root)])
    item = C.search_skills("compiler")["skills"][0]
    read = C.read_skill(item["id"])
    assert read["metadata"]["references"] == ["references/a.md"]
    assert read["metadata"]["allowed-tools"] == ["Bash", "Read"]


def test_reads_are_side_effect_free_and_metadata_only_search(tmp_path):
    assert not C.catalog_status()["available"]
    assert C.search_skills("compiler")["skills"] == []
    assert not C.catalog_path().parent.exists()
    root = tmp_path / "skills"
    skill(root, body="secret_instructions_only")
    C.sync_catalog([str(root)])
    before = C.catalog_path().read_bytes()
    assert not C.search_skills("secret_instructions_only")["skills"]
    item = C.search_skills("compiler")["skills"][0]
    assert "text" not in item
    C.read_skill(item["id"])
    C.catalog_status()
    assert C.catalog_path().read_bytes() == before


def test_changed_source_is_observed_without_automatic_sync(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    C.sync_catalog([str(root)])
    item = C.search_skills("compiler")["skills"][0]
    before = C.catalog_path().read_bytes()
    path.write_text("later unindexed text", encoding="utf-8", newline="\n")
    read = C.read_skill(item["id"])
    assert read["source_observation"]["status"] == "changed"
    assert read["version"] == item["version"]
    assert C.catalog_path().read_bytes() == before


@pytest.mark.parametrize("corruption", ["not-json", '{"schema": 2}', '{"schema": 1,"roots":{},"sources":{"bad":{}}}'])
def test_corruption_is_never_overwritten(tmp_path, corruption):
    path = C.catalog_path()
    path.parent.mkdir(parents=True)
    path.write_text(corruption, encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="preserved"):
        C.sync_catalog([str(tmp_path / "skills")])
    assert path.read_text() == corruption
    assert not path.with_suffix(".lock").exists()


def test_lock_preserves_catalog_and_existing_lock(tmp_path):
    root = tmp_path / "skills"
    skill(root)
    C.sync_catalog([str(root)])
    target = C.catalog_path()
    before = target.read_bytes()
    lock = target.with_suffix(".lock")
    lock.write_text("another sync", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="locked"):
        C.sync_catalog([str(root)])
    assert target.read_bytes() == before and lock.read_text() == "another sync"


def test_atomic_replace_failure_preserves_prior_catalog(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    skill(root)
    C.sync_catalog([str(root)])
    before = C.catalog_path().read_bytes()
    skill(root, body="newer")
    monkeypatch.setattr(C.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(OSError):
        C.sync_catalog([str(root)])
    assert C.catalog_path().read_bytes() == before
    assert not list(C.catalog_path().parent.glob("catalog-*.tmp"))


def test_size_bound_and_nonregular_sources(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    path.write_bytes(b"x" * (C.MAX_SKILL_BYTES + 1))
    assert C.sync_catalog([str(root)])["unavailable"] == 1
    if hasattr(os, "mkfifo"):
        path.unlink()
        os.mkfifo(path)
        assert C.sync_catalog([str(root)])["unavailable"] == 1


@pytest.mark.parametrize("budget", [200, 350, 500, 1000])
def test_whole_search_envelope_budget(tmp_path, budget):
    root = tmp_path / "skills"
    skill(root, description="compiler " * 1000)
    C.sync_catalog([str(root)])
    out = C.search_skills("compiler", max_tokens=budget)
    actual = (len(json.dumps(out)) + 3) // 4
    assert actual == out["estimated_tokens"] and actual <= budget


def test_default_roots_and_explicit_empty_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, "home", lambda: tmp_path)
    skill(tmp_path / ".agents/skills")
    skill(tmp_path / ".codex/skills", body="other")
    assert C.sync_catalog()["sources"] == 2
    assert C.sync_catalog([])["sources"] == 2


def test_alias_removed_from_one_root_does_not_hide_readable_source(tmp_path):
    first_root, second_root = tmp_path / "a", tmp_path / "b"
    path = skill(first_root)
    second_root.mkdir()
    alias = second_root / "alias"
    alias.symlink_to(path.parent, target_is_directory=True)
    assert C.sync_catalog([str(first_root), str(second_root)])["current"] == 1
    alias.unlink()
    result = C.sync_catalog([str(first_root), str(second_root)])
    assert result["current"] == 1 and result["missing"] == 0
    second_root.rmdir()
    result = C.sync_catalog([str(first_root), str(second_root)])
    assert result["current"] == 1 and result["unavailable"] == 0


def test_identical_content_is_duplicate_but_not_name_conflict(tmp_path):
    root = tmp_path / "skills"
    path = skill(root)
    other = root / "second" / "SKILL.md"
    other.parent.mkdir()
    other.write_bytes(path.read_bytes())
    summary = C.sync_catalog([str(root)])
    assert not summary["name_conflicts"]
    assert summary["repeated_names"] and summary["content_duplicates"]
    found = C.search_skills("compiler")["skills"]
    assert len(found) == 1 and not found[0]["name_conflict"]
    assert found[0]["status_basis"] == "last_catalog_sync"
    assert found[0]["source_check"] == "read_skill"


@pytest.mark.parametrize("args", [{"limit": 0}, {"limit": 21}, {"max_tokens": 100}, {"max_tokens": 50001}])
def test_public_search_limits_match_tool_contract(args):
    with pytest.raises(ValueError):
        C.search_skills("compiler", **args)


def test_exact_skill_name_terms_outrank_incidental_long_descriptions(tmp_path):
    root = tmp_path / "skills"
    skill(root, "code", name="code-review", description="Review source changes")
    skill(root, "unrelated", name="azure-compliance", description="security review correctness tests " * 100)
    C.sync_catalog([str(root)])
    result = C.search_skills("review code security correctness tests")
    assert result["skills"][0]["name"] == "code-review"
    assert all(item["name"] != "azure-compliance" for item in result["skills"])
    azure = C.search_skills("Azure compliance security review correctness tests")
    assert azure["skills"][0]["description_truncated"] is True
