# TODO

For retained `wont_fix` decisions, `—` means no implementation effort was estimated.
Existing estimates describe the declined work.

## Build planning and rendering

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-096 | open | low | small | Compatibility — native-lxml HTML output rejects codec aliases libxml can serialize and Python can decode under another name. | With the installed lxml, native serialization produced HTML bytes for `CP-1252`, `UCS-2` and `ISO-10646-UCS-4`, but `backends/lxml_output._project_html` passes those unchanged to Python's codec registry and raises. Normalize proven native aliases with verified byte order and retain the existing failure for genuinely unavailable encodings. Cover both unchanged markup and a removed void end tag. |
| REVIEW31-142 | open | low | medium | Architecture — prepared builds and capture depend on private pieces of incremental orchestration. | `builds.py` imports the lock paths, cache lock, article stream factory and task collector from `pipeline.py`. `capture_adapter.py` also imports article access there. Extract shared build inputs and planning separately from incremental retention and mutation. Keep the existing single projection pass and test both entry points against the same ordered manifest. |
| REVIEW31-149 | open | low | small | Consistency — search model JSON text depends on whether the source was a spool. | `pipeline._search_doc` uses pretty JSON with ASCII escaping while `_write_search_json_xml` emits compact rows and literal Unicode. An XSLT copying the json node sees different text for the same items. Share the framing and escaping policy using the deployed streaming output as the reference. Cover empty and nested rows. |
| REVIEW31-160 | open | low | small | Observability — cleanup-only `ExitStack` scopes lose errors when several callbacks fail. | On Python 3.11 and 3.14, a cleanup scope opened while a build error was active dropped that error from the exception chain, and without one only the last-raised of several callback failures survived. `article_store.ArticleStore.close` and `pipeline._cleanup_stream_projection` use this form; other `ExitStack` users need checking. Reuse `filesystem.release_all`, preserve release order and the active error, and test one and several failures with and without a build error. |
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
| SCAL-01 | wont_fix | low | — | Scalability: Tag grouping retains per-language article references | One traversal groups tag memberships; the memory cost is scoped to one language's tag pages. |
| CC-01 | wont_fix | low | — | Code complexity: `_stream_projections` collects multiple projections in one pass | The shared scan is intentional; helpers separate projection logic without additional article-discovery passes. |
| REL-02 | wont_fix | low | — | Reliability/correctness: `_stream_projections` tally counts published pages matching CLI filters | Correct by design; "Discovered N" counts selected article pages while shared projections retain their complete inputs. |


## Cache persistence

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-108 | open | low | medium | Scalability — opt-in cache activation scans the entire project even when there are no journals. | `cache_store.py:_has_pending_journal` exhausts an `os.walk` before reading migration records. It visits generated output, content and unrelated directories for a journal namespace check, and enumeration failure in any of them delays activation. Measure large roots and narrow the search using an authoritative journal inventory or safe traversal bounds. Keep coverage for active and retired journals after interruption. |
| REL-01 | wont_fix | low | — | Reliability/correctness: `save_cache` swallows `TypeError` | Intentional: a broken cache write must never crash the build. |


## Asset mirroring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-152 | open | low | small | Performance — directory mtime churn invalidates an otherwise identical asset mirror. | `asset_mirror._asset_manifest` stores directory mtime, but `_asset_output_change` checks only directory existence and `_copy_asset_delta` never applies that time. A transient excluded lock can force full reconciliation. Define whether directory times matter and align comparison, copying and cache tests. |


## Native execution

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-048 | open | low | small | Observability — non-browser paths report browser errors. | `process_contracts.py:deadline_seconds` and `backends/processes.py:await_group_exit,open_session` call shared Saxon/image sessions browser sessions. Use neutral operation names or pass a command label through to diagnostics. |
| REVIEW31-161 | open | low | small | Contradictions, API correctness — the engines treat an explicit base URI for file sources differently. | `engines._lxml_input` always uses the source path as document base, while `_saxon_input_bytes` honours `xml_base_uri` for paths. A probe supplying `http://base/` got the path from lxml. Relative `document()` and `xml:base` results can therefore depend on the engine. Honour the argument in both engines and test path and byte inputs. |
| REVIEW31-162 | open | low | small | Contradictions, compatibility — SaxonC rejects symlinked XML sources that lxml accepts. | `engines._saxon_input_bytes` opens the unresolved path with `open_regular_file`, whose no-follow open raised `ELOOP` for a symlink to a regular file. `_lxml_input` resolves it first, as `docs/engines.md` states for lxml. Choose the lxml policy for both adapters, retain special-file rejection and the logical base URI, and test both. |


