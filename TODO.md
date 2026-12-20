# TODO

For retained `wont_fix` decisions, `—` means no implementation effort was estimated.
Existing estimates describe the declined work.

## Build planning and rendering

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-001 | open | medium | medium | Correctness, contradictions — partial sitemaps can publish duplicate page URLs. | `projection_routes.py:14–24` checks built-ins, but `pipeline.py:1654–57` appends extras separately. A fixture sitemap-only build with a static extra at `en/articles/first-post/index.html` emitted the article URL twice despite the collision rule in `docs/generator-composition.md`. Check declared and retained pages against projected routes, for both writers. |
| REVIEW30-002 | open | medium | medium | Correctness — adding an empty composer changes publication order. | `builds.py:_prepare_locked` switches from discovery order to `Snapshot.original_articles` sorted by date. On the fixture the first search result changes from First Post to Premier article. Sitemap order and shard boundaries also change. Give planning a discovery-order snapshot reader and compare bytes with a no-op composer while keeping the public reader newest-first. |
| REVIEW30-003 | open | medium | small | Correctness — projected RSS candidates can fail a build after falling outside the feed limit. | `pipeline.py:1767–85` claims every eligible URL before heap selection. With RSS alone and limit one, duplicate older records that never appear can abort the build. Check the final selection against other projected routes and test ties and per-language limits. |
| REVIEW30-004 | open | medium | medium | Reliability — an exception closing one resource prevents later cleanup. | `pipeline.py:2001–04,2036–39,2298–2308,2420–22` closes queues, sinks, stores and translation DB sequentially. Register independent cleanups with an exit stack and inject a first-close failure to verify all remaining closes run. |
| REVIEW30-006 | open | medium | medium | Performance, zero-copy — task dispatch retains both the serialized frame and the decoded XML during rendering. | `pipeline.py:_TaskQueue._run_at` keeps `payload` live across the call. Release it after decoding, then benchmark out-of-band large byte buffers or file slices with worker admission, short-read recovery and source lifetime checks intact. |
| REVIEW30-007 | open | medium | small | Performance — the queue backpatches every header with two seeks. | `pipeline.py:972–83` interleaves buffered pickle writes and header rewrites, forcing flushes. Measure a separate sequential offset/weight stream or positioned header writes on many small tasks without materializing the queue. |
| REVIEW30-008 | open | medium | small | Performance — native search decodes and encodes each row again. | `pipeline.py:569–78,847–54,875–82` writes JSONL, rereads it for hashing, then parses and dumps it with the same options. Compute the digest while appending and stream the prepared row bytes with JSON array delimiters. Compare empty, Unicode and multiline results byte for byte. |
| REVIEW30-009 | open | medium | small | Performance — queued dry runs still read article snapshots and decode full models. | `pipeline.py:_XsltTask._run` calls `_model` before `engines.py:_run_transform` exits for dry run. Provide lightweight plan reporting once required preflight checks pass and verify dry/live path diagnostics agree. |
| REVIEW30-005 | open | medium | large | Architecture — separate the independent lifecycles in `pipeline.py`. | The 2,424-line planner owns asset reconciliation, article storage, task framing, serialization and incremental commit. `builds.py` and `capture_adapter.py` reach into private helpers. Extract the spool and asset owners first, keep the section dispatch decisions in DUP-01 and DUP-02, then narrow the prepared-build interface. |
| REVIEW30-012 | open | low | small | Observability — language-specific RSS routes omit their language. | Fixture `/{lang}/rss.xml` generates `rss:en` and `rss:fr` with `language=None` because `composition.py:route_from_output` only extracts directory languages. Populate the language for those feed keys and leave a global feed unset. |
| REVIEW30-013 | open | low | small | Observability — the discovery summary depends on section choice. | `pipeline.py:1873,1994` logs the filtered count only inside cross-language planning. Move it after projection so article-only and listing-only plans report the same measure. Keep REL-02 semantics. |
| REVIEW30-010 | open | low | small | Performance — RSS mode is parsed for every eligible record. | `pipeline.py:_add_rss_article` calls `rss_is_per_lang` through `Formatter.parse` in the scan. Resolve it once per projection and reuse it for selection and dispatch. |
| REVIEW30-011 | open | low | small | Performance — repeated per-language stylesheet capture. | `pipeline.py:_section_runtime` runs per language/feed and `engines.py:prepare_stylesheet` always rereads and parses dependencies. Memoize one revision per logical path and engine for this plan as `_collect_extra_plan` does. Test capture counts and edits between builds. |
| REVIEW30-016 | open | low | small | Performance — HTML omission copies nearly all surviving bytes twice. | `html_serialization.py:omit_spans` slices bytes into a list then joins them. Benchmark memoryview slices for bytes and retain the string path and no-omission identity fast path. |
| REVIEW30-014 | open | low | small | Code duplication — `models.build_output_path_from_pattern` only forwards to `sections.output_path_from_pattern`. | Consolidate the identical API at its policy owner and update model, pipeline and test imports together. Preserve each section’s directory/file behavior. |
| REVIEW30-015 | open | low | small | Code duplication — sorted batch and sink equality are special cases for tests. | `pipeline.py:590–91,615–16` compare only to an empty list. A nonempty batch even compares unequal to itself. Use length checks in tests and drop the list emulation. |
| REVIEW30-171 | open | low | small | Performance — the structured-data escape table is rebuilt per article. | `structured_data.article_jsonld` constructs the same five code-point replacements on every enabled call. Reuse an immutable module-level translation table and compare emitted JSON-LD bytes for Unicode separators and HTML delimiters. |
| REVIEW30-144 | open | low | small | Unused functions — the obstruction checker tested directly differs from the production entry point. | `OutputMigrations.requires_rebuild` wraps validation and `admitted_requires_rebuild` only for tests. Delete the wrapper, route `tests/test_output_migrations.py` through the same admission and obstruction sequence as `pipeline.py` and cover direct-target symlinks. |
| PERF-01 | wont_fix | low | — | Performance: XSL hashed per-section, not per-item | Intentional amortisation; per-item hash would re-read XSL N times. |
| PERF-02 | wont_fix | low | — | Performance: In-memory XML model hashed directly, not via temp file | Intentional optimisation; documented at use site. |
| DUP-01 | wont_fix | low | — | Code duplication: Section builders share a planning structure | Model construction differs by section; task creation already uses common XSLT/native helpers. |
| UNUSED-02 | wont_fix | low | — | Unused functions: `build_articles_section` / `build_index_section` / `build_tags_section` (pipeline.py) are dispatched through `_add_per_lang_tasks` | Intentional test seams covered by `tests/test_pipeline.py`; keep. |
| DOC-03 | wont_fix | low | — | Documentation: private helpers `_passes_cli_filters` / `_add_per_lang_tasks` (pipeline.py) carry no docstrings | Per AGENTS.md "default to no comments"; helpers are short and self-named. Skip. |
| DUP-02 | wont_fix | low | — | Code duplication: `_collect_cross_lang_plan` body repeats `if want(...): plan[...] = build_X_section(...)` | Each branch's call signature differs (rss_articles vs sitemap_urls vs search_items); table-driving would obscure not clarify. Same rationale as DUP-01. |


