# TODO

For retained `wont_fix` decisions, `—` means no implementation effort was estimated.
Existing estimates describe the declined work.

## Build planning and rendering

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-096 | open | low | small | Compatibility — native-lxml HTML output rejects codec aliases libxml can serialize and Python can decode under another name. | With the installed lxml, native serialization produced HTML bytes for `CP-1252`, `UCS-2` and `ISO-10646-UCS-4`, but `backends/lxml_output._project_html` passes those unchanged to Python's codec registry and raises. Normalize proven native aliases with verified byte order and retain the existing failure for genuinely unavailable encodings. Cover both unchanged markup and a removed void end tag. |
| REVIEW31-149 | open | low | small | Consistency — search model JSON text depends on whether the source was a spool. | `pipeline._search_doc` uses pretty JSON with ASCII escaping while `_write_search_json_xml` emits compact rows and literal Unicode. An XSLT copying the json node sees different text for the same items. Share the framing and escaping policy using the deployed streaming output as the reference. Cover empty and nested rows. |
| REVIEW31-160 | open | low | small | Observability — cleanup-only `ExitStack` scopes lose errors when several callbacks fail. | On Python 3.11 and 3.14, a cleanup scope opened while a build error was active dropped that error from the exception chain, and without one only the last-raised of several callback failures survived. `article_store.ArticleStore.close` and `pipeline._cleanup_stream_projection` use this form; other `ExitStack` users need checking. Reuse `filesystem.release_all`, preserve release order and the active error, and test one and several failures with and without a build error. |
| REVIEW33-008 | open | low | medium | Architecture — output registration and native serialization still share the planner. | `pipeline.py` owns `OutputManifest`, its collision trie, JSON sinks, model-file writers, native serializers and section planning. Move the manifest and path index behind the existing output recorder contract, then isolate sink and writer ownership. Keep cross-section order, retained-path conflicts and spool shutdown covered by the same planning checks. |
| REVIEW33-040 | open | low | small | Lifecycle — interrupted XSLT model writes depend on generator finalization to release spools. | `pipeline._write_sitemap_model_file` and `_write_search_model_file` iterate `_JsonLinesSink.values()` without the explicit closing used by `_write_search_json_xml`. A write or serialization error can leave the nested file reader alive. Scope both owned iterators and check immediate release on a failed write with the iterator still referenced. |
| REVIEW33-053 | open | low | small | Code duplication — article and RSS summaries repeat title and URL serialization. | `pipeline._article_xml` and `_rss_item_xml` differ only in the enclosing element. Share the inner serialization during REVIEW33-008, using the text policy from REVIEW33-052. Check identical tag order and escaping for listing, tag and feed output. |
| PERF-01 | wont_fix | low | — | Performance: XSL hashed per-section, not per-item | Intentional amortisation; per-item hash would re-read XSL N times. |
| PERF-02 | wont_fix | low | — | Performance: In-memory XML model hashed directly, not via temp file | Intentional optimisation; documented at use site. |
| DUP-01 | wont_fix | low | — | Code duplication: Section builders share a planning structure | Model construction differs by section; task creation already uses common XSLT/native helpers. |
| UNUSED-02 | wont_fix | low | — | Unused functions: `build_articles_section` / `build_index_section` / `build_tags_section` (pipeline.py) are dispatched through `_add_per_lang_tasks` | Intentional test seams covered by `tests/test_pipeline.py`; keep. |
| DOC-03 | wont_fix | low | — | Documentation: private helpers `_passes_cli_filters` / `_add_per_lang_tasks` (pipeline.py) carry no docstrings | Per AGENTS.md "default to no comments"; helpers are short and self-named. Skip. |
| DUP-02 | wont_fix | low | — | Code duplication: `_collect_cross_lang_plan` body repeats `if want(...): plan[...] = build_X_section(...)` | Each branch's call signature differs (projection vs sitemap_urls vs search_items); table-driving would obscure not clarify. Same rationale as DUP-01. |


