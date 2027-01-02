# Architecture

[Documentation](../README.md#documentation)

Articulous is a Python library and command-line application that turns local
article XML, XSLT templates and assets into a static website. Site content,
appearance and deployment policy belong to the caller. Articulous owns build
planning, rendering, generated-file ownership and optional local publication.

This guide describes the current implementation. Use
[getting started](getting-started.md) for setup and
[Python integration](generator-composition.md) for API examples.

## Build flow

Both build paths share the planner in [`pipeline.py`](../articulous/pipeline.py)
and the rendering tasks in [`xslt_tasks.py`](../articulous/xslt_tasks.py).
The diagram shows runtime flow.

```mermaid
flowchart TD
    Inputs["Articles, templates, assets and configuration"] --> Incremental["CLI or run_build"]
    Inputs --> Prepared["Python caller: prepare_build"]
    Incremental --> Shared["Shared planning and rendering helpers"]
    Prepared --> Shared
    Shared --> Files["Incremental: replace selected output files"]
    Shared --> Stage["Prepared: render a private generation"]
    Stage --> Validation["Validate artifacts and run caller checks"]
    Validation --> Discard["check_build: discard the private generation"]
    Validation --> Publish["Optional publication backend"]
    Files --> Output["Published files, cache and ownership record"]
    Publish --> Output
```

### Incremental build

The installed `articulous` command and `python -m articulous` enter [`cli.py`](../articulous/cli.py).
The CLI parses options into a `BuildRequest`, loads configuration, applies path
checks and overrides, sets logging and checks dependencies. The CLI then enters
the incremental build with the validated configuration.

Library callers enter through [`pipeline.run_build`](../articulous/pipeline.py).
Both paths follow the same workflow.

1. Normalize configuration and construct the private `BuildCtx` implementation.
2. Lock the output and cache, then load their cache and durable ownership state.
3. Discover articles, capture their inputs and build the required projections.
4. Plan routes and tasks; reject collisions and unsafe route migrations.
5. Record pending ownership, prepare output paths and mirror assets.
6. Run selected tasks and close their queues after submitted work settles.
7. Prune obsolete owned output and finalize cache and ownership records.
8. Release the projection's article stores and temporary workspaces.

Fingerprints let unchanged outputs skip rendering. Individual output files are
replaced atomically; the complete incremental build can be partly updated after
a failure. Filters select work while shared listings and feeds retain their
documented scope. See [building and recovery](building.md).

### Prepared build and publication

[`builds.py`](../articulous/builds.py) reuses the planner with private output and
captured inputs. Prepared builds require an unfiltered request and render a fresh
generation, even if the request has `dry_run=True` or cached output exists.

`prepare_build` acquires locks and captures inputs. `render_prepared` executes
the plan once. `validate_generated` checks manifest targets and the staged-tree
fingerprint, then runs supplied validators. Theme-specific HTML/link checks are
opt-in. Revalidation revokes earlier validation handles before running checks.

`check_build` validates and discards its private generation. It preserves the
published files, cache and ownership record; lock files may remain after release.
[`publication.build_site`](../articulous/publication.py) instead selects a capable
backend, recovers any pending publication, prepares and validates the generation,
then publishes it. Its default Linux backend provides rollback and journal
recovery, with a brief visibility gap during directory replacement.

## Modules and responsibilities

| Area | Implementation and responsibility |
|------|-----------------------------------|
| Admission | [`config.py`](../articulous/config.py) loads/defaults/validates configuration and checks paths. [`sections.py`](../articulous/sections.py) defines shared section and URL-pattern policy. |
| Shared build inputs | [`build_inputs.py`](../articulous/build_inputs.py) supplies article streams, source bytes, selection rules and lock paths to capture and build callers. |
| Incremental state | [`incremental_cache.py`](../articulous/incremental_cache.py) checks ownership generations, loads fingerprints and finalizes cache and ownership records under the build locks. |
| Incremental output changes | [`incremental_outputs.py`](../articulous/incremental_outputs.py) retains unselected routes, journals planned changes, applies migrations and asset updates, and prunes stale paths. |
| Articles and publication policy | [`articles.py`](../articulous/articles.py) discovers and parses XML, captures source bytes and reports invalid records. [`article_contracts.py`](../articulous/article_contracts.py) defines publication state and eligibility. Scheduling uses one evaluation time for a build or capture. |
| Article storage | [`article_store.py`](../articulous/article_store.py) stores source snapshots and language spools and sorts articles in bounded chunks. [`search_order.py`](../articulous/search_order.py) reuses those sorted runs to order search rows by one field. |
| Models and planning | [`models.py`](../articulous/models.py) builds page and feed models and URLs. [`pipeline.py`](../articulous/pipeline.py) coordinates projections, task creation and dispatch. [`output_manifest.py`](../articulous/output_manifest.py) records routes and checks generated path collisions. |
| Output admission and assets | [`output_admission.py`](../articulous/output_admission.py) checks generated paths before registration. [`asset_mirror.py`](../articulous/asset_mirror.py) compares manifests, plans reconciliation and applies asset changes. |
| XSLT rendering | [`xslt_tasks.py`](../articulous/xslt_tasks.py) owns transform descriptors, disk-backed queues and model projection. [`engines.py`](../articulous/engines.py) dispatches transforms and binds revisions. [`stylesheet_graph.py`](../articulous/stylesheet_graph.py) captures dependencies and resolves their logical URIs. [`saxon_input.py`](../articulous/backends/saxon_input.py) prepares SaxonC inputs and parameters. |
| Native rendering | [`sitemaps.py`](../articulous/sitemaps.py) serializes and partitions sitemaps. [`projection_writers.py`](../articulous/projection_writers.py) manages search and sitemap spools, builds XML models and writes search JSON, robots.txt and extra artifacts. |
| Task execution and fingerprints | [`runtime.py`](../articulous/runtime.py) owns cache primitives, hashing, timing and the thread-pool workflow. Submission is limited to twice the worker count; failures cancel pending work and drain submitted tasks. |
| Route and capture adapters | [`composition.py`](../articulous/composition.py) stores route projections in SQLite. [`capture_adapter.py`](../articulous/capture_adapter.py) exposes captured articles through scoped readers. |
| Build lifecycle | [`builds.py`](../articulous/builds.py) owns prepared-generation state, validation revisions, private resources and read-only capability views. |
| Publication | [`publication.py`](../articulous/publication.py) selects capabilities and coordinates publication. [`publication_adapter.py`](../articulous/publication_adapter.py) projects private build state into backend input data. |
| Files and retained ownership | [`filesystem.py`](../articulous/filesystem.py) owns file/lock/staging primitives. [`ownership.py`](../articulous/ownership.py) stores durable output provenance and routes; [`migrations.py`](../articulous/migrations.py) plans owned route obstructions. |
| Native boundaries | [`backends/`](../articulous/backends/) contains publication, process, locking, image, HTTP-provider and XPath adapters. [`native_workspace.py`](../articulous/native_workspace.py) retains private native input copies through settlement or recovery. |

The planner constructs `BuildCtx`, selects sections and assembles the tasks
in a `BuildPlan`. The plan coordinates queue closure and releases projection
resources after use, including on exceptional exits. These are implementation
details. Callers compose the library through the public contracts below.

## Contracts and adapters

A contract defines accepted data and operations. An adapter translates that
contract into concrete storage, XML, filesystem or process operations. Contract
modules define request/configuration shapes, value records and focused protocols
without requiring concrete planner, engine or storage classes.

| Contract | Role |
|----------|------|
| [`configuration_contracts.py`](../articulous/configuration_contracts.py) | Build requests, configuration schemas and engine-name admission. |
| [`composition_contracts.py`](../articulous/composition_contracts.py), [`extensions.py`](../articulous/extensions.py) | Routes, extra pages/artifacts, captured-site readers and composition callbacks. |
| [`transform_contracts.py`](../articulous/transform_contracts.py) | Structural engine interface and ordinary transform failures. |
| [`build_contracts.py`](../articulous/build_contracts.py) | Prepared/staged/validated capabilities, artifact readers, validators, diagnostics and reports. |
| [`publication_contracts.py`](../articulous/publication_contracts.py) | Backend capabilities and the publication input boundary. |
| [`process_contracts.py`](../articulous/process_contracts.py), [`recovery_contracts.py`](../articulous/recovery_contracts.py), [`lock_contracts.py`](../articulous/lock_contracts.py) | Native-session operations, recovery identities and resource exclusion. |
| [`validation_contracts.py`](../articulous/validation_contracts.py) | Caller-supplied publication expectations and compact validation results. |

The pipeline calls its built-in XSLT adapters through the internal
`TransformEngine` protocol. A composer
receives `CapturedSite` and route values rather than the private article store.
The [publication adapter](../articulous/publication_adapter.py) chooses the
input for the specific backend `publish` method. Both forms borrow the staged
output and a verification callback for the duration of that call.

- Ordinary methods receive `PublicationInput`. The adapter materializes the
  cache as text and creates read-only mappings of owners, routes and translations.
  These values are independent of the catalog.
- Methods marked with `accepts_staged_publication`, including the POSIX method,
  receive `StagedPublicationInput`. The adapter streams ordered catalog entries
  into the ownership file and serializes the cache to a separate file. The
  backend borrows both paths and their digests from a private workspace that
  the adapter cleans up after the call. An override must opt in itself.

## Data and resource ownership

Article discovery feeds the requested projections in a shared scan. Full article
XML is spooled for new or changed articles. A matching cached article keeps its path, size and digest. If rendering becomes necessary, the build reads the file and rejects a digest mismatch. Shared listings keep metadata.
Sorting uses temporary chunks. Sitemap/search sinks are disk-backed, RSS keeps
a bounded newest-item heap (or one per language), and translation-link lookup
uses SQLite. Listing pages share one pagination pass with sitemap planning when
listing URLs are enabled. Tag planning consumes one group at a time and releases
its membership list as it advances. The public tag model builder returns a list.
Transform descriptors are written to private files
and decoded only after worker admission. The thread pool admits up to 64 MiB
of charged input at once, with one task admitted alone when its charge exceeds
that budget. The charge includes the descriptor and source bytes, while
caller-owned data, projected model bytes, native transformations and generated
output follow their own lifetimes. Tag groups, route inventories,
fingerprint maps and some model collections still grow with admitted content.

| Resource or state | Owner and lifetime |
|-------------------|--------------------|
| Article stores, model spools and task queues | The containing build/capture owns them until planning/rendering and submitted tasks settle; cleanup closes readers, then attempts to remove every temporary file. Failed removals stay owned for a retry; one error is raised directly and several form an `ExceptionGroup`. |
| Route metadata | Incremental builds keep immutable route values in the manifest. Prepared builds own a SQLite catalog until close. Ordinary publication copies its routes into a mapping. Staged publication consumes catalog iterators during serialization, closing them on success or failure. Caller-created catalogs have a caller-owned context. |
| Prepared generation | One private `_BuildState` owns lifecycle state. Public handles expose scoped views. Artifact readers settle before publication; closing the owner retires capabilities, and containing-context exit reclaims workspaces and locks. |
| Generated-output staging file | The filesystem adapter owns the original staging descriptor and verifies identity before atomic replacement. Callers borrow the writer within its scope. |
| Native Saxon session | The native adapter admits descriptor borrows; the session holds the leader's PID lease through group quiescence, diagnostic drainage and pipe closure. Uncertain cleanup retains the reservation and private inputs for recovery. |

The fingerprint cache is an optimization. The current ownership sidecar is the
durable source for retained files and route semantics; derived cache metadata
cannot override it. Partial sitemap builds include eligible retained extra pages
using that saved policy. A pending journal with missing route semantics requires
a full build. If the committed sidecar lacks required route data, even a full
build rejects it. Restore a valid sidecar or use an empty output directory.
The current plan's `OutputManifest` checks route collisions before writes.
Its path trie marks each generated file. After incremental preflight, the trie,
cached ancestor checks and superseded routes are released. Rendering retains
current routes and a single ownership path map, plus the paths and fingerprint
keys to retire. Filesystem checks still run before stale-output deletion. An unchanged build skips ownership serialization when its
generation and observed sidecar file still match under the output lock.
See the [retained-state measurements](../reviews/retained-state/README.md).

Whole-site publication has a separate journal and backup lifecycle. Its reserved
transaction directory cannot overlap source/configuration or state paths.
Publication recovery and incremental ownership recovery are distinct workflows;
see [output and ownership](output.md) and [recovery actions](building.md#recover-after-a-failure).

## Optional components

These are library capabilities or explicitly selected tools; the standard build
does not automatically invoke every exported helper.

| Component | Boundary and use |
|-----------|------------------|
| Publication validation | [`site_validation.py`](../articulous/site_validation.py) checks local pages, links, redirects, search and sitemap data against `ValidationPlan`; callers wire it into their validation workflow. Its public `page_references` projection accepts the independent `ReferenceSource` XPath-attribute protocol, detaches plain values from a borrowed parsed document, and lets audits share one parser owner. |
| Metadata catalogue | [`catalogue.py`](../articulous/catalogue.py) builds reusable publication metadata and tag-count projections, independently of theme XML and route-catalog storage. |
| Authoring and translation | Taxonomy/markup/translation contracts support explicit editing and provider workflows. [`translation_jobs.py`](../articulous/translation_jobs.py) coordinates jobs; [`translation_client.py`](../articulous/translation_client.py) handles retries/cache through provider/cache interfaces. [`translations.py`](../articulous/translations.py) separately serves build-time reciprocal links. |
| Source edits and images | [`source_transactions.py`](../articulous/source_transactions.py) stages file edits and attempts rollback after publication failure. [`image_optimization.py`](../articulous/image_optimization.py) uses an explicit image backend; normal asset mirroring does not optimize source images. |
| Theme resources and browser clients | [`theme_resources.py`](../articulous/theme_resources.py) returns immutable path/byte resources. Callers export and wire the optional code/search assets; they are not a default JavaScript dependency of the generator. |
| Local preview and metrics | [`preview.py`](../articulous/preview.py) serves a caller-selected tree on loopback. [`output_metrics.py`](../articulous/output_metrics.py) performs local size accounting. Neither deploys the site. |
| Verification tools | Coverage/complexity modules and packaged tooling assets support the documented acceptance workflows, independently of a site's normal build command. |

## Limits and extension points

Standard builds rely on the current Unix filesystem/locking layer. Supervised
Saxon execution and the implemented whole-site publisher require Linux. Their
Windows/macOS backends are unsupported. The publisher reports atomic whole-site
visibility and power-loss durability as unsupported; callers can require those
capabilities and receive rejection before staging.

Native supervision covers workloads that remain in the admitted session/group.
Retained recovery depends on eventual native stop evidence, successful resource
cleanup/storage and an owner or operator completing recovery. It does not prove
safe containment of detached workloads or unrestricted OS behavior.

Sites select built-in rendering engines by name for each section. Sites extend
the build through composition callbacks, extra pages and artifacts, validators
and publication/provider backends. Content vocabulary,
templates, hosted redirects and deployment remain site responsibilities. Use
[Python integration](generator-composition.md) for those contracts and lifetime
rules, [engines](engines.md) for rendering policy and
[development](development.md) for regression and measurement workflows.
