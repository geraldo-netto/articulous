# TODO

For retained `wont_fix` decisions, `—` means no implementation effort was estimated.
Existing estimates describe the declined work.

## Build planning and rendering

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-028 | open | low | medium | Performance — prepared and incremental plans keep finished task inputs alive through later phases. | `pipeline.BuildPlan.render` closes projection handles but keeps queues, direct closures and RSS heaps in the plan retained by `_BuildState`. Release completed plan entries and projection payloads after workers settle, preserving retryable cleanup and article statistics. Measure retained memory during validation. |
| REVIEW35-029 | open | low | small | Performance — RSS selection materializes the same top articles repeatedly. | `pipeline._rss_sorted_from_heap` sorts into a separate list and projects it into another, then `models._feed_articles` slices the already bounded result. Transfer the ordered selection internally once while preserving the public model’s independent list and sequence tie order. |
| REVIEW35-030 | open | low | medium | Modularity — section rendering and build transaction orchestration share one large module. | `pipeline.py` owns section task construction, stream projections, incremental ownership and cache finalization. Extract the cohesive incremental state and finalization functions next to `incremental_outputs`, leaving dispatch and lock order explicit. Verify dry-run, partial and interrupted builds keep the same call order. |
| REVIEW35-108 | open | low | medium | Scalability — sitemap listings hold every language’s route records while waiting for replay. | `pipeline._prepare_shared_listings` retains all `_ListingRecords.records` lists before `_collect_per_lang_plan` registers them. Spool large deferred route sets or register them directly when catalog order is unobservable. Measure peak memory at one article per page and preserve collision checks and catalog order. |
| REVIEW35-109 | open | low | medium | Performance — language-scoped plans can duplicate article and listing storage. | `pipeline._listing_storage` disables shared batches for every `only_langs` filter. When there is no slug filter and no global sitemap listing requirement, article and listing inputs cover the same selected languages. Reuse sorted article batches and policy filtering there. Compare spool bytes and output order with unlisted articles and disabled languages. |
| PERF-01 | wont_fix | low | — | Performance: XSL hashed per-section, not per-item | Intentional amortisation; per-item hash would re-read XSL N times. |
| PERF-02 | wont_fix | low | — | Performance: In-memory XML model hashed directly, not via temp file | Intentional optimisation; documented at use site. |
| DUP-01 | wont_fix | low | — | Code duplication: Section builders share a planning structure | Model construction differs by section; task creation already uses common XSLT/native helpers. |
| UNUSED-02 | wont_fix | low | — | Unused functions: `build_articles_section` / `build_index_section` / `build_tags_section` (pipeline.py) are dispatched through `_add_per_lang_tasks` | Intentional test seams covered by `tests/test_pipeline.py`; keep. |
| DOC-03 | wont_fix | low | — | Documentation: private helpers `_passes_cli_filters` / `_add_per_lang_tasks` (pipeline.py) carry no docstrings | Per AGENTS.md "default to no comments"; helpers are short and self-named. Skip. |
| DUP-02 | wont_fix | low | — | Code duplication: `_collect_cross_lang_plan` body repeats `if want(...): plan[...] = build_X_section(...)` | Each branch's call signature differs (projection vs sitemap_urls vs search_items); table-driving would obscure not clarify. Same rationale as DUP-01. |


## Article discovery and models

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-110 | open | low | medium | Scalability — reciprocal translation markup is persisted once per member in two stores. | `pipeline._transform_options_fingerprint` appends the full alternate-link string for every grouped article and `translation_history` projects it into ownership again. For a group of N eligible languages this repeats O(N²) link text per store. Share group-level history or use a deterministic comparison digest. Verify retained-peer checks after cache loss, including ineligible members. |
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
| REVIEW35-117 | open | low | small | Performance — creating a build context probes for Saxon even when no transform requests it. | `pipeline._normalized_build_ctx` always calls `engines.configure_saxonc`, even for all-lxml and native plans. Resolve on first actual Saxon selection and cache the result within the build, covering extra pages selected later by composition. Check PATH probes and fallback warnings. |
| REVIEW33-018 | open | low | medium | Lifecycle — long-lived engines retain every stylesheet revision. | `engines.XsltEngine._snapshots` retains each prepared graph and `LxmlEngine._compiled_stylesheet` keeps every compiled revision per thread. Repeated edits with a reused engine accumulate old trees. Measure retained state across revisions, define a release boundary for outstanding tokens and bound compiled reuse without invalidating planned transforms. |