## Article discovery and models

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-019 | open | low | small | API consistency — tag pagination delegates the index builder’s page-size check to callers. | `models.py:_tag_pages` divides by zero for `per_page=0` and accepts `True`. The public API currently delegates validation to callers in `models.SiteModelCtx.per_page` and `docs/configuration.md`. Share a positive non-boolean validator for paginated APIs and keep unpaginated and global tag calls valid. |
| REVIEW30-025 | open | low | small | Decoupling, contradictions — the XML view protocol omits operations used by article admission. | `docs/xml-source-views.md` describes independent views. `xml_contracts.XmlElement` has no `itertext`, while `xml_fields.scalar_text` calls it after comparing tags with lxml’s comment object. An independent view satisfying the declared interface cannot reliably supply commented scalar fields. Expose a scalar operation or complete the adapter contract and test an independent view. |
| REVIEW33-013 | open | low | small | Performance — duplicate-heavy tag counting visits every occurrence in Python. | `catalogue._TagCounts.add` checks membership for every repeated tag. Compare ordered raw-tag deduplication via `dict.fromkeys` plus a separate normalized-slug set against the current single set on ordinary, alias-heavy and unique inputs. Preserve first labels, distinct normalized counts and the reduced memory footprint. |
| SCAL-01 | wont_fix | low | — | Scalability: Tag grouping retains per-language article references | One traversal groups tag memberships; the memory cost is scoped to one language's tag pages. |
| CC-01 | wont_fix | low | — | Code complexity: `_stream_projections` collects multiple projections in one pass | The shared scan is intentional; helpers separate projection logic without additional article-discovery passes. |
| REL-02 | wont_fix | low | — | Reliability/correctness: `_stream_projections` tally counts published pages matching CLI filters | Correct by design; "Discovered N" counts selected article pages while shared projections retain their complete inputs. |


## Cache persistence

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-108 | open | low | medium | Scalability — opt-in cache activation scans the entire project even when there are no journals. | `cache_store.py:_has_pending_journal` exhausts an `os.walk` before reading migration records. It visits generated output, content and unrelated directories for a journal namespace check, and enumeration failure in any of them delays activation. Measure large roots and narrow the search using an authoritative journal inventory or safe traversal bounds. Keep coverage for active and retired journals after interruption. |
| REVIEW33-086 | open | low | small | Data governance, contradictions — fingerprint loading and cache recovery parse repeated keys differently from ownership. | `runtime.load_cache` and `cache_activity.CacheActivity.recover` use last-value-wins JSON, while `ownership.load_ownership` rejects repeated keys. An ambiguous generation or root can silently determine cache reuse or stamp retirement. Reuse the duplicate-field check from REVIEW33-063. Treat ambiguous fingerprints as a cache miss and defer retirement when its recovery evidence is ambiguous. |
| REL-01 | wont_fix | low | — | Reliability/correctness: `save_cache` swallows `TypeError` | Intentional: a broken cache write must never crash the build. |


## Asset mirroring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-152 | open | low | small | Performance — directory mtime churn invalidates an otherwise identical asset mirror. | `asset_mirror._asset_manifest` stores directory mtime, but `_asset_output_change` checks only directory existence and `_copy_asset_delta` never applies that time. A transient excluded lock can force full reconciliation. Define whether directory times matter and align comparison, copying and cache tests. |


## Native execution

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-048 | open | low | small | Observability — non-browser paths report browser errors. | `process_contracts.py:deadline_seconds` and `backends/processes.py:await_group_exit,open_session` call shared Saxon/image sessions browser sessions. Use neutral operation names or pass a command label through to diagnostics. |
| REVIEW31-161 | open | low | small | Contradictions, API correctness — the engines treat an explicit base URI for file sources differently. | `engines._lxml_input` always uses the source path as document base, while `backends.saxon_input._write_saxon_input` honours `xml_base_uri` for paths. A probe supplying `http://base/` got the path from lxml. Relative `document()` and `xml:base` results can therefore depend on the engine. Honour the argument in both engines and test path and byte inputs. |
| REVIEW31-162 | open | low | small | Contradictions, compatibility — SaxonC rejects symlinked XML sources that lxml accepts. | `backends.saxon_input._write_saxon_input` opens the unresolved path with `open_regular_file`, whose no-follow open raised `ELOOP` for a symlink to a regular file. `_lxml_input` resolves it first, as `docs/engines.md` states for lxml. Choose the lxml policy for both adapters, retain special-file rejection and the logical base URI, and test both. |
| REVIEW33-018 | open | low | medium | Lifecycle — long-lived engines retain every stylesheet revision. | `engines.XsltEngine._snapshots` retains each prepared graph and `LxmlEngine._compiled_stylesheet` keeps every compiled revision per thread. Repeated edits with a reused engine accumulate old trees. Measure retained state across revisions, define a release boundary for outstanding tokens and bound compiled reuse without invalidating planned transforms. |
| REVIEW33-019 | open | low | small | Performance — composed transforms repeat path and parameter admission. | `_DeferredEngine` inherits `XsltEngine._run_transform` with `_atomic_writer=False`, validates and creates parents, then delegates through the concrete engine’s `run` and atomic writer. Trace the repeated path walks and `require_parameters` calls. Let the actual writer own filesystem setup while keeping adapter checks for custom engines. |
| REVIEW33-096 | open | low | small | Lifecycle — fingerprint traversal can lose the newly opened directory descriptor. | `filesystem._FingerprintWalk._switch_directory` closes the old descriptor before assigning the checked replacement to `self.fd`. If the old close raises, outer cleanup sees the old number and the new descriptor has no owner. Transfer ownership before closing the old descriptor and verify cleanup on failure while descending and ascending. |


## Prepared builds and publication

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW33-005 | open | low | small | Lifecycle — interrupted article ingestion relies on implicit retirement of the discovery iterator. | `capture_adapter.Snapshot._capture` directly iterates the generator returned by `article_stream_factory`. If `ArticleStore.append` fails, `self.close()` handles the store but the discovery generator owns a separate SQLite traversal in `articles._discover_article_files`. `pipeline._fill_projection` has the same early-exit path and `iter_articles` creates the inner generator without explicitly closing it. Close owned iterators at both levels, allow plain iterables, and verify immediate settlement after store and projection failures with retained references. |
| REVIEW30-058 | blocked | low | small | Performance, contradictions — the catalog serializes duplicated fields and sorts paths on demand. | `composition.py:RouteCatalog.record` stores key and path in columns and again inside `asdict` JSON. `output_paths(inverse=True)` sorts an unindexed path. Profile a compact row schema and ordered path index against insertion cost and staged serialization. Contradiction with REVIEW30-154: this row removes `key` and `output_path` from the stored JSON because the columns already hold them, while REVIEW30-154 stores complete canonical serialized members, which contain both fields. Implementing one undoes the other's benefit. Blocked on an owner decision, informed by one benchmark of both layouts: compact rows assembled on read, or complete members emitted verbatim. The path index is independent of that choice. Then reconcile both rows and reopen the selected design. |
| REVIEW30-154 | blocked | low | small | Performance, contradictions — staged route serialization decodes each JSON record just to encode it again. | `composition.RouteCatalog.serialized_routes` is used by `publication_adapter._stage_publication`. Keep the catalog as cursor owner and benchmark storing and emitting canonical serialized members directly to `publication_json` after REVIEW30-058. Verify byte ordering, escaping and cleanup on partial iteration. Contradiction with REVIEW30-058: storing complete canonical members keeps the duplicated `key` and `output_path` that REVIEW30-058 removes, so this row cannot follow it as written. Blocked on the row-layout decision recorded in REVIEW30-058. |


