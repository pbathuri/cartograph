"""Local file-search application and owned macOS desktop launcher. No graph writers."""

from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

from .config import db_path, home
from .file_search import perform_action, preview, search_files
from .storage import Store

ROOT = Path(__file__).resolve().parent.parent
APP_ID = "org.cartograph.files"
START_PORT = 8790


def build_id() -> str:
    from .capabilities import source_fingerprint
    h = hashlib.sha256(source_fingerprint().encode())
    h.update((str(ROOT) + "\0" + sys.executable).encode())
    h.update((Path(__file__).parent / "viz" / "files.html").read_bytes())
    return h.hexdigest()[:20]


def service_id() -> dict:
    return {
        "application": APP_ID,
        "protocol": 1,
        "build": build_id(),
        "workspace": hashlib.sha256(str(home().resolve()).encode()).hexdigest(),
    }


def make_server(port: int) -> ThreadingHTTPServer:
    secret = secrets.token_urlsafe(32)
    search_lock = threading.Lock()
    service = service_id()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, status, value, content_type="application/json"):
            raw = value.encode() if isinstance(value, str) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'nonce-"
                + secret
                + "'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def allowed(self, token=False):
            host = self.headers.get("Host", "")
            expected = f"127.0.0.1:{self.server.server_port}"
            origin = self.headers.get("Origin")
            if (
                host != expected
                or (origin and origin != "http://" + expected)
                or self.headers.get("Sec-Fetch-Site") == "cross-site"
            ):
                self.send(403, {"error": "Only the local Cartograph window can access this service."})
                return False
            if token and not secrets.compare_digest(self.headers.get("X-Carto-Session", ""), secret):
                self.send(403, {"error": "Reload the Cartograph window."})
                return False
            return True

        def do_GET(self):
            if not self.allowed():
                return
            if self.path == "/health":
                return self.send(200, service)
            if self.path == "/":
                html = (Path(__file__).parent / "viz" / "files.html").read_text().replace("__SESSION__", secret)
                return self.send(200, html, "text/html")
            self.send(404, {"error": "Not found"})

        def do_POST(self):
            if not self.allowed(token=True):
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError("Invalid request size.")
                if self.headers.get("Content-Type") != "application/json":
                    raise ValueError("JSON required.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("Invalid request.")
                if not db_path().is_file():
                    raise ValueError("No graph yet. Run carto init, then ingest your chosen folders.")
                store = Store(db_path(), read_only=True)
                if self.path == "/search":
                    q = data.get("query")
                    if not isinstance(q, str):
                        raise ValueError("Enter a search description.")
                    if not search_lock.acquire(blocking=False):
                        return self.send(409, {"error": "A search is finishing. Try again in a moment."})
                    try:
                        result = search_files(store, q, secret, semantic=data.get("semantic", True) is True,
                                              local_assistant=data.get("local_assistant", True) is True,
                                              file_type=data.get("file_type", "all"))
                    finally:
                        search_lock.release()
                    return self.send(200, result)
                if self.path == "/relations":
                    from .file_relations import inspect_relations

                    ids = data.get("ids")
                    if not isinstance(ids, list):
                        raise ValueError("Choose files from the search results.")
                    if not search_lock.acquire(blocking=False):
                        return self.send(409, {"error": "A search or comparison is finishing. Try again shortly."})
                    try:
                        return self.send(200, inspect_relations(store, ids))
                    finally:
                        search_lock.release()
                if self.path in {"/preview", "/action"}:
                    fid = data.get("id")
                    if not isinstance(fid, int) or isinstance(fid, bool):
                        raise ValueError("Invalid indexed file.")
                    if self.path == "/preview":
                        return self.send(200, preview(store, fid))
                    token = data.get("token", "")
                    if not isinstance(token, str):
                        raise ValueError("Invalid file token.")
                    perform_action(store, fid, data.get("action"), token, secret)
                    return self.send(200, {"ok": True})
                self.send(404, {"error": "Not found"})
            except (ValueError, TypeError, OSError) as exc:
                self.send(400, {"error": str(exc)[:300]})
            except Exception:
                self.send(500, {"error": "Search could not complete. Try keyword search or check your local index."})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


def health(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=0.3) as response:
            return json.loads(response.read(4096))
    except (OSError, URLError, ValueError):
        return None


def launch(*, open_browser=True) -> str:
    """Find matching service or detach one; no index-builder/service restarts."""
    expected = service_id()
    for port in range(START_PORT, START_PORT + 20):
        found = health(port)
        if found == expected:
            url = f"http://127.0.0.1:{port}/"
            if open_browser:
                webbrowser.open(url)
            return url
        if found is not None:
            continue
        command = [sys.executable, "-m", "cartograph.desktop", "--serve", "--port", str(port)]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        env["CARTOGRAPH_HOME"] = str(home().resolve())
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        child = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(60):
            if health(port) == expected:
                url = f"http://127.0.0.1:{port}/"
                if open_browser:
                    webbrowser.open(url)
                return url
            if child.poll() is not None:
                break
            time.sleep(0.1)
        else:
            child.terminate()  # Only the process this launcher just created.
            child.wait(timeout=5)
    raise RuntimeError("Could not start Cartograph file search. Ports 8790–8809 may be occupied.")


def shortcut_files() -> dict[str, bytes]:
    bootstrap = "import sys; sys.path.insert(0, " + repr(str(ROOT)) + "); from cartograph.desktop import main; main()"
    script = (
        "#!/bin/sh\nexport CARTOGRAPH_HOME="
        + shlex.quote(str(home().resolve()))
        + "\nexec "
        + shlex.quote(sys.executable)
        + " -c "
        + shlex.quote(bootstrap)
        + "\n"
    )
    return {
        "Contents/MacOS/Cartograph": script.encode(),
        "Contents/Info.plist": plistlib.dumps(
            {
                "CFBundleExecutable": "Cartograph",
                "CFBundleName": "Cartograph",
                "CFBundleIdentifier": APP_ID,
                "CFBundleVersion": "1",
                "CFBundlePackageType": "APPL",
                "LSUIElement": True,
            }
        ),
    }


def _owned(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("Refusing to modify a shortcut symlink.")
    try:
        manifest = json.loads((path / "cartograph-launcher.json").read_text())
        if manifest["application"] != APP_ID:
            raise ValueError("Not a Cartograph-owned launcher.")
        expected = set(manifest["files"]) | {"cartograph-launcher.json"}
        actual = {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()}
        directories = {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_dir()}
        if (
            actual != expected
            or directories != {"Contents", "Contents/MacOS"}
            or any(p.is_symlink() for p in path.rglob("*"))
        ):
            raise ValueError("Launcher has other files; leaving it untouched.")
        for name, digest in manifest["files"].items():
            if name not in shortcut_files() or hashlib.sha256((path / name).read_bytes()).hexdigest() != digest:
                raise ValueError("Launcher was modified; leaving it untouched.")
        return manifest
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError("An unrelated or incomplete Cartograph.app already exists; leaving it untouched.") from exc


def install_shortcut(desktop: Path | None = None) -> Path:
    if sys.platform != "darwin":
        raise ValueError("Automatic desktop shortcuts currently support macOS. Use carto files on this platform.")
    desktop = desktop or Path.home() / "Desktop"
    if not desktop.is_dir():
        raise ValueError("Desktop folder is unavailable; use carto files or --desktop with an existing folder.")
    target = desktop / "Cartograph.app"
    contents = shortcut_files()
    if target.exists() or target.is_symlink():
        _owned(target)
        if all((target / name).read_bytes() == body for name, body in contents.items()):
            return target
        # Keep a uniquely named hidden recovery copy; repeated upgrades remain safe.
        previous = desktop / (".Cartograph-launcher-" + secrets.token_hex(12) + ".app")
        if previous.exists() or previous.is_symlink():
            raise ValueError("Launcher backup name collision; retry setup.")
    else:
        previous = None
    temp = Path(tempfile.mkdtemp(prefix=".cartograph-", dir=desktop))
    try:
        for name, body in contents.items():
            p = temp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body)
        (temp / "Contents/MacOS/Cartograph").chmod(0o755)
        (temp / "cartograph-launcher.json").write_text(
            json.dumps(
                {
                    "application": APP_ID,
                    "files": {name: hashlib.sha256(body).hexdigest() for name, body in contents.items()},
                }
            )
        )
        if previous:
            target.rename(previous)
        try:
            temp.rename(target)
        except OSError:
            if previous:
                previous.rename(target)
            raise
    finally:
        if temp.exists():
            shutil.rmtree(temp)
    return target


def remove_shortcut(desktop: Path | None = None) -> None:
    target = (desktop or Path.home() / "Desktop") / "Cartograph.app"
    _owned(target)
    shutil.rmtree(target)  # Only verified, unmodified launcher-owned files. Never graph/user files.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=START_PORT)
    args = parser.parse_args()
    if args.serve:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        make_server(args.port).serve_forever()
    else:
        print(launch())


if __name__ == "__main__":
    main()