## Prepared builds and publication

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-001 | open | high | small | Correctness, contradictions — a whole-site preparation can turn into a filtered publication. | `builds.prepare_build` checks filters before consuming extensions, then `_prepare_locked` passes the original mutable options to `collect_tasks` after the composer runs. Freeze a validated request before the check and reuse it through planning. Mutate `only_langs` in a composer and verify all languages still publish. |
| REVIEW35-002 | open | medium | medium | Concurrency — validation can outlive the stage it is checking. | `builds._validate_stage` drops the lifecycle lock during callbacks. `_BuildState.close` excludes rendering and publishing but ignores `validating`. Guard reentrant close and coordinate context exit with in-flight validation, including a worker paused in a validator while the owner exits. |
| REVIEW35-118 | open | medium | small | Contradictions — closing route wrappers does not explicitly settle their underlying row iterators. | `composition.RouteCatalog.__iter__` uses a generator expression and `serialized_routes` uses a bare loop over `_rows`. The guide promises release at iterator exit. Mirror `article_keys` with explicit scoped ownership. Retain the inner generator independently and verify owner-thread close and decoding errors release its cursor immediately. Coordinate wrong-thread release with REVIEW35-005. |
| REVIEW35-003 | open | low | small | Lifecycle — reader settlement failure delays route cleanup. | `_BuildState.close` skips `close_routes()` when `settle_readers()` raises. Attempt both independent releases, retain failed obligations for retry and check explicit close with simultaneous reader and catalog failures before context exit. |
| REVIEW35-004 | open | low | medium | Concurrency — closing one staged reader stalls every other reader admission. | `_BuildState.release_reader` holds the build lock while waiting for `reader._lock` and doing file cleanup. Serialize on the reader first and keep registry transitions short. Verify unrelated opens progress during a slow read and publication still waits for settlement. |
| REVIEW35-005 | open | low | medium | Contradictions, lifecycle — a route iterator rejected on the wrong thread can strand a native cursor. | `builds._RouteView.__iter__` unwinds the iterator on a thread mismatch but `composition.RouteCatalog._rows` skips `_release` there. `docs/generator-composition.md` promises cursor release at iterator exit. Queue abandoned readers for owner-thread release and verify repeated wrong-thread resumes do not grow `_readers` until build close. |
| REVIEW35-006 | open | low | small | Lifecycle — extension iteration can survive failed template staging. | `builds._finish_composition` abandons the template iterator on duplicate input or write failure. Scope closable producer iterators to consumption and verify a retained generator runs its cleanup before the snapshot is reclaimed. |
| REVIEW35-007 | open | low | medium | Performance — composition copies the complete stylesheet directory before knowing which files will be used. | `builds._composition_context` calls `copytree` even for an artifact-only composer. Measure a small dependency graph beside large unrelated files and limit copying to required inputs where possible while preserving the capture instant, relative includes and overlay precedence. |
| REVIEW35-008 | open | low | small | Scalability — validator output is copied and rescanned before aggregation. | `builds._validator_diagnostics` creates a tuple, scans it and then `_check_staged_artifacts` extends a list. Validate and append in one pass, retain diagnostic order and confirm a malformed early item stops consumption of a long generator. |
| REVIEW35-120 | open | low | medium | Performance — staged rendering duplicates every expected output path for the fingerprint walk. | `builds._render_stage` creates `set(owner.manifest.values())` beside the live manifest and route catalog. Measure peak memory for large prepared builds and reuse a compact path inventory or sorted comparison. Preserve regular-file checks, extra mirrored assets and deterministic first-missing diagnostics. |
| REVIEW30-058 | blocked | low | small | Performance, contradictions — the catalog serializes duplicated fields and sorts paths on demand. | `composition.py:RouteCatalog.record` stores key and path in columns and again inside `asdict` JSON. `output_paths(inverse=True)` sorts an unindexed path. Profile a compact row schema and ordered path index against insertion cost and staged serialization. Contradiction with REVIEW30-154: this row removes `key` and `output_path` from the stored JSON because the columns already hold them, while REVIEW30-154 stores complete canonical serialized members, which contain both fields. Implementing one undoes the other's benefit. Blocked on an owner decision, informed by one benchmark of both layouts: compact rows assembled on read, or complete members emitted verbatim. The path index is independent of that choice. Then reconcile both rows and reopen the selected design. |
| REVIEW30-154 | blocked | low | small | Performance, contradictions — staged route serialization decodes each JSON record just to encode it again. | `composition.RouteCatalog.serialized_routes` is used by `publication_adapter._stage_publication`. Keep the catalog as cursor owner and benchmark storing and emitting canonical serialized members directly to `publication_json` after REVIEW30-058. Verify byte ordering, escaping and cleanup on partial iteration. Contradiction with REVIEW30-058: storing complete canonical members keeps the duplicated `key` and `output_path` that REVIEW30-058 removes, so this row cannot follow it as written. Blocked on the row-layout decision recorded in REVIEW30-058. |


