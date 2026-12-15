# Sources and assistant context

Open **Sources** from an updated Atlas server, or `/library` on that server. Existing long-lived servers and MCP sessions must be restarted/reconnected to load the new Python code. The Atlas link stays hidden on older servers. No client config is changed automatically.

Browse by project, filename and extension. **Hide in this view** controls only the Sources browser; Atlas's nodes represent projects, not files. **Show hidden files** reveals them again. **Exclude from assistants** hides the exact stored path from new Cartograph source retrieval (including duplicate records at that path), skips it in subsequent ingestion, and retains its old records. Exclusion affects keyword and semantic result expansion, entity evidence and source snapshots. Related-project edges involving an affected project are conservatively suppressed from assistant queries because old edges do not have complete file provenance. Physical index coverage still counts all retained chunks.

Preferences live separately in `graph.sqlite.library.sqlite`; the graph is not deleted or rebuilt. These are Cartograph retrieval controls, not operating-system permissions: they cannot prevent a separate filesystem tool from reading the file. Exclusion does not erase prior conversations, free-text memories, exported packs or copies at different paths. Historical MCP packets explicitly referencing an excluded path are refused rather than silently rewritten. A corrupt preference database fails closed. Reconnect old MCP sessions before relying on the new exclusions.

## Adding selected sources

1. Enter a project name and absolute folder location (copy it from Finder/File Explorer).
2. Click **Find supported files**, select files, then **Preview selected files**.
3. Review the filenames and counts; **Add these files** checks the preview again and uses the existing append-only intake transaction.

**Platform support:** the preview/add selective-intake and source-repair paths require POSIX directory-handle primitives (Linux/macOS). On Windows they fail before writes; normal supported-format CLI ingestion, source browsing, exclusions and MCP retrieval remain available.

Folder browsing examines at most 3,000 entries, 200 supported filenames and four nested levels. It never traverses symlinks and skips hidden/configured ignore folders. A partial listing says so. Preview/add accepts at most 20 files, 5 MiB each and 20 MiB total. Extracted text is bounded to two million characters per file and 2,000 chunks per batch. Changed existing files reject the batch; this UI is not a destructive replacement or pruning operation. Use the existing freshness-repair workflow for supported changed local source text.

Supported documents: PPTX (actual slide order and correctly related speaker notes), DOCX, XLSX, ODP, ODT, PDF with an installed PDF backend, EPUB and HTML. CSV/TSV/log files, existing source/text formats and notebooks are also supported. Files remain local. Files are not executed and external document links are not fetched. ZIP-based document members and expanded size are bounded; generic archives are not accepted. Spreadsheet reading is currently limited to 2,000 rows per sheet. Images, slide charts without embedded text, handwriting, video/audio, legacy PPT/DOC/XLS and unsupported binary formats are not fully understood. Scanned PDFs need the separately configured OCR workflow; this selected-intake UI does not run OCR.

Successful additions become immediately searchable by keyword. Embedding/index jobs remain separate (`carto index`). New files get extracted entities and up to three additive connections to projects with matching specific paper/repository/model/dataset entities. Each connection retains file/chunk IDs for both sides. Shared-entity evidence is a discovery relationship, not an operational dependency or proof that an experiment succeeded. Linking failure reports partial completion while retaining successfully added files; old edges are never cleared by this flow.

## Assistant compatibility

- `library_files` is a read-only MCP source inventory with filters and pagination; hidden and excluded entries are omitted.
- `library_context` builds the same cited, scoped context used by the Sources page. Existing `task_context` and evidence tools remain the preferred agent workflow.
- Setup snippets are generated with the existing `carto connect` implementation for Claude Desktop/Code, Codex, Cursor, VS Code, Windsurf, Gemini CLI, Cline, Zed, Continue, LM Studio and Goose. They default to read-only. Availability of tools still needs verification in each actual client after connection; snippets are not proof of a working connection.
- **Prepare context**, review it, then **Copy context** works with ChatGPT and other chat interfaces without uploading anything automatically. Official ChatGPT custom MCP connectors use SSE/streaming HTTP; this change does not pretend local stdio is a remote connector and does not publish the graph or open a tunnel.

Official references checked December 14, 2026:
- https://developers.openai.com/api/docs/guides/custom-mcp-server
- https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop
