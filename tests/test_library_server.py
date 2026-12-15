import json
import pytest
from cartograph.platform_support import supports_secure_file_ops
from test_studio_server import server, _get, _post  # noqa: F401
from cartograph.config import db_path
from cartograph.storage import Store


def test_library_controls_and_auth(server):  # noqa: F811
    port, token = server
    code, html, _ = _get(port, "/library")
    assert code == 200 and "Exclude from assistants" in html and "__CARTO_TOKEN__" not in html
    assert token in html
    assert _post(port, "/api/library/preference", {"file_id": 1, "excluded": True})[0] == 403
    code, body, _ = _get(port, "/api/library/info")
    data = json.loads(body)
    assert ".pptx" in data["formats"] and "claude-desktop" in data["clients"] and "codex" in data["clients"]
    assert "--read-only" in data["clients"]["claude-desktop"]["config"]


@pytest.mark.skipif(not supports_secure_file_ops(), reason="Descriptor-pinned selective intake requires POSIX")
def test_library_preview_apply_change_detection(server, tmp_path):  # noqa: F811
    port, token = server
    headers = {"X-Carto-Token": token}
    folder = tmp_path / "sources"
    folder.mkdir()
    source = folder / "notes.txt"
    source.write_text("astroquasar selected context")
    args = {"project": "Reading", "root": str(folder), "paths": ["notes.txt"]}
    _, preview = _post(port, "/api/library/preview", args, headers)
    assert preview["dry_run"] and preview["files_planned"] == 1
    source.write_text("changed astroquasar source")
    _, result = _post(port, "/api/library/add", dict(args, expected_files=preview["files"]), headers)
    assert "preview" in result["error"].lower()
    assert Store(db_path(), read_only=True).stats()["files"] == 0
    _, preview = _post(port, "/api/library/preview", args, headers)
    _, result = _post(port, "/api/library/add", dict(args, expected_files=preview["files"]), headers)
    assert result["chunks_added"] == 1
    fid = result["new_file_ids"][0]
    _, pref = _post(port, "/api/library/preference", {"file_id": fid, "excluded": True}, headers)
    assert pref["ok"]
    _, context = _post(port, "/api/library/context", {"query": "astroquasar"}, headers)
    assert "changed astroquasar source" not in context["markdown"]