## Article discovery and models

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-017 | open | medium | medium | Scalability — multilingual capture can exhaust file descriptors. | `pipeline.py:699–715` holds an open spool per language and `capture_adapter.py:_read_original` opens every language’s sorted runs in one merge. The 32-way limit applies within a language only. Bound writers and cross-language fan-in and test under a low descriptor limit with discovery-order ties. |
| REVIEW30-020 | open | medium | medium | Performance — article-only builds perform a full external date sort. | `pipeline.py:1930–38` sorts even when no listing consumes the batch. Measure direct spool iteration for independent pages, preserving any required route-catalog order and feed tie semantics. |
| REVIEW30-021 | open | medium | small | Performance — discovery stores each path twice in SQLite. | `articles.py:_spool_article_paths` uses a rowid table plus a BLOB primary-key index and a directory index. Benchmark `WITHOUT ROWID` with the partial directory index on deep and wide trees, checking bytewise order and peak temporary space. |
| REVIEW30-145 | open | medium | small | Scalability — reciprocal translation checks repeat group queries for every retained page. | `translations.py:TranslationStore.validate_filters` looks up current and previous values separately for every affected ID and rebuilds identical group markup. Keep the store method as the owner of the SQL. Join previous and current rows, order by group and share a bounded group result. Verify selected, removed and ineligible variants. |
| REVIEW30-019 | open | low | small | API consistency — tag pagination delegates the index builder’s page-size check to callers. | `models.py:_tag_pages` divides by zero for `per_page=0` and accepts `True`. The public API currently delegates validation to callers in `models.SiteModelCtx.per_page` and `docs/configuration.md`. Share a positive non-boolean validator for paginated APIs and keep unpaginated and global tag calls valid. |
| REVIEW30-025 | open | low | small | Decoupling, contradictions — the XML view protocol omits operations used by article admission. | `docs/xml-source-views.md` describes independent views. `xml_contracts.XmlElement` has no `itertext`, while `xml_fields.scalar_text` calls it after comparing tags with lxml’s comment object. An independent view satisfying the declared interface cannot reliably supply commented scalar fields. Expose a scalar operation or complete the adapter contract and test an independent view. |
| REVIEW30-022 | open | low | small | Performance — translation lookups run on articles without a group. | `pipeline.py:_article_alternates` sends an empty group to `translations.py:markup` for each ordinary indexable article even though `add` omits such rows. Return early for empty groups and count SQL calls on a monolingual fixture. |
| REVIEW30-023 | open | low | small | Performance — unneeded article copies during projection. | `pipeline.py:1812–23,2022–24` replaces the article twice even for page-only work where no consumer needs the stripped record. Create a metadata view only for a retaining consumer and verify captured bytes do not enter listing/RSS stores. |
| REVIEW30-024 | open | low | small | Performance — feed selection copies the list twice. | `models.py:build_rss_model` wraps an already sliced list in `list()` after `_rss_sorted_from_heap` builds it. Use one bounded materialization for lists and tuples and retain support for very large limits. |
| REVIEW30-146 | open | low | small | Performance — the previous translation table survives filter validation. | `TranslationStore.validate_filters` leaves the temporary history rows on the same connection through later planning. Release them when comparison ends and test a second check against a new history without a table-name collision. |
| REVIEW30-018 | blocked | medium | small | Correctness, contradictions — the documented date grammar and parser disagree. | `docs/articles.md` requires a calendar date or full timestamp, but `tests/test_fuzz_article_validation.py:test_article_clock_boundaries` requires abbreviated and numeric-separator week timestamps such as `2025W242T00` and `2025W012400`. `articles.py:_parse_article_datetime` also accepts `2025-01-15Q12` and `2025-01-15T12`. The owner must decide which abbreviated times and separators to retain before changing article admission or scheduling. Then align both parsers, docs and boundary tests. |
| SCAL-01 | wont_fix | low | — | Scalability: Tag grouping retains per-language article references | One traversal groups tag memberships; the memory cost is scoped to one language's tag pages. |
| CC-01 | wont_fix | low | — | Code complexity: `_stream_projections` collects multiple projections in one pass | The shared scan is intentional; helpers separate projection logic without additional article-discovery passes. |
| REL-02 | wont_fix | low | — | Reliability/correctness: `_stream_projections` tally counts published pages matching CLI filters | Correct by design; "Discovered N" counts selected article pages while shared projections retain their complete inputs. |


## Cache persistence

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-149 | open | low | small | Data governance — generated state can appear as source changes. | `git check-ignore` found no rules for `.build-cache.json.articulous-roots/`, `.articulous-activity-*`, `.output.articulous-transaction/`, its retired sibling or `.articulous-stage-*/`. Add narrow ignore patterns for the generated paths in `cache_store.py`, `cache_activity.py`, `publication_paths.py` and `filesystem.py`. Preserve recovery data and check ordinary project files remain visible. |
| REVIEW30-172 | open | low | small | Reliability — dictionary mutations can bypass cache change tracking. | In a local `runtime.TrackedCache` probe, deletion, `setdefault`, `popitem`, in-place union and insertion of a missing key with value None each left `dirty=False`. Limit the mutation interface or track all supported operations with a missing sentinel and test true no-ops alongside changes. |
| REVIEW30-032 | open | low | small | Performance — file hashing allocates a fresh block on every read. | `runtime.py:file_hash` and `backends/publication_snapshots.py:_transfer` have separate read loops. Use `hashlib.file_digest` for hash-only regular streams and benchmark reusable `readinto` buffers for simultaneous copying and hashing. |
| REVIEW30-033 | open | low | small | Code duplication — expiration predicates and partition file patterns have separate owners. | `cache_store.py` and `output_cache.py` define identical `_is_expired` logic, and `cache_activity.py` duplicates the partition filename expression. Share the cutoff predicate and filename grammar, preserving zero-day and malformed-header tests. |
| REVIEW30-150 | open | low | small | Performance, zero-copy — the expiry index duplicates its payload for framing. | `cache_usage_index._write_index` builds the JSON bytes then concatenates the digest line and payload into another buffer before checking the size cap. Check combined length first and stream header and payload separately to the same staged descriptor. Verify exact bytes and boundary behavior. |
| REVIEW30-173 | open | low | small | Performance — shared-cache refresh copies the entire active partition twice in prepared publication. | `publication_adapter._cache_payload` copies `prepared.cache` to attach a generation and `output_cache.refresh_output_cache` copies that private dictionary into `roots` again. Transfer the private map once and preserve isolation from live incremental caches and retries. |
| REVIEW30-148 | open | low | small | Unused functions — a second rebuild entry point is used only by tests. | `runtime.should_rebuild` validates the output then calls `_admitted_rebuild`. Production uses the latter after pipeline admission. Delete the test-only wrapper and cover admission via the planner and fingerprint decisions directly in `test_runtime.py`, `test_output_types.py` and `test_fuzz_edges.py`. |
| REL-01 | wont_fix | low | — | Reliability/correctness: `save_cache` swallows `TypeError` | Intentional: a broken cache write must never crash the build. |