## Generated-site validation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-033 | open | medium | small | Correctness — a site validation plan can read the wrong search index or sitemap. | `site_validation._output_pages` admits relative page names but `validate_search` and `validate_sitemap` join unchecked plan paths. An absolute path discards the staged root and can validate a previous output. Apply the same relative-path contract and physical containment to both artifact locations. Check nested paths and an out-of-tree alias. |
| REVIEW35-034 | open | medium | small | Contradictions — a redirect destination missing its leading slash can silently change origin or path. | `link_resolution.RedirectResolver._step` concatenates the deployment base and destination verbatim while `docs/generator-composition.md` specifies site-relative redirects. Validate source and destination shapes up front. Cover a missing slash under `/blog`, a missing slash in a source that would never match, and explicit empty fragments. |
| REVIEW35-122 | open | medium | small | Contradictions — redirect path matching collapses slash variants at the deployment root. | `docs/generator-composition.md` distinguishes `/from` and `/from/`. For a `/blog/` deployment, `link_resolution._local_target` adds the missing slash and `RedirectResolver._route` maps both `/blog` and `/blog/` to `/`. Specify whether the root is an exception and align validation. Check both spellings with and without a root redirect. |
| REVIEW35-035 | open | low | small | Correctness — HTML charset discovery treats the rest of the content-type field as the charset. | `html_documents._content_type_charset` captures everything after literal `charset=`. Parse a delimited parameter with optional quotes and whitespace so a supported legacy declaration followed by another parameter is detected. Compare UTF-8-valid bytes under those equivalent declarations. |
| REVIEW35-036 | open | low | medium | Code duplication — generated HTML has two independent reference extraction policies. | `site_validation._native_references` and `page_references` implement canonical, base, image, anchor and link rules separately. Share policy primitives where possible and compare identical pages with and without an empty template, including mixed-case rel tokens, multiple bases and head images. |
| REVIEW35-037 | open | low | medium | Scalability — sitemap validation builds two complete sets alongside the existing plan. | `site_validation.validate_sitemap` materializes canonical path and URL pairs plus all seen URLs. Reuse a path-to-canonical lookup with explicit alias support and track outstanding expected URLs to reduce duplicate storage. Verify duplicate, missing and unexpected diagnostics and measure large indexes. |
| REVIEW35-038 | open | low | medium | Performance — unique internal links repeatedly resolve the already stable output root. | `link_resolution._local_target` calls `output.resolve()` on every path-cache miss although `validate_site` resolves it before traversal. Store the resolved root for the validation pass and preserve independent `local_path` callers. Count resolution calls on many distinct links. |


## Sitemap generation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-031 | open | low | small | Code duplication — shard path and public URL assembly have two owners. | `pipeline._build_partitioned_sitemap` assembles filenames and URLs independently of `_SitemapIndex.url`, which generates the index entries. Derive both from one shard descriptor and verify escaped stems, truncation and the final link-to-file mapping. |
| REVIEW35-032 | open | low | medium | Scalability — planning a large sitemap constructs one nested callable per dirty shard. | `pipeline._build_partitioned_sitemap` keeps individual timed task closures plus a sequential wrapper and a second collection of slices. Store compact dirty shard descriptors and execute them through one writer loop. Preserve per-shard cache updates, index-last ordering and unchanged-shard skips. |


