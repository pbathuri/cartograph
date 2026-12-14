"""Third-party model diagnostics must not corrupt JSON CLI/MCP output."""
import io
import json
import sys
import types

from cartograph import embed, mcp_server


def test_model_load_diagnostics_go_to_stderr(monkeypatch, capsys):
    def model(*args, **kwargs):
        print("model loaded diagnostic")
        return types.SimpleNamespace()
    monkeypatch.setitem(sys.modules, "sentence_transformers", types.SimpleNamespace(SentenceTransformer=model))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace())
    monkeypatch.setattr(embed, "_MODEL", None)
    embed._model("fake")
    output = capsys.readouterr()
    assert output.out == ""
    assert "model loaded diagnostic" in output.err


def test_protocol_keeps_original_stream_during_warmup_redirect(monkeypatch):
    original, redirected = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", original)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n'))
    monkeypatch.setenv("CARTOGRAPH_MCP_WARM", "1")

    class WarmThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            monkeypatch.setattr(sys, "stdout", redirected)

    import threading
    monkeypatch.setattr(threading, "Thread", WarmThread)
    mcp_server.serve()
    assert json.loads(original.getvalue())["result"] == {}
    assert redirected.getvalue() == ""
