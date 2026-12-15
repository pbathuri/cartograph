# Local assisted file search

Cartograph Files offers the same file-oriented search through its desktop page,
`carto files-search`, and the `library_search` MCP tool. The graph stays read-only.
The optional local assistant checkbox starts enabled; standard filename, keyword
and vector retrieval remain available if local inference is disabled, unavailable,
busy, low on power, or returns an invalid answer.

The original query is always retained. A local model can suggest at most two extra
lexical searches and reorder only the already retrieved, permitted file IDs.
Names and bounded saved-text snippets are sent only to the configured loopback
Ollama server; paths, desktop action tokens and raw files are not model inputs.
The existing embedding model is queried once for the original description, not
again for every rewrite. Exact basename matches skip model and content retrieval.
Partial literal filename matches retain priority over model-ranked candidates.

Results show their indexed project, up to three actual stored project connections,
and citation handles for retrieved passages. Connections are discovery evidence,
not verified dependencies. Model rationale is separately labeled a suggestion.
Only saved indexed text is used; original-file freshness and duplicate identity
are not inferred from model output.

Hidden and assistant-excluded files are removed before candidate text reaches the
model, including filename-only matches and imported duplicates with the same
stored path. Project links affected by those policies are suppressed. Preferences
are checked again before reranking and returning results. A preference change
while a search is running rejects that response and asks for a fresh search.

## Commands and agent access

```sh
carto files
carto files-search "corneal permeability presentation"
carto files-search "report.pdf" --keyword
carto files-search "corneal permeability" --no-local-assistant
```

`library_search` accepts `query`, optional boolean `semantic` and
`local_assistant`, and a `limit` from 1 to 100. It returns file IDs, saved evidence,
project connections and explicit local-assistant/cache status. It offers no native
open/reveal/preview capability tokens. Expand cited evidence with the existing
Cartograph evidence tools before relying on it. A model-selected candidate is not
proof of relevance or task completeness. All reads honor source exclusions.

Local inference adds a bounded request cost for natural-language queries. Cached
requests and exact filenames avoid repeated inference; this implementation does
not claim a measured improvement in retrieval quality or latency until tested on
representative tasks. The served page reports whether assistance was active,
cached, deferred for power or unavailable. Desktop build identity covers the new
local-search module so a fresh launcher can distinguish older running services.

The implementation adapts AI File Sorter's architectural ideas of bounded local
analysis, caches and a shared headless/UI flow. No AI File Sorter implementation
code is copied. Search never moves, renames, reingests or prunes files.

## Choose a file kind

Use the File type selector for **PDFs only**, Word documents, Presentations,
Spreadsheets, Images, Code, or Text & notes. All files keeps the existing behavior.
For example, choose PDFs only and describe the paper in ordinary language; no
programming syntax is required. The same restriction is available to agents and
the terminal:

```sh
carto files-search "corneal permeability" --type pdf
```

The MCP `library_search` argument is `file_type="pdf"`. Filters are explicit;
Cartograph does not guess the type from your identity or silently change it.
Filename and keyword candidates are restricted before ranking limits and before
candidate text reaches the local model. Semantic vector candidates remain drawn
from a bounded global search, while a separate type-filtered lexical search keeps
PDF matches discoverable even when other file types dominate global candidates.
This does not promise exhaustive semantic recall. Hidden/excluded source policies
remain in effect, and all scope views live only in the read-only connection's
temporary schema. No graph records or embeddings are rewritten for filters.

## Set up an existing local model

Install Ollama separately from its official distribution and install the local model you choose explicitly. Cartograph does not download models or install a background service. For the default model, run `ollama pull qwen2.5:3b` yourself if it is not already present. Start an isolated loopback server, for example:

```sh
OLLAMA_HOST=127.0.0.1:11435 ollama serve
```

Create `~/.cartograph/local-search.json` (or the equivalent file inside `CARTOGRAPH_HOME`):

```json
{"enabled": true, "endpoint": "http://127.0.0.1:11435", "model": "qwen2.5:3b", "timeout": 8}
```

Only an explicit `127.0.0.1` HTTP endpoint is accepted. The selected model must appear in the local server inventory with a digest and without a remote-model or remote-host declaration. Cloud-backed models are rejected even if the server itself uses loopback. Use your own existing model directory configuration; an unavailable external model drive causes normal-search fallback. On macOS, uncached generation is deferred when AC power is absent or battery charge is at most 20 percent. Exact filenames avoid inference; cached outputs do not establish improved relevance or speed.

The model receives at most twelve candidate names and bounded snippets, promotes at most five known IDs and gives at most three short rationales. All other candidates are retained deterministically. Each request has a bounded timeout; two local inference stages can add latency. Cache entries depend on model, corpus, index and policy state. Model output cannot authorize native file actions.