## Asset mirroring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-037 | open | medium | small | Performance — repeated component walks during mirror reconciliation. | `pipeline.py:357–89,425–40` probes destination chains during enumeration, cache validation, conflict removal and copying. A warm fixture build checked `output/assets` three times and `style.css` twice. Reuse ancestor results within read-only preflight, retain checks across mutations and count calls on shared directories. |
| REVIEW30-038 | open | medium | small | Performance — a timestamp change alone causes a full file copy. | `pipeline.py:389,433–40` compares entire metadata lists after content, size and mode already matched. Update only times or metadata when safe and preserve forced copying. |
| REVIEW30-039 | open | medium | medium | Performance, zero-copy — regular assets travel through Python during descriptor-to-descriptor copy. | `filesystem.py:copy_asset_file` uses `shutil.copyfileobj`. After REVIEW30-151 benchmark `copy_file_range` with short-transfer and filesystem fallback tests. Preserve staged replacement, mode, times and final identity checks. |
| REVIEW30-040 | open | low | small | Scalability — multiple sorted copies of the manifest. | `pipeline.py:251,372,385` sorts discovery paths and twice sorts the same new entries. Preserve parent-before-child ordering once and reuse it across both mutation passes. Measure peak paths retained. |
| REVIEW30-152 | open | low | small | Performance — directory mtime churn invalidates an otherwise identical asset mirror. | `pipeline._asset_manifest` stores directory mtime, but `_asset_output_matches` checks only directory existence and `_copy_asset_delta` never applies that time. A transient excluded lock can force full reconciliation. Define whether directory times matter and align comparison, copying and cache tests. |


## Native execution

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-048 | open | low | small | Observability — non-browser paths report browser errors. | `process_contracts.py:deadline_seconds` and `backends/processes.py:await_group_exit,open_session` call shared Saxon/image sessions browser sessions. Use neutral operation names or pass a command label through to diagnostics. |
| REVIEW30-047 | open | low | small | Code duplication — native and image workspace recovery repeat the same ownership transfer. | `native_workspace.py:native_workspace` and `backends/imagemagick.py:workspace` duplicate the deferred flag, reservation transfer, exception chaining and cleanup. Factor a shared context with caller-specific prefix and diagnostic and retain both failure tests. |
| REVIEW30-175 | open | low | small | Performance — native stream capture creates a new bytes object per read. | `LinuxSession._read_ready` allocates up to 64 KiB with `os.read` then copies it into the channel buffer. Benchmark a reusable scratch view with `readv` and coordinate with REVIEW30-043. Keep separate channels, EOF handling and release borrowed views before resizing. |