## Generated-site validation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-085 | open | low | small | Observability — malformed search JSON reports the wrong line after streaming compaction. | A malformed object on line 1002 of a generated lookup file produced `line 81 column 2` from `validate_search`. `json_array._ArrayReader._refill` drops consumed characters without tracking the absolute position. Preserve source offsets across chunks and test a multiline error beyond one 64 KiB buffer. |
| REVIEW31-089 | open | low | small | Correctness — comment-split sitemap locations are rejected even with unambiguous scalar text. | `sitemap_document` rejected a location with a harmless inline XML comment joining two URL fragments, since `_sitemap_location` rejects all child nodes. Use consistent scalar XML semantics for comments and continue rejecting nested markup, multiple locations and empty values. |
| REVIEW31-157 | open | low | medium | Correctness, contradictions — strict search authority checks do not cover browser IDNA admission. | `search_destination.check_search_destination("https://foo\u200d.test", "https")` accepts a host with an invalid joiner context. The packaged `SearchClient.prepareIndex` rejects that row through the browser URL parser. Select a maintained UTS-46 implementation or prove equivalent host admission, with passing internationalized-host and failing contextual/bidi controls. |
| REVIEW33-079 | open | low | small | Contradictions, documentation — parallel page parsing counts physical groups. | `docs/generator-composition.md` says parallelism starts at 64 HTML candidates. `site_validation._page_reads` uses `len(groups)` after grouping physical aliases, so 64 logical names sharing a target still run serially. Specify distinct physical inputs and callback multiplicity. Check 63 and 64 groups with extra aliases and one-shot planned paths. |


## Sitemap generation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW33-042 | open | low | small | Contradictions, observability — sitemap limit errors can name the wrong threshold. | `sitemaps._document_parts`, `_encoded_entries` and `partition_sitemap` admit explicit byte and count limits but report 50 MiB or 50,000 URLs even when a smaller limit triggers rejection. Format the active limits and failing dimension consistently. Check envelope, entry, count and index errors without changing precedence. |
| REVIEW33-043 | open | low | small | Lifecycle — shard write failures can leave the source spool open. | `SitemapSlice.write` consumes `self.values()` directly. That generator suspends inside an open file while `out.write` can raise. Close the owned iterator explicitly on output failure. Verify closure before workspace cleanup and retain the integrity check on successful exhaustion. |
| REVIEW33-089 | open | low | small | Code duplication — sitemap fingerprints depend on two independent JSON-line encoders. | `pipeline._encode_json_line` and `sitemaps._prepared_entry` separately specify Unicode JSON, newline framing and UTF-8. Changing just one breaks fingerprint equality between streamed and direct values. Share a dependency-neutral encoder and check exact bytes and shard names for Unicode, modified dates and mixed inputs. |
| REVIEW33-090 | open | low | medium | Performance — shard URL construction repeats through planning, hashing and publication. | `pipeline._SitemapIndex.entry` slices the same stem, splits the same URL prefix and quotes each filename during index validation, task creation, `_source_hash` and `write_index`. Hoist invariant parts and compare retaining prepared entries against regeneration for large indexes. Preserve shard ordering, early index overflow checks and URL length diagnostics. |


## Configuration

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-075 | open | low | small | Observability — blank section filters silently request all sections. | `tests/test_cli.py:41–49` explicitly preserves `cli._parse_only_sections` mapping blank and comma-only input to `None`. Document this in help and `docs/building.md` and warn on explicit empty selections, which can permit pruning when other filters are absent. |
| REVIEW30-158 | open | low | small | Observability — CLI logging closes handlers installed by the embedding caller. | `cli.setup_logging` removes and closes every root handler before opening the new file. Define ownership for repeated in-process calls, stage new handlers before switching and test failure to open a log with an existing caller-owned handler. |
| REVIEW33-076 | open | low | small | Code duplication — CLI arguments pass through two parallel request objects. | `cli.main` builds a mutable `CliOptions` solely to map its fields again in `as_request`. Consolidate namespace normalization into one `BuildRequest` factory. Update direct construction sites, retaining comma handling, ordering and diagnostics, and coordinate blank-filter behavior with REVIEW30-075. |
| UNUSED-01 | wont_fix | low | — | Unused functions: Keep `deep_merge` as a shared configuration helper | Used by `config.load_or_create_config` and `config.normalize_configuration`, with direct unit tests; keep. |


