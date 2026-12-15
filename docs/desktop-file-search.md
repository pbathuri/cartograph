# Desktop file search (first stage)

Run `carto files`, or open **Cartograph.app** on the macOS Desktop. This is a local browser application, not a native document editor. It opens a single search box, results and a saved-text preview. The launcher starts the local service as needed and reuses a healthy instance for the same installation and workspace.

`carto init` automatically installs the macOS launcher. Use `carto init --no-desktop-shortcut` to opt out. Existing users can run `carto desktop-shortcut` without rerunning setup or changing their configuration. `carto desktop-shortcut --desktop /existing/folder` chooses a different location. `carto desktop-shortcut --remove` removes only an unchanged, owned launcher; it never deletes the graph. Setup refuses unrelated or modified app bundles. Upgrades retain a uniquely named hidden copy of the previous owned launcher alongside the new one. Moving/uninstalling the Python environment requires recreating the shortcut.

No login item is installed. A launcher click after reboot starts the service without a terminal. The browser tab can be closed independently; its local service remains available. Windows/Linux users can use `carto files` and saved-text previews, but native shortcuts and file actions are currently macOS-only and are not claimed as supported on other platforms.

## Search and file actions

Enter a filename or description. Filename candidates are combined with Cartograph's existing hybrid retrieval. Meaning-based retrieval uses the existing semantic index and already-cached model; the launched process enforces offline model loading and falls back to keyword retrieval when unavailable. The first semantic query can take longer. Uncheck meaning-based search for keywords only. Searches are explicit, bounded and serialized to avoid duplicate model workers; a second concurrent search receives a clear retry message. Cancelling the browser request discards obsolete results but does not forcibly interrupt an in-flight model call.

Use Cmd/Ctrl-K to focus search, Down to focus a result, Up/Down between result titles, Enter to preview, Tab for actions, and Escape to dismiss an in-flight result.

- **Preview text** shows bounded saved indexed text, which may be partial or old.
- **Open** opens allowed document formats. Source-code formats open explicitly in TextEdit. Executable and active formats (including scripts, HTML and macro-enabled Office files) are not launched.
- **Quick Look** uses macOS preview for allowed document formats.
- **Reveal in Folder** selects the resolved indexed file in Finder.

File actions accept indexed IDs rather than arbitrary paths and revalidate the file observation captured in the result. Missing/disconnected/imported Windows originals remain searchable through saved text, with file actions disabled. A narrow check-to-open race against a malicious local file replacement is not eliminated; the service is intended for trusted local user files.

Groups share the stored indexed fingerprint among returned candidates. They are not fresh byte-duplicate verification, exhaustive duplicate inventories or authoritative revision families. The app does not pick a “latest” version from modification time alone. Revision lineage and duplicate byte verification are future stages.

## Preservation and security

The app opens the graph with SQLite `mode=ro`; no ingestion, pruning, graph rebuild, source repair, file moves or deduplication occurs. Its UI and preview render source content as text. The service binds only to127.0.0.1 on8790–8809, checks exact Host and same-origin browser requests, requires a process-local token for searches/previews/actions, and has no remote assets or telemetry. Existing Atlas services and index builders are untouched. There is no new dependency.

## Validation and release

Run `python -m pytest tests/test_desktop_files.py tests/test_atlas.py tests/test_security.py tests/test_retrieval_modes.py -q` and Ruff on changed Python files. Build a wheel with `python -m pip wheel . --no-deps --no-build-isolation`; verify it contains desktop.py, file_search.py and viz/files.html. Test Finder launch and native actions on macOS before release. Actual OS reboot and cross-platform native behavior require manual validation; automated tests do not establish them.

This first stage does not inventory or ingest the entire laptop. Broader ingestion, explicit coverage reporting, current-byte duplicate checks and version-family review remain separate, preservation-sensitive stages. Review changes and select a new package version before publishing; building this branch does not publish a release.