## Configuration

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-009 | open | medium | small | Contradictions, correctness — the programmatic build entry point bypasses filter type checks. | `pipeline.run_build` wraps filters in `tuple(value or ())` before `BuildRequest` can reject strings and false scalars. A slug becomes characters and an empty string enables unrestricted pruning. Pass raw selections through the same admission as `configuration_contracts._selection_names` and reject invalid values before filesystem changes. Share the request snapshot with REVIEW35-001 and REVIEW35-010. |
| REVIEW35-011 | open | medium | small | Contradictions, observability — the empty selection warning can go to the previous invocation’s log or disappear. | `cli.main` calls `_parse_only_sections` before `setup_logging`. A previous ERROR level suppresses the warning promised in `docs/building.md` about pruning. Carry the warning through configuration and emit it through the current invocation’s diagnostics before building. Check consecutive CLI calls with different log files. |
| REVIEW35-080 | open | medium | small | Contradictions — a configured base can generate destinations rejected by the packaged search validator. | `sections._validate_absolute_web_url` checks only a present host, port and URI spelling. A host containing an encoded space passes while `search_destination._search_domain` rejects it. Share host admission for common HTTP origins and check generated native search rows with strict validation and valid encoded path segments. |
| REVIEW35-081 | open | medium | small | Contradictions — CLI dependency checks can reject the same partial build the Python API accepts. | `cli.main` calls `engines.check_dependencies` for every configured stylesheet and the pages directory. `pipeline.run_build` prepares only selected sections. Align dependency resolution for `--only search` with a native search engine and a missing unrelated RSS stylesheet. Retain full-build missing-template diagnostics. |
| REVIEW35-010 | open | low | small | Correctness — selection validation reads caller-owned sequences twice. | `configuration_contracts._selection_names` scans the sequence and then builds `dict.fromkeys` from a second traversal. Capture once before checking and deduplicating. Verify a changing sequence cannot insert an unchecked item on the second pass. |
| REVIEW35-012 | open | low | small | Lifecycle, concurrency — CLI handler replacement can interleave and leak resources on failure. | `cli.setup_logging` opens a file before detaching and closing existing handlers one at a time. Serialize the swap and guarantee cleanup of uninstalled handlers on exceptions. Exercise overlapping setups and an old handler whose close fails while preserving host handlers. |
| REVIEW35-082 | open | low | small | Reliability — path configuration admits embedded NULs until native path operations. | `config._require_string`, `_validate_paths`, `_validate_build` and `_validate_logging` leave filesystem string validity to later resolution or open calls. Reject embedded NULs with field-specific configuration errors before logging and locking. Cover content, output, cache, Saxon home and log fields. |
| REVIEW35-083 | open | low | small | Performance — configured languages multiply validation of language-independent URL patterns. | `config._validate_language_routes` formats and validates the same global search, sitemap and shared RSS paths for every language after `_validate_urls`. Validate constant expansions once and retain per-language and bare-default checks for patterns with a language field. |
| REVIEW35-084 | open | low | medium | Performance — state layout checks repeatedly resolve already normalized paths. | `config.validate_state_paths`, `_paths_alias`, `_paths_nested` and `_validate_state_path` repeat `resolve` in pairwise loops. Capture lexical and physical forms once within admission, keep existing same-file checks and revalidate at mutation boundaries. Measure system calls with logging and partitioning enabled. |
| REVIEW35-085 | open | low | small | Correctness — applying overrides can leave a caller’s configuration half updated after rejection. | `config.apply_cli_overrides` changes force, verbosity and paths before all layout checks succeed. Compute candidate changes separately and install them only after validation. Verify a late log-path collision leaves the original configuration untouched and a retry uses the original relative paths. |
| UNUSED-01 | wont_fix | low | — | Unused functions: Keep `deep_merge` as a shared configuration helper | Used by `config.load_or_create_config` and `config.normalize_configuration`, with direct unit tests; keep. |