## Taxonomy authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-081 | open | low | small | Correctness, contradictions — duplicate-pair order is ambiguous. | `taxonomy_reports.py:duplicate_candidates` promises ascending original-name order but emits (b,c) before (a,d) at threshold zero. Document second-name-major ordering or provide the stated order and test four unsorted inputs independently of the index. |
| REDOS-001 | wont_fix | medium | S | Optional taxonomy matcher can retry quadratically on separator-leading names. | Security/performance review; taxonomy_completeness.py:31-44: tag `-a` produces an unanchored separator run followed by `a`; searching whitespace ending in `!` retries the run from each position. Local missing_tags cases at 1k/2k/4k characters took about 5/21/79 ms; no default build caller, only the opt-in public helper. Owner instruction 2026-10-24: stop content-focused analysis and let these findings go; no post code was executed. Declined for this pass; reconsider only on explicit owner resumption. Any future fix requires permanent failing-before/passing-after scaling/semantic controls, including literal punctuation and valid phrase boundaries. Evidence/scope: reviews/regex/README.md. |


## Browser code highlighting

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-083 | open | low | small | Contracts, contradictions — packaged initialization types exclude a tested usage. | `theme_assets/contracts/code-blocks.d.ts` requires `Document` but `tests/tooling/code-block-page.js:252` uses an element host. Type the query-capable root consistently and compile a consumer with document and element roots. |
| REVIEW31-030 | open | low | small | Reliability — a reset timer lost during detachment can leave a stale copy label. | `prism-copy-to-clipboard.js:resetText` skips reset if the button is temporarily disconnected and never retries. Test success, detachment through the timeout and remount of the same identity. Restore the neutral state without touching a replacement controller. |
| REVIEW31-033 | open | low | small | Consistency — explicit and bare language hints use different case handling. | `code-blocks.js:language` lowercases the suffix of language-JS but looks up bare JS exactly, unlike bare js. Define case handling for both forms, including unknown labels and custom registered names, and cover the choice in the browser fixture. |
| REDOS-002 | wont_fix | medium | M | Optional synchronous Prism highlighting has content-sensitive quadratic paths. | Security/performance review; code-blocks.js:30 calls highlightElement without a worker or admission bound. Packaged markup tag, Bash function and batch set-variable patterns show roughly 4x cost per doubled input in completed 1k–8k local text-only cases; no snippet was executed. Owner instruction 2026-10-24 declines further post-content/highlighting analysis and hardening. Keep disposition unless owner explicitly resumes. Future work must retain normal highlighting/copy behavior and permanent malformed-input/valid-boundary regressions, with owned cancellation if isolation is selected. Limited evidence and intentionally stopped vendor review: reviews/regex/README.md. |


## Browser search

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-088 | open | low | small | Correctness — loading exceptions skip the failure callback. | `search-client.js:search` calls `renderer.loading()` outside the try that handles matching and rendering. Define a consistent callback failure channel and test a throwing loader indicator, reset and recovery. |
| REVIEW30-090 | open | low | small | Performance — matching is synchronous over the entire selected index. | `search-client.js:matching` invokes one caller callback before batched rendering begins. Measure query latency on large indexes and offer cancellable asynchronous matching if needed, retaining full-set ranking and latest-query publication. |


## Source editing

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-065 | open | low | small | API correctness — image candidate discovery admits options rejected by optimization. | `image_optimization.candidates(root, -1, {"png"})` returned a zero-byte PNG, while `optimize` rejects negative and non-integer thresholds. Share threshold validation at the public candidate boundary and retain zero and exact-size acceptance. |
| REVIEW33-010 | open | low | small | Code duplication — regular-file classification and error policy have two implementations. | `image_optimization._large_enough` and `output_metrics._regular_size` duplicate `stat`, missing-path handling and the `is_file()` fallback after other OS errors. Share a size-or-absent helper, keeping the image threshold at its caller. Check disappearing entries, zero bytes and permission errors across supported Python versions. |
| REVIEW33-066 | open | low | small | Code duplication — image capture and recheck maintain separate versions of the same stable read. | `image_optimization._capture_image` and `require_image` each bracket `fingerprint` with generation reads but differ in how initial disappearance is reported. Share the stable observation with optional expected generation and digest. Preserve the locked pre-replacement check and cover disappearance at each read. |


