# Historical first-stage verification

- 43 focused and compatibility tests passed (file search, desktop setup, Atlas, security, retrieval modes).
- 24 feature tests passed again in the integrated local installation.
- Ruff and whitespace checks passed. Wheel built; all three app modules/assets present.
- Browser checks: filename search, fingerprint-group expansion control and saved-text preview rendered correctly. Finder selected the exact disposable test file. Quick Look request succeeded.
- Live hybrid retrieval returned existing SP records; saved SP presentation text rendered. Original Windows paths were correctly marked unavailable with file actions disabled.
- Repeated shortcut setup produced one owned launcher. CLI service startup and reuse succeeded. Launcher shell syntax and macOS plist validation passed.
- Graph database, WAL, source/lineage/handoff sidecars and configuration SHA256 hashes matched the pre-integration baseline. Existing source files outside the intended feature changes remained unchanged.

Limitations: Computer Use denied access to the new Cartograph app bundle, so Finder double-click launch was not verified. Actual OS reboot and Windows/Linux native integration were not tested. Current-byte duplicate verification, authoritative revision families, whole-laptop ingestion and coverage UI are later stages. Browser cancellation does not abort an in-flight model call. No GitHub push or public release was performed.


## 2.3 release integration

The completed desktop and discovery commits were integrated on top of2.2, retaining source controls and the white Atlas theme. Release fixes bind service reuse to shared retrieval/exclusion code and enforce exclusions even for writable Store callers. Native actions are disabled on unsupported platforms; metadata audits use physical retained records, Windows paths and configured decimal size limits. Current-byte checks reuse the existing portable stat/descriptor identity helper.

Local full integration tests:1066 passed,5 skipped before the additional bounded-inventory regression. Ruff, source/wheel builds and Twine checks passed. A disposable macOS app bundle launched a separate file-search browser page against a toy graph, and accessibility inspection showed a result for its test file. The transient app itself has no window and Computer Use timed out while selecting it; subsequent browser inspection confirmed it opened. Preview/action GUI automation was inconsistent, so no new claim of Finder double-click, native action or reboot verification is made. Prior manual checks above are historical. All new tests use disposable files; no live graph is migrated or rebuilt.