## Prepared builds and publication

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-177 | open | low | small | Code duplication — artifact readers repeat part of relative-path admission. | `builds._StagedBuild.open_artifact` maintains path rules separately from `composition_contracts.validate_relative_output` and omits the control-character check. Share a validator with explicit asset access and preserve BuildError diagnostics and reader-lifetime tests. |
| REVIEW31-123 | open | low | small | Performance — recovering unchanged live cache bytes rewrites the file. | In a disposable probe, calling `backends/publication_snapshots.restore_cache` with a current digest equal to the saved claim replaced the unchanged cache inode. Skip installation once live identity and existing bytes already establish the previous state, while retaining backup validation and active-root merge behavior. Measure large early rollback and untouched ownership state as separate controls. |
| REVIEW31-124 | open | low | small | Performance — explicit backend publication performs an additional complete staged fingerprint. | `publication.publish_validated` invokes `publication_adapter.publish_generation` only when a backend argument is supplied. This scans the full stage before the regular backend handoff callback verifies it again. Centralize the immediate handoff check while preserving rejection of changed artifacts for both implicit and explicit backend calls, and count scans in each path. |
| REVIEW30-058 | blocked | low | small | Performance, contradictions — the catalog serializes duplicated fields and sorts paths on demand. | `composition.py:RouteCatalog.record` stores key and path in columns and again inside `asdict` JSON. `output_paths(inverse=True)` sorts an unindexed path. Profile a compact row schema and ordered path index against insertion cost and staged serialization. Contradiction with REVIEW30-154: this row removes `key` and `output_path` from the stored JSON because the columns already hold them, while REVIEW30-154 stores complete canonical serialized members, which contain both fields. Implementing one undoes the other's benefit. Blocked on an owner decision, informed by one benchmark of both layouts: compact rows assembled on read, or complete members emitted verbatim. The path index is independent of that choice. Then reconcile both rows and reopen the selected design. |
| REVIEW30-154 | blocked | low | small | Performance, contradictions — staged route serialization decodes each JSON record just to encode it again. | `composition.RouteCatalog.serialized_routes` is used by `publication_adapter._stage_publication`. Keep the catalog as cursor owner and benchmark storing and emitting canonical serialized members directly to `publication_json` after REVIEW30-058. Verify byte ordering, escaping and cleanup on partial iteration. Contradiction with REVIEW30-058: storing complete canonical members keeps the duplicated `key` and `output_path` that REVIEW30-058 removes, so this row cannot follow it as written. Blocked on the row-layout decision recorded in REVIEW30-058. |


## Generated-site validation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW31-085 | open | low | small | Observability — malformed search JSON reports the wrong line after streaming compaction. | A malformed object on line 1002 of a generated lookup file produced `line 81 column 2` from `validate_search`. `json_array._ArrayReader._refill` drops consumed characters without tracking the absolute position. Preserve source offsets across chunks and test a multiline error beyond one 64 KiB buffer. |
| REVIEW31-089 | open | low | small | Correctness — comment-split sitemap locations are rejected even with unambiguous scalar text. | `sitemap_document` rejected a location with a harmless inline XML comment joining two URL fragments, since `_sitemap_location` rejects all child nodes. Use consistent scalar XML semantics for comments and continue rejecting nested markup, multiple locations and empty values. |
| REVIEW31-157 | open | low | medium | Correctness, contradictions — strict search authority checks do not cover browser IDNA admission. | `search_destination.check_search_destination("https://foo\u200d.test", "https")` accepts a host with an invalid joiner context. The packaged `SearchClient.prepareIndex` rejects that row through the browser URL parser. Select a maintained UTS-46 implementation or prove equivalent host admission, with passing internationalized-host and failing contextual/bidi controls. |