## Taxonomy authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REDOS-001 | wont_fix | medium | S | Optional taxonomy matcher can retry quadratically on separator-leading names. | Security/performance review; taxonomy_completeness.py:31-44: tag `-a` produces an unanchored separator run followed by `a`; searching whitespace ending in `!` retries the run from each position. Local missing_tags cases at 1k/2k/4k characters took about 5/21/79 ms; no default build caller, only the opt-in public helper. Owner instruction 2026-10-24: stop content-focused analysis and let these findings go; no post code was executed. Declined for this pass; reconsider only on explicit owner resumption. Any future fix requires permanent failing-before/passing-after scaling/semantic controls, including literal punctuation and valid phrase boundaries. Evidence/scope: reviews/regex/README.md. |


## Browser code highlighting

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-086 | open | medium | small | Lifecycle — disposing while the entire generated wrapper is detached leaves it around the code block. | `code-blocks.js:unwrap` removes the toolbar then returns when `wrapper.parentNode` is null. A later mount inside that wrapper sees Prism’s existing `code-toolbar` parent and creates no fresh controls. Retire the owned wrapper state even while detached. Check detach, dispose, reinsert and remount while preserving authored wrappers. Include the retry path in REVIEW35-088. |
| REVIEW35-087 | open | medium | small | Correctness — a connected code block directly under a shadow root can fail during toolbar creation. | `code-blocks.js:mount` admits any connected PRE, but the packaged Prism toolbar reads `pre.parentNode.classList.contains` and a ShadowRoot has no class list. Guard unsupported parents before DOM changes or adapt mounting. Verify clean admission or rejection and unchanged markup in a shadow tree. |
| REVIEW35-088 | open | low | small | Lifecycle — remount cannot recover an ownership record after a disposal action throws. | `code-blocks.js:own.dispose` deletes its WeakMap entry before clipboard teardown and unwrapping finish. Retain enough state to retry incomplete cleanup without touching a later owner. Exercise a one-time unwrap failure followed by disposal and a fresh mount. |
| REDOS-002 | wont_fix | medium | M | Optional synchronous Prism highlighting has content-sensitive quadratic paths. | Security/performance review; code-blocks.js:30 calls highlightElement without a worker or admission bound. Packaged markup tag, Bash function and batch set-variable patterns show roughly 4x cost per doubled input in completed 1k–8k local text-only cases; no snippet was executed. Owner instruction 2026-10-24 declines further post-content/highlighting analysis and hardening. Keep disposition unless owner explicitly resumes. Future work must retain normal highlighting/copy behavior and permanent malformed-input/valid-boundary regressions, with owned cancellation if isolation is selected. Limited evidence and intentionally stopped vendor review: reviews/regex/README.md. |


## Browser search

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-089 | open | medium | small | Lifecycle — superseded searches retain renderer containers until a shared scheduler resolves. | `search-client.js:renderMatches` awaits `schedule(lifetime.signal)` and revisions only prevent subsequent callbacks. Rapid queries on a slow scheduler can retain one partial container and match array per stale search. Cancel or detach stale render waits independently while keeping shared index preparation alive. Check reset and successive queries with a paused scheduler. |
| REVIEW35-039 | open | low | medium | Performance — initial search preparation still scans the complete input synchronously. | `search-client.js:prepareLoaded` calls `allocateIndex` and `snapshotEntries` before any scheduled batch. Measure initial latency separately from matching. Preserve the membership snapshot while reducing the dense-array copy cost and check sparse and accessor-backed inputs. |
| REVIEW35-040 | open | low | small | Algorithm complexity — sparse search arrays sort numeric keys a second time. | `search-client.js:sparseTail` collects and sorts indices after `Object.getOwnPropertyNames`. Use the ordered index keys directly for ordinary arrays with an ordered fallback for nonmonotone key sources. Verify sparse membership, getters and index order. |
| REVIEW35-090 | open | low | small | Contradictions — the static search metadata type can leave nested plain records mutable. | `theme_assets/contracts/search-client.d.ts:Snapshot` only recursively maps values assignable to `SearchMetadata` or arrays. A nested interface without a string index signature retains writable fields while `search-client.js:admitValue` freezes its plain runtime object. Align or explicitly constrain the declaration and document the limitation. Check nested interfaces and caller-owned class objects. |
| REVIEW30-090 | open | low | small | Performance — matching is synchronous over the entire selected index. | `search-client.js:matching` invokes one caller callback before batched rendering begins. Measure query latency on large indexes and offer cancellable asynchronous matching if needed, retaining full-set ranking and latest-query publication. |