## Prepared builds and publication

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-055 | open | medium | small | Performance — composition sorts captured article batches again. | `capture_adapter.py:_sorted_batch` already provides sorted runs, then `builds.py:_prepare_locked` sends them through `pipeline.py:ArticleStore.sorted`. Coordinate with REVIEW30-002 to reuse stable per-language runs for listings while keeping capture lifetime and discovery order separate. |
| REVIEW30-058 | open | low | small | Performance — the catalog serializes duplicated fields and sorts paths on demand. | `composition.py:RouteCatalog.record` stores key and path in columns and again inside `asdict` JSON. `output_paths(inverse=True)` sorts an unindexed path. Profile a compact row schema and ordered path index against insertion cost and staged serialization. |
| REVIEW30-154 | open | low | small | Performance — staged route serialization decodes each JSON record just to encode it again. | `composition.RouteCatalog.serialized_routes` is used by `publication_adapter._stage_publication`. Keep the catalog as cursor owner and benchmark storing and emitting canonical serialized members directly to `publication_json` after REVIEW30-058. Verify byte ordering, escaping and cleanup on partial iteration. |
| REVIEW30-057 | open | low | small | Code duplication — successful builds close the same resources repeatedly. | `builds.py:_prepare_locked,render_prepared` register cleanup for the catalog, plan, projection and workspace, then explicitly clean them too. `pipeline.py:_run_plan` also closes queues. Assign one idempotent owner per resource and test early close, retry and exceptional exits. |
| REVIEW30-177 | open | low | small | Code duplication — artifact readers repeat part of relative-path admission. | `builds._StagedBuild.open_artifact` maintains path rules separately from `composition_contracts.validate_relative_output` and omits the control-character check. Share a validator with explicit asset access and preserve BuildError diagnostics and reader-lifetime tests. |


## Generated-site validation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-156 | open | low | small | Observability — unexpected HTML pages report a required canonical of None. | `site_validation.validate_pages` uses `plan.page_urls.get(filename)` for an unplanned physical page, then compares links against `(None,)`. Report unexpected page membership directly, separately from canonical errors. Cover unplanned files and planned pages under both canonical policies. |
| REVIEW30-066 | open | low | small | Performance — document references trigger repeated full XPath walks. | `site_validation.py:_canonical_links` traverses link attributes twice and `page_references` performs further global queries. Benchmark a single element walk in the native adapter, retaining the independent XPath contract and detached strings. |
| REVIEW30-067 | open | low | small | Architecture — separate URL resolution and redirect memoization from artifact auditing. | `site_validation.py` owns page batching, DOM extraction, URL rules, redirects, search, XML and orchestration. Extract the resolver with explicit per-validation state and retain `check_link` and `document_base` as supported integration points. |


## Sitemap generation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-068 | open | medium | medium | Reliability — index capacity is enforced only while publishing. | `pipeline.py:_build_partitioned_sitemap` validates shard URLs but schedules `sitemaps.py:write_index` after installing shards. Count exact escaped index bytes and entries in planning so a deterministic oversize failure also fails dry run before mutation. Test scaled limits and the exact boundary. |
| REVIEW30-069 | open | medium | small | Correctness — low-level partition limits admit empty and oversized shards. | `sitemaps.py:partition_sitemap` with `max_urls=0` finishes an empty shard before adding a URL. Require positive non-boolean count and byte limits consistently with `write_document` and test invalid limits plus one-entry boundaries. |
| REVIEW30-070 | open | medium | small | Performance — native shard preparation reserializes every location as JSON. | `pipeline.py:SitemapSink` serializes JSON lines, then `sitemaps.py:_ShardBuilder.append` recreates the same bytes after parsing. Feed the original encoded line to the fingerprint or fingerprint final XML with versioned cache identity. Preserve shard integrity checks. |
| REVIEW30-071 | open | low | small | Code duplication — sitemap limits live in two modules. | `pipeline.py:_SITEMAP_MAX_URLS,_SITEMAP_MAX_BYTES` and `sitemaps.py:MAX_URLS,MAX_BYTES` govern different writers. Share one limits object for shard, single-document and index paths and inject smaller test values explicitly. |