## Sitemap generation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|


## Configuration

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-075 | open | low | small | Observability — blank section filters silently request all sections. | `tests/test_cli.py:41–49` explicitly preserves `cli._parse_only_sections` mapping blank and comma-only input to `None`. Document this in help and `docs/building.md` and warn on explicit empty selections, which can permit pruning when other filters are absent. |
| REVIEW30-158 | open | low | small | Observability — CLI logging closes handlers installed by the embedding caller. | `cli.setup_logging` removes and closes every root handler before opening the new file. Define ownership for repeated in-process calls, stage new handlers before switching and test failure to open a log with an existing caller-owned handler. |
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
| REVIEW31-026 | open | low | medium | Performance — the prepared index is copied even for identity selection. | `prepareLoaded` freezes its array and `selectedIndex` immediately copies that array when select returns its input. Reuse prepared by identity, retain a snapshot for independently mutable selections and measure allocations for large indexes. |
| REVIEW31-027 | open | low | medium | Scalability — shared metadata graphs are duplicated per search row. | `freezeEntry` creates a new WeakMap per record even for empty metadata. A shared lookup array returned for N rows is copied N times. Measure peak retained bytes, add a fast path for scalar metadata and only share snapshots whose identity and immutability permit reuse. |


## Source editing

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-161 | open | low | small | Scalability — optimizing one image first retains the entire candidate path list. | `image_optimization.candidates` sorts all eligible paths before the generator yields. Benchmark ordered per-directory traversal or a bounded external sort. Preserve deterministic ordering, stage exclusion and handling of concurrent source changes. |
| REVIEW31-065 | open | low | small | API correctness — image candidate discovery admits options rejected by optimization. | `image_optimization.candidates(root, -1, {"png"})` returned a zero-byte PNG, while `optimize` rejects negative and non-integer thresholds. Share threshold validation at the public candidate boundary and retain zero and exact-size acceptance. |
| REVIEW31-066 | open | low | small | Performance — an empty kind selection still scans the complete image tree. | `image_optimization._candidates` iterates the tree even when there can be no matches. An empty selection against a nonexistent directory raised `FileNotFoundError`, and `optimize` also acquires a backend workspace before scanning. Define the empty selection as a no-op after validating options and verify there is no walk or workspace acquisition. |