## Source editing

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|


## Translation authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-058 | open | low | medium | Algorithm complexity — resolving many variants with shared provenance repeatedly follows the same chain. | `translation_jobs.select_original` calls `resolve` independently for every path and `resolve_original` retains only a per-call cycle set. Share terminal results within one stable discovery pass. Verify linear origin reads on a chain with shared tails, missing sources and cycles. |
| REVIEW31-080 | open | low | small | Reliability — HTTP endpoint suffixes can be appended inside the query or fragment. | Capturing `HttpProvider("https://example.test/api?region=one", ...).post` produced request URL `https://example.test/api?region=one/v1/chat/completions`, leaving the actual request path at `/api`. Specify whether endpoint query parameters are supported and either assemble the path structurally or reject query/fragment delimiters before opening a response. Keep ordinary prefix and trailing-slash controls. |
| REVIEW30-165 | blocked | low | small | Performance, contradictions — translation job budgets copy the selected list twice. | `translation_jobs.file_budget` wraps `jobs[:limit]` in `list`. Use one bounded materialization for positive limits and preserve the tested unlimited zero and None cases. Document sequence requirements alongside `run_jobs`. Contradiction with REVIEW31-135: this row documents `run_jobs` as requiring a sequence, while REVIEW31-135 also permits snapshotting a one-shot iterable, which would make that documentation false. Blocked on an owner decision: require a sequence, or accept any iterable. Then align the `file_budget` and `run_jobs` contracts, documentation and tests. |
| REVIEW31-135 | blocked | low | small | API correctness, contradictions — a one-shot translation job source fails after preflight. | `translation_jobs.run_jobs` iterates the input for destinations, fingerprints and execution. An iterator containing one valid job raises a strict zip length error before the callback. Snapshot jobs once or enforce a sequence at entry. Cover distinct jobs and duplicate or changing targets alongside REVIEW30-165. Contradiction with REVIEW30-165: the snapshot option accepts one-shot iterables, while REVIEW30-165 documents a sequence requirement; only the enforcement option agrees with it. Blocked on the job-input decision recorded in REVIEW30-165. |


## Local preview

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|


