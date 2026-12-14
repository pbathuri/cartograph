# Automatic local skill catalog refresh

Writable Cartograph lifecycle entry points can call
`ensure_catalog_refresh(allow_write=True)`. Read-only callers default to no
filesystem access and no writes. The existing nightly `carto improve` pipeline
forces this refresh before ingestion and reports incomplete refreshes as failed
steps while continuing unrelated maintenance.

The refresh reads `~/.agents/skills`, `~/.codex/skills`, and roots already added
explicitly with `carto skills sync --root …`. Missing default roots that have never
been cataloged are ignored. It does not search the web, download packages,
install dependencies, execute skill scripts, or activate instructions. Plugin
cache directories are included only if explicitly cataloged.

A cross-process receipt in `~/.cartograph/skills/refresh.json` debounces attempts
for 15 minutes. `carto skills status` includes that receipt. Forced nightly
refresh bypasses the interval. Catalog changes and root-set changes invalidate
the interval; missing or unreadable sources remain visible. A recent partial or
failed attempt remains partial or failed rather than becoming a false success.
Exact-version reads still check current source bytes: a recent refresh is not a
promise that every file stayed unchanged.

Automatic scanning has a cooperative 10-second scan/read budget, at most 64
roots, at most 50,000 directories and 10,000 discovered skill files across all
roots, at most 64 MiB of skill-file reads, and at most 1 MiB per `SKILL.md`. These checks bound traversal and bytes; they do not
interrupt a filesystem operation blocked in the kernel. Partial scans retain
all prior versions and mark unobserved sources unavailable rather than missing.
No new scheduled job is installed; the existing nightly job picks up the step.

Refresh and catalog writes use nonblocking OS locks and atomic replacement.
A crash releases the OS guard; catalog lock takeover requires a recorded PID
known to be dead. Empty or unrecognized legacy lock files fail closed for manual
inspection. Corrupt catalog history is never overwritten. Symbolic or hardlinked
refresh targets are refused.

Managed or frozen catalogs can explicitly set `CARTOGRAPH_SKILL_AUTO_REFRESH=0`.
This disables only automatic lifecycle refresh, including forced nightly calls,
and returns a `disabled` receipt without filesystem access. Explicit
`carto skills sync` remains available. The isolated live-agent evaluation bridge
sets this flag so its seeded catalog remains frozen while permitted journal
writes continue to work. Production startup is enabled by default; the opt-out
is not installed in the user configuration. Read-only mode still takes priority
and returns a `read_only` receipt.
