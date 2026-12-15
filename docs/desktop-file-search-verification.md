# First-stage verification

- 43 focused and compatibility tests passed (file search, desktop setup, Atlas, security, retrieval modes).
- 24 feature tests passed again in the integrated local installation.
- Ruff and whitespace checks passed. Wheel built; all three app modules/assets present.
- Browser checks: filename search, fingerprint-group expansion control and saved-text preview rendered correctly. Finder selected the exact disposable test file. Quick Look request succeeded.
- Live hybrid retrieval returned existing SP records; saved SP presentation text rendered. Original Windows paths were correctly marked unavailable with file actions disabled.
- Repeated shortcut setup produced one owned launcher. CLI service startup and reuse succeeded. Launcher shell syntax and macOS plist validation passed.
- Graph database, WAL, source/lineage/handoff sidecars and configuration SHA256 hashes matched the pre-integration baseline. Existing source files outside the intended feature changes remained unchanged.

Limitations: Computer Use denied access to the new Cartograph app bundle, so Finder double-click launch was not verified. Actual OS reboot and Windows/Linux native integration were not tested. Current-byte duplicate verification, authoritative revision families, whole-laptop ingestion and coverage UI are later stages. Browser cancellation does not abort an in-flight model call. No GitHub push or public release was performed.