## Verification tooling

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-091 | open | medium | small | Verification, contradictions — Python branch records can agree with their own totals while disagreeing with the source or file. | `coverage_gate._check_branches` checks shape, disjointness and counts only. Compare executable branch arcs with the source reporter and reconcile function arcs with file arcs. Reject invented line numbers and swapped taken and missing branches while retaining legitimate negative exit markers. |
| REVIEW35-092 | open | medium | small | Verification — module and file line summaries can contradict their line counters. | `coverage_gate.check_file_lines` checks partitions but only `check_function` reconciles line totals and percentages. Share the numeric consistency checks with file and module records without adding a module threshold. Exercise stale totals and correct counters in the same report. Reuse report fixtures from REVIEW35-091. |
| REVIEW35-097 | open | medium | small | Lifecycle — native coverage collection can reacquire script sources after disposal. | `tooling_assets/native-coverage.mjs:collector` exposes only `sourceFor.dispose`. A pending `capture` can resume after `Profiler.takePreciseCoverage`, call `retain` again and publish counters. Add an explicit closed state and settle or discard in-flight work. Check disposal before both protocol responses and repeat disposal. |
| REVIEW35-098 | open | medium | small | Concurrency — browser shutdown drains HTTP connections before closing admission. | `tooling_assets/browser-session.mjs:stopBrowser` calls `closeAllConnections` before `server.close`, allowing a new connection in between. Initiate close first and then drain, still attempting both on failure. Verify a connection arriving during teardown cannot strand the server or profile. |
| REVIEW35-093 | open | low | small | Reliability — a coverage inventory mismatch can abort all remaining diagnostics. | `coverage_gate.check_file` builds regions independently of AST names, then `_check_functions` indexes `regions[name]` directly. Compare name sets and detect duplicate native regions before lookup. Report analyzer gaps with filename and function and continue checking other files. |
| REVIEW35-094 | open | low | small | Verification — the Python coverage API can return success for no source directories. | `coverage_gate.check_report` only checks directories yielded by `_selected_sources`. An empty iterable bypasses source and report validation and returns zero failures. Require at least one selected directory and preserve valid packages containing module code only. |
| REVIEW35-095 | open | low | medium | Scalability — JavaScript complexity checking holds every source inventory in memory. | `complexity_gate._check_files` materializes `dict(native.javascript_inventories(paths))` before verifying any entry. Consume each inventory or bounded batch as it arrives, retaining source digest checks and full inventory reconciliation. Compare peak memory on many large modules. |
| REVIEW35-096 | open | low | medium | Performance — Python complexity analysis is batched by argument bytes alone. | `complexity_native.python_measurements` calls `_batches(files)` without source sizes, unlike the JavaScript measurement path. Bound input volume per analyzer invocation using existing batch support. Verify calibration consistency and deterministic record order across batch boundaries. |
| REVIEW35-099 | open | low | small | Lifecycle — connecting to a closed CDP socket waits for an event that already happened. | `browser-session.mjs:connectCDP` waits for open on every state except OPEN. Reject CLOSING and CLOSED immediately and recheck readiness when installing the command handlers. Verify no timers or listeners remain after a close during connection. |
| REVIEW35-100 | open | low | small | Observability — profile identity inspection can fail after creation without reporting the retained path. | `browser-session.mjs:createProfile` awaits `lstat` after `mkdtemp` without wrapping failure. Include the allocated path and original cause when identity is unavailable, mirroring `source_files.allocate_workspace`. Verify failed inspection leaves an identifiable profile for manual cleanup. |
| REVIEW35-101 | open | low | small | Performance — repeated region selectors serialize the same HTML multiple times per page. | `output_metrics._compile_regions` shares compiled XPath objects but `_region_sizes` reevaluates and serializes each occurrence. Cache each selector’s byte count for one page and apply it to all labels, preserving intentional repeated-label totals. |
| REVIEW35-102 | open | low | medium | Performance — output measurement discards reusable HTML parser instances. | `output_metrics._html_document` calls `parse_html(raw)` without the parser pair used by `site_validation`. Reuse one `HTMLParsers` instance per synchronous scan. Benchmark mixed declared and undeclared encodings and verify failed pages do not contaminate later parses. |
| REVIEW35-124 | open | low | small | Verification — distribution checks seed runtime dependencies without checking both wheel declarations. | `tests/test_distributions.py:install_wheel` preloads idna and lxml for `--no-deps`, while the metadata assertion only checks the coverage extra. Verify both runtime requirements and version constraints in each wheel. Include a missing-declaration control so a locally available dependency cannot mask a packaging regression. |
| REVIEW35-125 | open | low | small | Performance — the complexity gate parses each JavaScript source a second time during the same measure command’s readback. | `complexity_gate.main` invokes `measured_all`, which calls `check_all`, then reloads the published report and repeats `check_all`. Reuse source-bound inventory evidence within that command when digests still match. Preserve independent check mode and reject changed source or serialized evidence. |
| REVIEW35-126 | open | low | small | Reliability — malformed numeric coverage evidence can abort reporting for all files. | `coverage_gate.check_percent` passes arbitrarily large integer percentages to `math.isclose`, which can raise `OverflowError` outside the gate’s per-file error handling. Check finite percentage bounds first and verify malformed values produce a localized failure while remaining files are checked. |
| REVIEW28-68 | wont_fix | low | small | Verification: six site fixture XSLT stylesheets are outside the packaged-template complexity inventory. | Owner decision 2026-11-21: retain the packaged XSLT scope. The fixture article template measures 10 and its top-level declarations are outside the gate parser. Reconsider only if the owner reopens fixture measurement. |


## Packaged content stylesheet

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW35-103 | open | low | small | Correctness — bare carriage returns in code are ignored by leading-line trimming. | `theme_assets/xsl/content.xsl:code-last-newline` searches only for LF. An XML character reference for CR survives source parsing and is treated as a line break in HTML. Handle CR and CRLF consistently with LF and preserve indentation following the final break, including across nested inline elements. |
| REVIEW35-104 | open | low | small | Performance — code trimming normalizes the entire rendered example to inspect its first character. | `content.xsl:code-leading-offset` builds `normalize-space($text)` even for a long block beginning with visible text. Fast-path an empty or non-whitespace first character before computing the leading offset. Compare large one-line examples and indented multiline markup. |


## Documentation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