## Translation authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-107 | open | low | small | Performance — translation cache commits every unit separately. | `translation_cache.py:put,delete` call `commit` on each operation. Benchmark explicit per-document transactions or bounded batches, defining failure and cancellation behavior and retaining invalid-value eviction. |
| REVIEW31-078 | open | low | small | Correctness, contradictions — direct markup encoding exposes an opaque root. | `markup.encode_block(<pre>keep</pre>)` produced `keep` despite the default opaque policy. The document adapter avoids selecting such roots, while `docs/generator-composition.md` describes shared protection for direct `encode_block` use. Make direct root behavior explicit and test an opaque root and a normal block with an opaque child. |
| REVIEW31-079 | open | low | small | Correctness — the scalar translation path reserves strings that only look like placeholders. | `Translator._valid` compares `placeholder_signature(value)` to an empty list even when `keep_placeholders=False`. A returned plain-text instruction such as `Write <z1> literally` is rejected and retried, even though the scalar/XML setter would escape it. Restrict placeholder grammar to markup mode and cover literal marker-like prose in metadata. |
| REVIEW31-080 | open | low | small | Reliability — HTTP endpoint suffixes can be appended inside the query or fragment. | Capturing `HttpProvider("https://example.test/api?region=one", ...).post` produced request URL `https://example.test/api?region=one/v1/chat/completions`, leaving the actual request path at `/api`. Specify whether endpoint query parameters are supported and either assemble the path structurally or reject query/fragment delimiters before opening a response. Keep ordinary prefix and trailing-slash controls. |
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
| REVIEW30-130 | open | low | small | Resource lifetime — the native coverage collector keeps a socket listener after reporting. | `native-coverage.mjs:scriptSources` attaches an anonymous listener capturing per-script promises. `collector` exposes no teardown and `connectCDP.dispose` removes only its own listeners. Add idempotent disposal in the browser runner's cleanup and check listener counts across repeated collectors. |
| REVIEW30-134 | open | low | small | Observability, contradictions — class ranking says longest while sorting by aggregate weight. | `output_metrics.class_weight` ranks UTF-8 length times occurrences. `tests/test_output_metrics.py` preserves the misleading label. Name the metric explicitly and test a frequent short recipe outranking a rare long one. |
| REVIEW30-135 | open | low | small | Observability — output size labels use decimal units for binary divisors. | `output_metrics.megabytes,overall,one_page` divide by 1,048,576 and 1,024 but display MB and KB. Use MiB and KiB consistently and test exact unit boundaries. |
| REVIEW30-168 | open | low | small | Correctness, contradictions — invalid metric selectors can succeed on empty output. | `docs/generator-composition.md:619` says invalid XPath fails. `output_metrics.scan` accepted `[` when there was no parsed document. Compile selectors before enumeration with REVIEW30-132 and test absent, blank and populated trees with consistent diagnostics. |
| REVIEW30-169 | open | low | small | Reliability — non-element XPath results produce opaque serialization errors. | `output_metrics._region_bytes` raised TypeError for `count(//header)`, `//@class` and `//header/text()` in local probes. State and enforce the element-list contract for `scan` and `one_page` and identify the offending region and selector. |
| REVIEW30-170 | open | low | small | Observability — single-page region percentages mix two byte representations. | `output_metrics.one_page` divides UTF-8 reserialization by raw source bytes, so formatting repairs or legacy encodings can push an individual region above 100 percent. Explain the denominator in the report or compare like representations and test repaired and non-UTF-8 input. |
| REVIEW30-182 | open | low | small | Reliability — the complexity inventory admits directories with source-like names. | `complexity_gate.source_paths` and `complexity_xslt.source_paths` filter `tree_entries` by suffix alone. A package directory named `examples.py` is counted as a file and later read as bytes. Classify files explicitly, traverse children and test similarly named directories and unsupported entries. |
| REVIEW31-008 | open | low | small | Wiring gap — the TypeScript consumer check is manual. | `docs/generator-composition.md` gives a strict compile command for `tests/tooling/search-client-types.ts`. Neither the pytest suite nor the workflow invokes it and package.json locks only Acorn. Wire a versioned type check into verification and add the code-block consumer from REVIEW30-083. |
| REVIEW31-010 | open | low | small | Observability — the browser suite can log page exceptions and still succeed. | `tests/tooling/code-browser.mjs:pageEvents` only prints Runtime.exceptionThrown. Record unexpected exceptions for the active mode and fail before accepting that mode, with a delayed callback fault distinct from intentionally rejected clipboard operations. |
| REVIEW31-011 | open | low | small | Reliability — the Chromium port file can be observed before its first line is complete. | `tests/tooling/code-browser.mjs:debuggingPort` returns Number of the first read, including zero for an empty file. Retry incomplete values until the same deadline, validate the port range and stop on signal or spawn failure. Test partial writes and immediate failure. |
| REVIEW31-012 | open | low | small | Resource lifetime — browser setup failures fall outside teardown. | `tests/tooling/code-browser.mjs` starts the server, creates a profile and spawns Chrome before the outer try. A synchronous startup error misses cleanup. Register each owner at acquisition and inject failures before launch and before CDP connection, retaining profiles when fencing is uncertain. |
| REVIEW31-013 | open | low | small | Observability — HTTP cleanup failure hides the original native fence failure. | `tooling_assets/browser-session.mjs:stopBrowser` awaits HTTP close in `finally` and ignores errors passed to the close callback. In a local probe with rejected native control and a simulated server whose close callback never fires, the only error was `HTTP server close timed out`. Propagate callback errors, preserve the original fence failure together with later cleanup failures, and keep the profile when either settlement is uncertain. |
| REVIEW31-014 | open | low | small | Scalability — native fence diagnostics grow until settlement. | `browser-session.mjs:awaitNativePhase` concatenates all stderr chunks, unlike the bounded Chromium trace in code-browser.mjs. Retain a bounded tail with a truncation indicator and decode split UTF-8 once. Verify a noisy helper followed by a late error. |
| REVIEW31-015 | open | low | small | Maintainability — a CDP message is decoded by multiple listeners. | `connectCDP.message`, `scriptSources` and `pageEvents` each parse the same event, including large source responses. Dispatch decoded replies and events once, cover malformed frames across all subscribers and pair listener cleanup with REVIEW30-130. |
| REVIEW31-016 | open | low | medium | Performance — captured coverage retains all runs before building a second counter list. | `native-coverage.mjs:collector,completeCounters` hold raw runs then flatten them to identity wrappers. Measure incremental per-source merging after run validation. Preserve union of exercised lines, duplicate detection within a run and missing-scope rejection across runs. |
| REVIEW31-035 | open | low | small | Correctness — overlapping coverage directories inflate the verified function total. | `coverage_gate.check_report` reported two functions for one file when passed the same directory twice. Deduplicate selected paths before checking, preserving errors for empty or missing individual selections. Test a parent and its subdirectory too. |
| REVIEW31-036 | open | low | small | Reliability — deleted source files go unnoticed in coverage reports. | `coverage_gate.check_report` walks only present files. A valid live record plus a stale gone.py inside the selection passed. Compare in-scope report keys with selected sources, preserving unselected directories and the explicit __main__.py omission. |
| REVIEW31-037 | open | low | small | Reliability — a coverage root mismatch obscures the diagnostic. | `coverage_gate.check_report` joins user-supplied directories with root, then calls relative_to in both the normal and error paths. Validate selected directory containment once, normalize equivalent relative paths and test an absolute path outside root and a missing selection. |
| REVIEW31-040 | open | low | small | Reliability — the pytest source digest hook accepts directory names as Python files. | `tests/conftest.py:pytest_sessionstart` reads every path with suffix .py from tree_entries, including directories. Share regular-file classification with REVIEW30-182 and verify collection with a nested examples.py directory. |
| REVIEW31-041 | open | low | small | Verification — measured numeric fields accept booleans. | `complexity_gate._check_python_calibration_rows` accepted true in both lists for the straight-line probe. `complexity_xslt.check_file` accepted true as a template score of 1 in the actual report. Require integral counts and source positions throughout both records, alongside the schema checks in REVIEW30-125. |
| REVIEW31-042 | open | low | small | Reliability — malformed complexity evidence often escapes as container errors. | `complexity_gate.check_report` indexes analyzers and files before validating their containers. `complexity_xslt.recorded_compiler` indexes missing expression keys directly. Return contextual evidence errors for omitted fields, null arrays and changed expression text, including component and file. |
| REVIEW31-043 | open | low | small | Data governance — evidence JSON admits repeated fields silently. | `complexity_gate.load_json` and `coverage_gate.main` use the default last-value-wins decoder despite source identity checks. Reuse the duplicate-key policy from json_objects for nested evidence records and test conflicting and identical duplicates separately from repeated inventory entries. |
| REVIEW31-050 | open | low | small | Reliability — aggregate and standalone XSLT snapshots can drift independently. | `complexity_gate.measured_all` regenerates only the aggregate. CI checks the aggregate while `reviews/complexity/xslt.md` also directs contributors to xslt.json. Verify both inventories against maintained templates after stylesheet changes and document how to refresh them without requiring identical local compiler versions. |
| REVIEW31-053 | open | low | small | Verification — distribution tests build from a curated copy rather than all release inputs. | `tests/test_distributions.py:distributions` copies articulous and three root files, bypassing future manifest files and extra top-level packages. Compare a clean tracked-tree build against the intended wheel inventory and exercise an unexpected tracked file. |
| REVIEW31-054 | open | low | small | Observability — duplicate selector labels inflate region page counts. | `output_metrics.scan` increments per matching selector. A single page containing header and footer with both selectors labelled module reported two pages. Require distinct labels or count each label once per page and make one_page follow the same policy. |
| REVIEW31-056 | open | low | small | Scalability — computing the median temporarily duplicates the collection of page sizes. | `output_metrics.overall` passes the retained list to statistics.median, which sorts a copy, then scans again for max. Benchmark exact frequency-based quantiles or bounded selection when page counts are large. Preserve the public sizes list and avoid reordering caller data. |
| REVIEW31-057 | open | low | small | Observability — class weight compares decoded values with raw file bytes. | `output_metrics._class_metrics,class_weight` count UTF-8 bytes of decoded class values, excluding delimiters and entity spelling, then label the ratio class attributes. Describe the numerator accurately and test encoded entities and a non-UTF-8 file alongside REVIEW30-170. |
| REVIEW31-058 | open | low | small | Reproducibility — tied output rankings depend on directory traversal order. | `tree_entries` uses scandir order. `output_metrics.overall,repeated_markup,class_weight` use most_common or nlargest with no deterministic secondary key. Test trees created in opposite orders and stabilize ties, including the top-five cutoff. Contradictions — `tests/test_output_metrics.py::test_audit1121_07_top_recipes_keep_first_seen_ties` requires first-seen ties. A stable secondary key can replace reported entries at the cutoff. Decide which order is the reporting contract before changing that test and the ranking together. |
| REVIEW28-68 | wont_fix | low | small | Verification: six site fixture XSLT stylesheets are outside the packaged-template complexity inventory. | Owner decision 2026-11-21: retain the packaged XSLT scope. The fixture article template measures 10 and its top-level declarations are outside the gate parser. Reconsider only if the owner reopens fixture measurement. |