## Configuration

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-075 | open | low | small | Observability — blank section filters silently request all sections. | `tests/test_cli.py:41–49` explicitly preserves `cli._parse_only_sections` mapping blank and comma-only input to `None`. Document this in help and `docs/building.md` and warn on explicit empty selections, which can permit pruning when other filters are absent. |
| REVIEW30-158 | open | low | small | Observability — CLI logging closes handlers installed by the embedding caller. | `cli.setup_logging` removes and closes every root handler before opening the new file. Define ownership for repeated in-process calls, stage new handlers before switching and test failure to open a log with an existing caller-owned handler. |
| REVIEW30-076 | open | low | small | Code duplication — the CLI normalizes paths and configuration repeatedly. | `cli.py:main` applies overrides before `pipeline.run_build` normalizes and `build_ctx_from_config` admits again. Share one normalized internal entry point after CLI dependency checks and retain validation for direct library calls. |
| REVIEW30-077 | open | low | small | Code duplication — default configuration and log levels use parallel definitions. | `config.py:_default_config_copy` round-trips JSON while `normalize_configuration` uses deepcopy. `cli.py:_VALID_LOG_LEVELS` repeats `config.py:_LOG_LEVELS`. Use one defaults-copy helper and one level set with independent-mutation tests. |
| UNUSED-01 | wont_fix | low | — | Unused functions: Keep `deep_merge` as a shared configuration helper | Used by `config.load_or_create_config` and `config.normalize_configuration`, with direct unit tests; keep. |


## Taxonomy authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-081 | open | low | small | Correctness, contradictions — duplicate-pair order is ambiguous. | `taxonomy_reports.py:duplicate_candidates` promises ascending original-name order but emits (b,c) before (a,d) at threshold zero. Document second-name-major ordering or provide the stated order and test four unsorted inputs independently of the index. |
| REVIEW30-082 | open | low | small | Scalability — scoring materializes and sorts every matching position list. | `taxonomy_reports.py:_matching_positions` flattens already sorted postings for multiple matching names. Benchmark `heapq.merge` for dense matches while preserving tie order and the full count in `duplicate_summary`. |
| REDOS-001 | wont_fix | medium | S | Optional taxonomy matcher can retry quadratically on separator-leading names. | Security/performance review; taxonomy_completeness.py:31-44: tag `-a` produces an unanchored separator run followed by `a`; searching whitespace ending in `!` retries the run from each position. Local missing_tags cases at 1k/2k/4k characters took about 5/21/79 ms; no default build caller, only the opt-in public helper. Owner instruction 2026-10-24: stop content-focused analysis and let these findings go; no post code was executed. Declined for this pass; reconsider only on explicit owner resumption. Any future fix requires permanent failing-before/passing-after scaling/semantic controls, including literal punctuation and valid phrase boundaries. Evidence/scope: reviews/regex/README.md. |


## Browser code highlighting

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-083 | open | low | small | Contracts, contradictions — packaged initialization types exclude a tested usage. | `theme_assets/contracts/code-blocks.d.ts` requires `Document` but `tests/tooling/code-block-page.js:252` uses an element host. Type the query-capable root consistently and compile a consumer with document and element roots. |
| REVIEW30-084 | open | low | small | Reliability — a failed batch mount loses earlier controllers. | `assets/js/code-blocks.js:init` maps mounts eagerly. A later thrown mount prevents the caller from receiving prior teardown handles. Dispose already admitted controllers on failure and test a throwing second mount with a clean retry. |
| REDOS-002 | wont_fix | medium | M | Optional synchronous Prism highlighting has content-sensitive quadratic paths. | Security/performance review; code-blocks.js:30 calls highlightElement without a worker or admission bound. Packaged markup tag, Bash function and batch set-variable patterns show roughly 4x cost per doubled input in completed 1k–8k local text-only cases; no snippet was executed. Owner instruction 2026-10-24 declines further post-content/highlighting analysis and hardening. Keep disposition unless owner explicitly resumes. Future work must retain normal highlighting/copy behavior and permanent malformed-input/valid-boundary regressions, with owned cancellation if isolation is selected. Limited evidence and intentionally stopped vendor review: reviews/regex/README.md. |


## Browser search

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-088 | open | low | small | Correctness — loading exceptions skip the failure callback. | `search-client.js:search` calls `renderer.loading()` outside the try that handles matching and rendering. Define a consistent callback failure channel and test a throwing loader indicator, reset and recovery. |
| REVIEW30-089 | open | low | small | Performance, zero-copy — rendering slices the matches array for every batch. | `search-client.js:renderMatches` allocates a temporary array per `appendBatch`. Iterate by bounded index with revision checks before each append. Verify reset mid-batch and disposal during scheduling. |
| REVIEW30-090 | open | low | small | Performance — matching is synchronous over the entire selected index. | `search-client.js:matching` invokes one caller callback before batched rendering begins. Measure query latency on large indexes and offer cancellable asynchronous matching if needed, retaining full-set ranking and latest-query publication. |