## Translation authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-078 | open | low | small | Correctness, contradictions — direct markup encoding exposes an opaque root. | `markup.encode_block(<pre>keep</pre>)` produced `keep` despite the default opaque policy. The document adapter avoids selecting such roots, while `docs/generator-composition.md` describes shared protection for direct `encode_block` use. Make direct root behavior explicit and test an opaque root and a normal block with an opaque child. |
| REVIEW31-079 | open | low | small | Correctness — the scalar translation path reserves strings that only look like placeholders. | `Translator._valid` compares `placeholder_signature(value)` to an empty list even when `keep_placeholders=False`. A returned plain-text instruction such as `Write <z1> literally` is rejected and retried, even though the scalar/XML setter would escape it. Restrict placeholder grammar to markup mode and cover literal marker-like prose in metadata. |
| REVIEW31-080 | open | low | small | Reliability — HTTP endpoint suffixes can be appended inside the query or fragment. | Capturing `HttpProvider("https://example.test/api?region=one", ...).post` produced request URL `https://example.test/api?region=one/v1/chat/completions`, leaving the actual request path at `/api`. Specify whether endpoint query parameters are supported and either assemble the path structurally or reject query/fragment delimiters before opening a response. Keep ordinary prefix and trailing-slash controls. |
| REVIEW33-103 | open | low | small | Code duplication — scalar translation repeats unit accounting and failure handling. | `translation_xml.translate_metadata`, `translate_attributes` and `translate_loose` each dispatch a scalar request, increment units, count failures and conditionally write. Share the request and accounting logic, leaving whitespace restoration, field placement and assignment with the respective callers. Check blank values, failed units and provenance across all three paths. |
| REVIEW30-165 | blocked | low | small | Performance, contradictions — translation job budgets copy the selected list twice. | `translation_jobs.file_budget` wraps `jobs[:limit]` in `list`. Use one bounded materialization for positive limits and preserve the tested unlimited zero and None cases. Document sequence requirements alongside `run_jobs`. Contradiction with REVIEW31-135: this row documents `run_jobs` as requiring a sequence, while REVIEW31-135 also permits snapshotting a one-shot iterable, which would make that documentation false. Blocked on an owner decision: require a sequence, or accept any iterable. Then align the `file_budget` and `run_jobs` contracts, documentation and tests. |
| REVIEW31-135 | blocked | low | small | API correctness, contradictions — a one-shot translation job source fails after preflight. | `translation_jobs.run_jobs` iterates the input for destinations, fingerprints and execution. An iterator containing one valid job raises a strict zip length error before the callback. Snapshot jobs once or enforce a sequence at entry. Cover distinct jobs and duplicate or changing targets alongside REVIEW30-165. Contradiction with REVIEW30-165: the snapshot option accepts one-shot iterables, while REVIEW30-165 documents a sequence requirement; only the enforcement option agrees with it. Blocked on the job-input decision recorded in REVIEW30-165. |


## Local preview

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-111 | open | low | small | Observability, contradictions — preview startup says only non-200s are logged. | `preview.py:Handler.log_message` suppresses every status starting with 2. Align the startup text with the 2xx rule and test representative success, redirect and failure codes. |