## Packaged content stylesheet

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-137 | open | low | small | Output size — block paragraph wrappers emit empty class tokens. | `render-paragraph` always joins two values with a space, producing `class=" "` or `class=" red"` in local transforms. Following the class merge in REVIEW30-136, omit absent values and separate nonempty tokens once. Cover empty, authored-only and theme-only classes. |
| REVIEW30-139 | open | low | medium | Performance, zero-copy — trimming code builds temporary copies of left subtrees. | `content.xsl:code-trim-parts` uses `xsl:copy-of` then converts the fragment back to a node set at every split. Benchmark passing the selected nodes directly and computing the full left text length separately. Preserve all sibling text, inline markup and whitespace across both halves. |
| REVIEW31-141 | open | low | small | Performance — the leading-code calculation repeatedly normalizes the entire code string. | `content.xsl:code-leading-offset` calls `normalize-space($text)` in both the blank test and the nonblank branch. Bind the first normalized character once and reuse it. Compare large nonblank blocks across processors and verify indentation, leading blank lines and whitespace-only input. |


## Documentation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-141 | open | low | small | Documentation, contradictions — the verification guides give C901 different status. | `docs/generator-composition.md:673` calls it required, `docs/development.md:125` calls it supplementary and `.github/workflows/main.yml` runs default Ruff and the aggregate gate. State the authoritative local and CI checks together and align commands without weakening the per-function limit. |
| REVIEW30-142 | open | low | small | Documentation — the composer overview lists only two of four extension points. | `docs/generator-composition.md:232` introduces pages and templates. `extensions.BuildComposition` also accepts `artifacts` and `project_model`. Link their contracts here and show callback order, available catalog contents and projection timing. |
| REVIEW31-059 | open | low | small | Documentation, contradictions — the architecture map still assigns extracted owners to pipeline.py. | `docs/architecture.md:16,75–90` describes article stores and rendering tasks there. REVIEW30-005 moved storage, asset reconciliation, output admission and task queues to article_store.py, asset_mirror.py, output_admission.py and xslt_tasks.py. Link each owner and show which lifecycle operations remain in the planner. |
| REVIEW31-060 | open | low | small | Documentation — local Acorn discovery differs between the checkout and copied tooling. | `docs/development.md` gives a Python-only installation before pytest and describes the parser setting later. `backends/processes.session_environment` copies tooling to scratch where javascript-syntax.mjs resolves dependencies relative to that copy. Show the locked npm setup and absolute ARTICULOUS_ACORN export in the local quick start and test from a clean checkout. |
| REVIEW31-061 | open | low | small | Documentation — analyzer examples depend on one maintainer’s cache layout. | `reviews/complexity/README.md` and `docs/development.md` hard-code /home/netto and a cache identifier. Give portable environment-based examples and a version check for the installed tools. Keep recorded historical execution paths in evidence records. |