## Source editing

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-097 | open | low | small | Performance — source publication checks final-path membership linearly for each change. | `source_transactions.py:SourceTransaction.changes` uses membership in the `final_paths` tuple as its sort key. Use a frozen set for membership and preserve lexical order inside each publication group. |
| REVIEW30-161 | open | low | small | Scalability — optimizing one image first retains the entire candidate path list. | `image_optimization.candidates` sorts all eligible paths before the generator yields. Benchmark ordered per-directory traversal or a bounded external sort. Preserve deterministic ordering, stage exclusion and handling of concurrent source changes. |


## Translation authoring

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-107 | open | low | small | Performance — translation cache commits every unit separately. | `translation_cache.py:put,delete` call `commit` on each operation. Benchmark explicit per-document transactions or bounded batches, defining failure and cancellation behavior and retaining invalid-value eviction. |
| REVIEW30-165 | open | low | small | Performance — translation job budgets copy the selected list twice. | `translation_jobs.file_budget` wraps `jobs[:limit]` in `list`. Use one bounded materialization for positive limits and preserve the tested unlimited zero and None cases. Document sequence requirements alongside `run_jobs`. |
| REVIEW30-166 | open | low | small | Performance — translating a deep document repeatedly walks ancestor chains. | `markup.block_units,loose_text_nodes,in_skipped` and `translation_xml.translate_attributes` repeat skip and selected-block ancestry checks. Benchmark traversals carrying inherited state per pass. Recompute after block replacement and retain protected descendant tails and comment handling. |
| REVIEW30-108 | open | low | small | Code duplication — the provider/cache adapter has several pass-through methods. | `translation_client.py:_cached,_store,_post,_system` only call injected dependencies. Inline them and patch the fake provider/cache directly in tests. Keep prompt snapshotting and retry accounting at the client boundary. |


## Local preview

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-111 | open | low | small | Observability, contradictions — preview startup says only non-200s are logged. | `preview.py:Handler.log_message` suppresses every status starting with 2. Align the startup text with the 2xx rule and test representative success, redirect and failure codes. |
| REVIEW30-110 | open | low | small | Performance — preview resolves successful requests twice. | `preview.py:send_head` calls `_file_target` then the base handler calls `translate_path` for the same route. Benchmark sharing the admitted request path within one response while retaining index checks, redirects, aliases and HEAD behavior. |


## Verification tooling

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-122 | open | low | small | Observability — wheel smoke tests hide the installer's diagnostic. | `tests/test_distributions.py:command` propagates a captured command failure without showing stderr. Both wheel installs here reported only exit status until probing the isolated interpreter for pip. Preflight `ARTICULOUS_BUILD_PYTHON` and surface a bounded diagnostic for failed build and install commands. |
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
| REVIEW30-126 | open | low | small | Performance, zero-copy — measuring each JavaScript function encodes the entire file again. | `complexity_native.diagnostic_record` encodes source to UTF-16 for each diagnostic, then independently computes the same two content digests. Share one encoded buffer as in `complexity_gate.check_javascript_functions` and reuse each digest. Verify offsets with supplementary characters. |
| REVIEW30-127 | open | low | medium | Scalability — diagnostic matching scans every JavaScript scope per function. | `complexity_native.diagnostic_region` builds a candidate list for every ESLint message. Index source boundaries by kind or sweep ordered diagnostics and active scopes. Preserve nested smallest-region selection and ambiguous-boundary errors. |
| REVIEW30-128 | open | low | medium | Performance — checking the JavaScript inventory starts Node once per file. | `complexity_gate.check_file` invokes `complexity_native.javascript_tree` and transfers a whole AST each time. Benchmark one owned batch emitting compact scope records with per-file identities. Keep independent inventory, failure attribution and source-change checks. |
| REVIEW30-129 | open | low | small | Performance — static method coverage repeatedly scans the token stream. | `native-coverage.mjs:methodStart` uses `tokens.find` from token zero for each static method. Index token starts or binary-search the sorted spans. Compare offsets for accessors, computed names, comments and many static methods. |
| REVIEW30-131 | open | low | small | Performance, contradictions — output metrics keep a previous page alive during the next read. | `docs/generator-composition.md:614` promises release between files. In `output_metrics.scan`, locals `raw`, `document` and XPath results `found` can retain bytes and trees through subsequent reads and skipped pages. Scope per-page accounting in a helper and measure peak memory on alternating large and blank files. |
| REVIEW30-132 | open | low | small | Performance — output metrics repeatedly compile region XPath expressions. | `output_metrics.scan` calls `document.xpath` for every page and selector. Compile once per scan, reuse the region accounting with `one_page` and align invalid-expression diagnostics with REVIEW30-168 and the per-page match count. |
| REVIEW30-133 | open | low | medium | Performance — output metrics allocate full serialized blocks and gzip buffers only to count bytes. | `output_metrics._region_bytes,scan,one_page` discard each buffer immediately after measuring it. Benchmark counting sinks and chunked compression on large pages. Verify identical HTML fragment boundaries, tails, encoding and estimated compressed sizes. |
| REVIEW30-181 | open | low | small | Performance — aggregate measurement repeats complete source inventories. | `complexity_gate.measured_report`, `measured_all` and `main` each invoke the full Python and JavaScript check, including fresh Node parsing. Consolidate redundant checks while preserving independent source verification before publication, staged readback and change detection. |
| REVIEW30-184 | open | low | small | Performance — native XSLT measurement starts an isolated worker for each uncached expression. | `complexity_xslt.measure_source` caches a single sheet and `complexity_xpath.compile_xpath` starts a process per miss. Measure startup cost across calibration and repeated expressions. Consider sharing the bounded cache within one measurement while retaining independent calibration, compiler identity checks and native failure isolation. |
| REVIEW28-68 | wont_fix | low | small | Verification: six site fixture XSLT stylesheets are outside the packaged-template complexity inventory. | Owner decision 2026-11-21: retain the packaged XSLT scope. The fixture article template measures 10 and its top-level declarations are outside the gate parser. Reconsider only if the owner reopens fixture measurement. |


