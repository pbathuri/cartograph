"""File search uses a read-only graph; launcher/action tests never open user files."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import threading

import pytest
from typer.testing import CliRunner

from cartograph import desktop as D, file_search as F
from cartograph.config import db_path
from cartograph.storage import Store


@pytest.fixture
def corpus(tmp_path):
    store = Store(db_path())
    pid = store.upsert_project("research", str(tmp_path))

    def add(name, text="", fingerprint=None, raw_path=None):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        fid = store.upsert_file(
            pid, raw_path or str(path), path.suffix, fingerprint, size=path.stat().st_size, mtime=path.stat().st_mtime
        )
        if text:
            store.add_chunks(fid, [text])
        return fid, path

    return Store(db_path(), read_only=True), add


def test_file_search_preview_and_graph_preservation(corpus):
    store, add = corpus
    fid, path = add("budget.csv", "previous assumptions and expected portfolio allocation")
    add("other.txt", "unrelated evidence")
    before = hashlib.sha256(db_path().read_bytes()).hexdigest()
    results = F.search_files(store, "budget.csv", "secret", semantic=False)
    first = results["groups"][0][0]
    assert first["id"] == fid and first["available"]
    assert first["can_open"] == (F.sys.platform == "darwin")
    assert first["can_reveal"] == (F.sys.platform == "darwin")
    assert F.preview(store, fid)["text"].startswith("previous assumptions")
    assert F.search_files(store, "portfolio allocation", "s", semantic=False)["groups"][0][0]["id"] == fid
    assert hashlib.sha256(db_path().read_bytes()).hexdigest() == before
    assert path.read_text().startswith("previous")


def test_unavailable_import_and_inventory_only(corpus):
    store, add = corpus
    fid, _ = add("archive.pdf", raw_path="C:/Storage/archive.pdf")
    hit = F.search_files(store, "archive.pdf", "s", semantic=False)["groups"][0][0]
    assert not hit["available"] and not hit["can_open"]
    assert F.preview(store, fid)["text"] == ""
    with pytest.raises(ValueError, match="unavailable"):
        F.perform_action(store, fid, "open", hit["action_token"], "s")


def test_duplicates_are_grouped_only_by_indexed_fingerprint(corpus):
    store, add = corpus
    add("one/budget.csv", "same", "abc")
    add("two/budget.csv", "different now", "abc")
    add("three/budget.csv", "third", None)
    result = F.search_files(store, "budget.csv", "s", semantic=False)
    assert sorted(map(len, result["groups"])) == [1, 2]
    assert "not verified" in result["notice"]


def test_literal_wildcards_not_match_every_file(corpus):
    store, add = corpus
    fid, _ = add("100%_done.txt")
    add("other.txt")
    result = F.search_files(store, "100%_done.txt", "s", semantic=False)
    assert [f["id"] for g in result["groups"] for f in g] == [fid]


def test_semantic_adapter_retains_file_identity(corpus, monkeypatch):
    from cartograph import retrieve as R

    store, add = corpus
    fid, _ = add("report.md", "opaque phrase")
    with store.cursor() as c:
        cid = c.execute("select id from chunks where file_id=?", (fid,)).fetchone()[0]
    monkeypatch.setattr(
        R,
        "retrieve",
        lambda *a, **k: R.RetrieveResult(
            query="meaning", method="hybrid", chunks=[{"chunk_id": cid, "chunk_text": "opaque phrase"}]
        ),
    )
    result = F.search_files(store, "meaning", "s")
    assert result["groups"][0][0]["id"] == fid and "hybrid" in result["method"]


@pytest.mark.parametrize("ext", [".sh", ".app", ".exe", ".webloc", ".html", ".pptm", ".docm"])
def test_executables_and_active_formats_never_open(corpus, monkeypatch, ext):
    store, add = corpus
    fid, path = add("danger" + ext)
    monkeypatch.setattr(F.sys, "platform", "darwin")
    monkeypatch.setattr(F.subprocess, "Popen", lambda *a, **k: pytest.fail("must not launch"))
    token = F.action_token(fid, F.identity(str(path)), "s")
    with pytest.raises(ValueError, match="disabled"):
        F.perform_action(store, fid, "open", token, "s")


def test_changed_file_and_wrong_token_fail_closed(corpus, monkeypatch):
    store, add = corpus
    fid, path = add("report.txt", "old")
    token = F.action_token(fid, F.identity(str(path)), "s")
    path.write_text("changed content")
    monkeypatch.setattr(F.subprocess, "Popen", lambda *a, **k: pytest.fail("must not launch"))
    for invalid in [token, "bad"]:
        with pytest.raises(ValueError, match="changed"):
            F.perform_action(store, fid, "open", invalid, "s")


def test_open_code_as_text_and_reveal_without_shell(corpus, monkeypatch):
    store, add = corpus
    fid, path = add("odd ' name.py", "print(1)")
    monkeypatch.setattr(F.sys, "platform", "darwin")
    calls = []
    monkeypatch.setattr(F.subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)))
    token = F.action_token(fid, F.identity(str(path)), "s")
    F.perform_action(store, fid, "open", token, "s")
    F.perform_action(store, fid, "reveal", token, "s")
    assert calls[0][0] == ["/usr/bin/open", "-a", "TextEdit", str(path)]
    assert calls[1][0] == ["/usr/bin/open", "-R", str(path)]
    assert all("shell" not in kw for _, kw in calls)


@pytest.fixture
def server(corpus):
    httpd = D.make_server(0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, corpus
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(server, method, path, data=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    conn.request(method, path, body=json.dumps(data) if data is not None else None, headers=headers or {})
    response = conn.getresponse()
    result = response.status, response.read().decode(), dict(response.getheaders())
    conn.close()
    return result


def test_http_auth_and_preview(server):
    httpd, (store, add) = server
    fid, _ = add("visible.txt", "<script>unsafe()</script>")
    code, page, headers = request(httpd, "GET", "/")
    assert code == 200 and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    token = re.search("const session='([^']+)'", page).group(1)
    auth = {"Content-Type": "application/json", "X-Carto-Session": token}
    assert request(httpd, "POST", "/preview", {"id": fid})[0] == 403
    assert request(httpd, "POST", "/preview", {"id": fid}, auth)[0] == 200
    assert request(httpd, "POST", "/preview", {"id": fid}, auth | {"Origin": "https://evil.test"})[0] == 403
    assert request(httpd, "GET", "/", headers={"Host": "evil.test"})[0] == 403
    assert request(httpd, "GET", "/", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(httpd, "POST", "/preview", {"id": "../secret"}, auth)[0] == 400
    assert request(httpd, "GET", "/../../etc/passwd")[0] == 404
    assert "textContent=text" in page and "innerHTML" not in page


def test_busy_search_returns_clear_status(server, monkeypatch):
    httpd, _ = server
    page = request(httpd, "GET", "/")[1]
    token = re.search("const session='([^']+)'", page).group(1)
    auth = {"Content-Type": "application/json", "X-Carto-Session": token}
    entered, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        entered.set()
        release.wait(5)
        return {"groups": []}

    monkeypatch.setattr(D, "search_files", slow)
    t = threading.Thread(target=lambda: request(httpd, "POST", "/search", {"query": "x"}, auth))
    t.start()
    assert entered.wait(2)
    try:
        assert request(httpd, "POST", "/search", {"query": "y"}, auth)[0] == 409
    finally:
        release.set()
        t.join()


def test_shortcut_install_repeat_upgrade_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(D.sys, "platform", "darwin")
    target = D.install_shortcut(tmp_path)
    before = (target / "Contents/MacOS/Cartograph").read_bytes()
    assert D.install_shortcut(tmp_path) == target
    assert before == (target / "Contents/MacOS/Cartograph").read_bytes()
    if os.name != "nt":
        assert (target / "Contents/MacOS/Cartograph").stat().st_mode & 0o111
    monkeypatch.setattr(D, "ROOT", Path("/a path/with spaces"))
    D.install_shortcut(tmp_path)
    assert len(list(tmp_path.glob(".Cartograph-launcher-*.app"))) == 1
    D.remove_shortcut(tmp_path)
    assert not target.exists() and db_path().parent.exists()


@pytest.mark.parametrize("collision", ["unrelated", "symlink", "modified", "extra"])
def test_shortcut_never_overwrites_user_work(tmp_path, monkeypatch, collision):
    monkeypatch.setattr(D.sys, "platform", "darwin")
    target = tmp_path / "Cartograph.app"
    if collision == "unrelated":
        target.mkdir()
    elif collision == "symlink":
        try:
            target.symlink_to(tmp_path / "elsewhere")
        except OSError:
            pytest.skip("Symlink creation unavailable on this host")
    else:
        D.install_shortcut(tmp_path)
        if collision == "modified":
            (target / "Contents/MacOS/Cartograph").write_text("user work")
        else:
            (target / "personal-note").write_text("user work")
    with pytest.raises(ValueError):
        D.install_shortcut(tmp_path)
    with pytest.raises(ValueError):
        D.remove_shortcut(tmp_path)
    assert target.exists() or target.is_symlink()


def test_setup_default_and_optout(monkeypatch):
    from cartograph.cli import app

    calls = []
    monkeypatch.setattr(D, "install_shortcut", lambda *a: calls.append(True) or Path("/fake/Cartograph.app"))
    runner = CliRunner()
    assert runner.invoke(app, ["init", "--yes"]).exit_code == 0
    assert calls == [True]
    assert runner.invoke(app, ["init", "--yes", "--no-desktop-shortcut"]).exit_code == 0
    assert calls == [True]


def test_launch_reuses_matching_service_without_spawning(monkeypatch):
    expected = D.service_id()
    monkeypatch.setattr(D, "health", lambda port: expected)
    monkeypatch.setattr(D.subprocess, "Popen", lambda *a, **k: pytest.fail("must reuse"))
    assert D.launch(open_browser=False) == "http://127.0.0.1:8790/"


def test_exact_filename_survives_candidate_limit(corpus):
    store, add = corpus
    for i in range(205):
        add(f"budget.csv notes/{i}.txt")
    fid, _ = add("budget.csv")
    assert F.search_files(store, "budget.csv", "s", semantic=False)["groups"][0][0]["id"] == fid


def test_relation_endpoint_requires_auth_and_returns_verified_groups(server):
    httpd, (store, add) = server
    a, _ = add("sample v1.txt", "identical")
    b, _ = add("sample v2.txt", "identical")
    page = request(httpd, "GET", "/")[1]
    token = re.search("const session='([^']+)'", page).group(1)
    auth = {"Content-Type": "application/json", "X-Carto-Session": token}
    assert request(httpd, "POST", "/relations", {"ids": [a, b]})[0] == 403
    code, body, _ = request(httpd, "POST", "/relations", {"ids": [a, b]}, auth)
    assert code == 200 and json.loads(body)["exact_duplicate_groups"] == [[a, b]]
    assert request(httpd, "POST", "/relations", {"ids": list(range(31))}, auth)[0] == 400


def test_source_exclusions_block_stale_results_and_writer_callers(corpus):
    from cartograph.source_library import set_preference
    from cartograph.file_relations import inspect_relations

    store, add = corpus
    fid, path = add('private-notes.txt', 'secretquasar research')
    token = F.action_token(fid, F.identity(str(path)), 's')
    set_preference(store, fid, excluded=True)
    writer = Store(store.path, initialize=False)
    assert F.search_files(writer, 'private-notes.txt', 's', semantic=False)['groups'] == []
    for operation in [lambda: F.preview(writer, fid), lambda: inspect_relations(writer, [fid]),
                      lambda: F.perform_action(writer, fid, 'open', token, 's')]:
        with pytest.raises(ValueError, match='no longer exists'):
            operation()
    with writer.cursor() as db:
        assert db.execute('SELECT count(*) FROM files WHERE id=?',(fid,)).fetchone()[0] == 1


def test_service_identity_tracks_shared_retrieval_code(monkeypatch):
    from cartograph import capabilities

    monkeypatch.setattr(capabilities, 'source_fingerprint', lambda: 'old-retrieval')
    old = D.service_id()
    monkeypatch.setattr(capabilities, 'source_fingerprint', lambda: 'new-exclusion-logic')
    assert old != D.service_id()


def test_relative_workspace_is_pinned_before_launch(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('CARTOGRAPH_HOME', 'relative-home')
    expected = D.service_id()
    calls = []
    monkeypatch.setattr(D, 'health', lambda port: expected if calls else None)
    def spawn(command, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(D.subprocess, 'Popen', spawn)
    assert D.launch(open_browser=False) == 'http://127.0.0.1:8790/'
    assert calls[0]['env']['CARTOGRAPH_HOME'] == str((tmp_path/'relative-home').resolve())
    import shlex
    assert shlex.quote(str((tmp_path/'relative-home').resolve())) in D.shortcut_files()['Contents/MacOS/Cartograph'].decode()