## Verification tooling

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-123 | open | low | small | Reliability — malformed coverage objects escape the gate's diagnostics. | `coverage_gate.check_file,check_function` call `.get` on unchecked report, files, record, counter and summary values. Validate object shapes before access and report the file and function for nulls, lists and scalars without interrupting unrelated checks. |
| REVIEW30-124 | open | low | small | Reliability — branch totals can disagree with native coverage counters. | `coverage_gate.check_summary_percentages` checks percentage arithmetic but never compares the branch arrays with summary totals. When branch data is supplied, check disjoint executed and missing arcs and matching totals. Preserve the separate executable-line threshold. |
| REVIEW30-125 | open | low | small | Reliability — inner complexity schema versions accept booleans and floats. | `complexity_gate.check_report` and `complexity_xslt.check_report` compare only by equality with 1. Apply the aggregate's integer type check at both levels and exercise true, 1.0, null and valid integers. |
| REVIEW30-134 | open | low | small | Observability, contradictions — class ranking says longest while sorting by aggregate weight. | `output_metrics.class_weight` ranks UTF-8 length times occurrences. `tests/test_output_metrics.py` preserves the misleading label. Name the metric explicitly and test a frequent short recipe outranking a rare long one. |
| REVIEW30-135 | open | low | small | Observability — output size labels use decimal units for binary divisors. | `output_metrics.megabytes,overall,one_page` divide by 1,048,576 and 1,024 but display MB and KB. Use MiB and KiB consistently and test exact unit boundaries. |
| REVIEW30-168 | open | low | small | Correctness, contradictions — invalid metric selectors can succeed on empty output. | `docs/generator-composition.md:619` says invalid XPath fails. `output_metrics.scan` accepted `[` when there was no parsed document. Compile selectors before enumeration with REVIEW30-132 and test absent, blank and populated trees with consistent diagnostics. |
| REVIEW30-169 | open | low | small | Reliability — non-element XPath results produce opaque serialization errors. | `output_metrics._region_bytes` raised TypeError for `count(//header)`, `//@class` and `//header/text()` in local probes. State and enforce the element-list contract for `scan` and `one_page` and identify the offending region and selector. |
| REVIEW30-170 | open | low | small | Observability — single-page region percentages mix two byte representations. | `output_metrics.one_page` divides UTF-8 reserialization by raw source bytes, so formatting repairs or legacy encodings can push an individual region above 100 percent. Explain the denominator in the report or compare like representations and test repaired and non-UTF-8 input. |
| REVIEW30-182 | open | low | small | Reliability — the complexity inventory admits directories with source-like names. | `complexity_gate.source_paths` and `complexity_xslt.source_paths` filter `tree_entries` by suffix alone. A package directory named `examples.py` is counted as a file and later read as bytes. Classify files explicitly, traverse children and test similarly named directories and unsupported entries. |
| REVIEW31-008 | open | low | small | Wiring gap — the TypeScript consumer check is manual. | `docs/generator-composition.md` gives a strict compile command for `tests/tooling/search-client-types.ts`. Neither the pytest suite nor the workflow invokes it and package.json locks only Acorn. Wire a versioned type check into verification and add the code-block consumer from REVIEW30-083. |
| REVIEW31-013 | open | low | small | Observability — HTTP cleanup failure hides the original native fence failure. | `tooling_assets/browser-session.mjs:stopBrowser` awaits HTTP close in `finally` and ignores errors passed to the close callback. In a local probe with rejected native control and a simulated server whose close callback never fires, the only error was `HTTP server close timed out`. Propagate callback errors, preserve the original fence failure together with later cleanup failures, and keep the profile when either settlement is uncertain. |
| REVIEW31-036 | open | low | small | Reliability — deleted source files go unnoticed in coverage reports. | `coverage_gate.check_report` walks only present files. A valid live record plus a stale gone.py inside the selection passed. Compare in-scope report keys with selected sources, preserving unselected directories and the explicit __main__.py omission. |
| REVIEW31-037 | open | low | small | Reliability — a coverage root mismatch obscures the diagnostic. | `coverage_gate.check_report` joins user-supplied directories with root, then calls relative_to in both the normal and error paths. Validate selected directory containment once, normalize equivalent relative paths and test an absolute path outside root and a missing selection. |
| REVIEW31-041 | open | low | small | Verification — measured numeric fields accept booleans. | `complexity_gate._check_python_calibration_rows` accepted true in both lists for the straight-line probe. `complexity_xslt.check_file` accepted true as a template score of 1 in the actual report. Require integral counts and source positions throughout both records, alongside the schema checks in REVIEW30-125. |
| REVIEW31-042 | open | low | small | Reliability — malformed complexity evidence often escapes as container errors. | `complexity_gate.check_report` indexes analyzers and files before validating their containers. `complexity_xslt.recorded_compiler` indexes missing expression keys directly. Return contextual evidence errors for omitted fields, null arrays and changed expression text, including component and file. |
| REVIEW31-043 | open | low | small | Data governance — evidence JSON admits repeated fields silently. | `complexity_gate.load_json` and `coverage_gate.main` use the default last-value-wins decoder despite source identity checks. Reuse the duplicate-key policy from json_objects for nested evidence records and test conflicting and identical duplicates separately from repeated inventory entries. |
| REVIEW31-054 | open | low | small | Observability — duplicate selector labels inflate region page counts. | `output_metrics.scan` increments per matching selector. A single page containing header and footer with both selectors labelled module reported two pages. Require distinct labels or count each label once per page and make one_page follow the same policy. |
| REVIEW31-057 | open | low | small | Observability — class weight compares decoded values with raw file bytes. | `output_metrics._class_metrics,class_weight` count UTF-8 bytes of decoded class values, excluding delimiters and entity spelling, then label the ratio class attributes. Describe the numerator accurately and test encoded entities and a non-UTF-8 file alongside REVIEW30-170. |
| REVIEW31-058 | open | low | small | Reproducibility — tied output rankings depend on directory traversal order. | `tree_entries` uses scandir order. `output_metrics.overall,repeated_markup,class_weight` use most_common or nlargest with no deterministic secondary key. Test trees created in opposite orders and stabilize ties, including the top-five cutoff. Contradictions — `tests/test_output_metrics.py::test_audit1121_07_top_recipes_keep_first_seen_ties` requires first-seen ties. A stable secondary key can replace reported entries at the cutoff. Decide which order is the reporting contract before changing that test and the ranking together. |
| REVIEW33-046 | open | low | medium | Performance — JavaScript measurement launches a separate parser and transfers a full AST per file. | `complexity_native.javascript_file` starts Node for every Acorn parse after batched ESLint runs. Evaluate sharing the compact batched traversal from `javascript_inventories` with the measurement path. Keep the analyzer’s pinned parser, source identity and syntax options, and compare every region, location and diagnostic against the current path. |
| REVIEW33-083 | open | low | small | Verification gap — committed browser evidence does not cover the current code modules. | The dated `reviews/browser/code-coverage.json` records hashes `dcaa746a` and `04effa04` for the adapter and clipboard plugin. Current sources start `20a4f1f2` and `9cc59ab2`. `tests/test_code_browser.py` also requires failed-mount, initialization and ownership cases absent from the archive. Keep historical attribution clear and capture a current source-bound report with the current scenario list on the next authorized Chromium run. |
| REVIEW28-68 | wont_fix | low | small | Verification: six site fixture XSLT stylesheets are outside the packaged-template complexity inventory. | Owner decision 2026-11-21: retain the packaged XSLT scope. The fixture article template measures 10 and its top-level declarations are outside the gate parser. Reconsider only if the owner reopens fixture measurement. |


## Packaged content stylesheet

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW33-099 | open | low | medium | Algorithm complexity — trimming leading code whitespace rebuilds text at every split. | `theme_assets/xsl/content.xsl` template `code-trim-parts` selects both halves and concatenates left-side string values at each level. A long whitespace prefix spanning many sibling elements can require O(n log n) node visits. Profile a wide all-whitespace prefix and evaluate a fast path that copies wholly skipped markup without its text. Preserve descendants, attributes, exact indentation and bounded recursion. |


## Documentation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