## Packaged content stylesheet

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-136 | open | medium | small | Correctness — block paragraphs can emit duplicate HTML class attributes. | In `theme_assets/xsl/content.xsl:render-paragraph`, a fixture `<p CLASS="red"><div/></p>` emitted `<div class=" " CLASS="red">`. HTML readers can lose the authored class. Match unqualified class names case-insensitively and merge into one attribute. Test mixed case and supplied wrapper classes. |
| REVIEW30-137 | open | low | small | Output size — block paragraph wrappers emit empty class tokens. | `render-paragraph` always joins two values with a space, producing `class=" "` or `class=" red"` in local transforms. With the class merge above, omit absent values and separate nonempty tokens once. Cover empty, authored-only and theme-only classes. |
| REVIEW30-138 | open | low | small | Performance — paragraph classification selects all block descendants. | `content.xsl:render-paragraph` only tests the truth of `$blocks`. Benchmark a first-match descendant predicate on deep paragraphs with early, late and absent blocks while preserving case folding. |
| REVIEW30-139 | open | low | medium | Performance, zero-copy — trimming code builds temporary copies of left subtrees. | `content.xsl:code-trim-parts` uses `xsl:copy-of` then converts the fragment back to a node set at every split. Benchmark passing the selected nodes directly and computing the full left text length separately. Preserve all sibling text, inline markup and whitespace across both halves. |


## Documentation

| id | status | severity | effort | description | notes |
|----|--------|----------|--------|-------------|-------|
| REVIEW30-140 | open | low | small | Documentation, contradictions — publication memory ownership differs by backend. | `docs/architecture.md:136` describes one immutable route snapshot for every prepared publication. `publication_adapter._stage_publication` streams catalog members, while `publication_input` materializes route values. Document both paths and their lifetimes against the staged-publication regression in `tests/test_publication.py`. |
| REVIEW30-141 | open | low | small | Documentation, contradictions — the verification guides give C901 different status. | `docs/generator-composition.md:673` calls it required, `docs/development.md:125` calls it supplementary and `.github/workflows/main.yml` runs default Ruff and the aggregate gate. State the authoritative local and CI checks together and align commands without weakening the per-function limit. |
| REVIEW30-142 | open | low | small | Documentation — the composer overview lists only two of four extension points. | `docs/generator-composition.md:232` introduces pages and templates. `extensions.BuildComposition` also accepts `artifacts` and `project_model`. Link their contracts here and show callback order, available catalog contents and projection timing. |
