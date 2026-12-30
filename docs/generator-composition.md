# Generator composition and publication

[Documentation](../README.md#documentation)

Articulous owns route planning, model projection, caching, rendering and local
publication. Callers supply site-specific content loaders, XML schemas, themes,
validators and hosting rules. This is the developer reference for composing a
build. For everyday commands and failure recovery, start with the
[build and recovery guide](building.md).

## Index options

Public build entry points accept the independent `BuildOptions` interface and
`ConfigurationInput` mapping, then normalize a private copy through one adapter.
For callers without a CLI:

```python
from articulous.configuration_contracts import BuildRequest
from articulous.builds import check_build

report = check_build(BuildRequest(), {}, root)
```

`BuildRequest` validates boolean flags, copies/deduplicates selection sequences
into immutable tuples, and carries a `Path` for configuration identity. Empty
selections remain unfiltered. `SiteConfiguration` composes independent typed
blocks; their required keys define validation regardless of implementation
defaults. Malformed schema values raise `ConfigurationError` (a `ValueError`).
`ConfigurationOptions` narrows the view needed by JSON/CLI path adapters. CLI
parsing uses `cli.build_request` to normalize arguments directly into a `BuildRequest`.
Partial configuration mappings merge with defaults without mutating the caller.
`admit_configuration` projects types only after complete schema validation;
`normalize_configuration` additionally validates paths and applies request flags.

The defaults remain numbered index pages and no page for an empty language.
Opt in through configuration:

```json
{
  "urls": {"index_first": "/{lang}/"},
  "site": {
    "bare_default_language": ["index"],
    "pagination": {"empty_index": true}
  }
}
```

Merge this fragment with the rest of the site's configuration. With English as
its default language, the site generates `/` and `/fr/` for page one; later pages
retain the configured `urls.index`, normally `/page/2/` and `/fr/page/2/`.
Page two links back to the canonical root. No numbered page-one alias or redirect
is emitted in this mode. `index_first` must be a local directory pattern ending
in `/`, with plain `{lang}` placeholders and no other fields.

The public model equivalent is
`build_index_models(articles, lang, ctx, options=IndexOptions(first_pattern="/{lang}/", include_empty=True))`
from [`articulous.models`](../articulous/models.py). Omitting `options` uses
`ctx.index_options` when present, otherwise the default `IndexOptions()`.
Model contexts supply `default_language` and `bare_default_language` as defined
by `SiteModelCtx`. An empty `bare_default_language` tuple preserves each
configured language prefix.
Inputs must already be publication-filtered, language-filtered and sorted newest
first. The collection supplies its length and supports iteration; pages consume
it in bounded batches. The builder rejects disabled languages and nonpositive
or boolean page sizes. Empty enabled languages produce `page=total_pages=1`,
no articles and empty previous/next URLs when `include_empty` is enabled.

## Composed routes and extra pages

[`articulous.composition_contracts`](../articulous/composition_contracts.py) defines immutable
`Route` and `ExtraPage` values. A route has a stable `key`, `section`, canonical
`url`, relative POSIX `output_path`, optional `language`, `category` and boolean
`sitemap` eligibility. Route and artifact output paths must be encodable as
UTF-8. Use literal spaces and Unicode characters in filenames and percent-encode
them in canonical URLs. Extra pages require section `pages` and a `page:` key.
Both incremental and prepared builds consume the `extra_pages` iterable once
and check every item is an `ExtraPage` before acquiring build locks.
URL admission requires a string; `None`, booleans, numbers and collections are
rejected immediately. Existing empty and root-relative string forms remain admitted
at this boundary; composition still checks canonical agreement below.
Their canonical URL must agree with the output path and configured base URL,
including its deployment prefix and URI encoding.

Sitemap categories are independent of route discovery:

| Category | Inclusion when `sitemap=True` |
| --- | --- |
| `article` | Included; built-in routes retain article indexing eligibility |
| `static` | Included regardless of the listings toggle |
| `listing` | Included only when `sitemap.include_listings` is true |
| `excluded` | Never included |

An `ExtraPage` requires a `Route`, XML `model` bytes and a `pathlib.Path` for
`stylesheet`. The path may be relative or absolute. The composer can generate
the file later. The `engine` can be `lxml` (default) or `saxonc`, and the
`role` can be `page` (default) or `not-found`.
Stylesheets and their dependencies use the existing captured transformation
pipeline. SaxonC uses the configured executable and existing fallback behavior.
A not-found page must have category `excluded`; its filename, language, HTML
`noindex` and actual HTTP 404 hosting behavior remain caller responsibilities.

Initialize a caller using the same configuration normalization as the CLI:

```python
from pathlib import Path
from articulous.cli import build_request, parse_cli_args
from articulous.config import apply_cli_overrides, load_or_create_config

root = Path(".").resolve()
cli = build_request(parse_cli_args([]))
config = load_or_create_config(root / "config.json")
apply_cli_overrides(config, cli, root)
```

For a site with an `xsl/pages/about.xsl` template accepting `<about>`:

```python
from articulous.composition_contracts import ExtraPage, Route
from articulous.composition import RouteCatalog
from articulous.pipeline import run_build

about = ExtraPage(
    route=Route(
        key="page:about", section="pages",
        url=config["site"]["base_url"].rstrip("/") + "/about/",
        output_path="about/index.html", category="static",
    ),
    model=b"<about><title>About this site</title></about>",
    stylesheet=root / "xsl/pages/about.xsl",
)
with RouteCatalog() as routes:
    run_build(cli, config, root, extra_pages=[about], route_catalog=routes)
    for route in routes:
        print(route.key, route.url, route.output_path)
```

Use a fresh catalog for each build. The SQLite adapter implements independent
`RouteReader`/`RouteWriter` interfaces. The temporary table stores each route
field once. Iteration follows insertion order, while publication reads owners
in path order and route metadata in key order. The catalog is re-iterable
until its context closes. Each admitted cursor belongs to the catalog. Iterator
exit releases it. Catalog close attempts every remaining cursor and then the
connection, reporting multiple failures as an `ExceptionGroup`. If connection
close fails, retry `close()` on the catalog to settle outstanding resources.
Closing the connection invalidates all its cursors. Resuming a reader after
cutoff raises before a native read. Initialization and cursor-admission failures
close their new resources. The catalog includes planned generated files, cached outputs
and retained ownership from partial builds; mirrored assets are not routes.
Discovery does not scan rendered HTML or depend on sitemap inclusion. Pass
`build_request(parse_cli_args(["--dry-run"]))` to discover routes without rendering or publishing files.
Supply extra pages on each build that should generate them. They use the shared
collision checks, stylesheet/model fingerprints and output ownership machinery.
Route metadata is persisted with ownership independently of fingerprint caches,
so partial discovery preserves exact canonical URLs, languages and sitemap
eligibility after cache loss or replacement. Each committed sidecar must contain
metadata for every owned route. Restore the matching current sidecar or choose
a new, empty output directory if a populated tree has lost that record.

Index and tag routes preserve the model's exact canonical URL, including its
choice of a trailing slash, first-index override and paginated tag URL. Discovery
does not reconstruct those canonical URLs from output filenames.

Duplicate keys, duplicate destinations, file/parent overlaps, path escapes and
the reserved `assets/` namespace fail during planning. Explicit extra pages are
planned even when built-in sections are filtered; `pages` is not a CLI `--only`
section. Native and XSLT sitemaps apply the same extra-page inclusion policy.
Resupplying an extra selects its existing ownership during partial builds, so
repeating or editing it does not collide with itself. Moving an extra page under
the same stable key retires its old output. Omitted extras remain retained during
partial builds; artifacts use their output path as identity, so retiring an old
artifact path requires a full build without that declaration. Different retained
owners still block colliding destinations.

A partial sitemap rebuild includes retained extra pages using their saved
category and `sitemap` flag. This works after fingerprint-cache loss and applies
equally to native and XSLT sitemap writers. Resupplied page
declarations replace the retained key's inclusion policy; a full build omitting
that declaration removes the old page.

Ownership decoding requires the current version (integer 2), the pending flag,
publication identities, routes, generation and translation metadata. Publication
identities are absent (`None`) or two nonnegative, non-boolean integers.
Pending journals may contain incomplete routes and null generation and
translation metadata. Full recovery rebuilds those records before committing.

`build_tag_index_model(articles, lang, ctx)` returns a `TagIndex` containing
`TagSummary(tag, slug, count, url)` entries and a `to_xml()` method. Pass the same
sorted, eligible language collection used for tag archives. Repeated labels on
one article count once; distinct labels that normalize to the same slug fail.
Entries preserve first-seen order and use each archive's first-page URL. An empty
input produces an empty tag index. Construct an `ExtraPage` from its XML to render
it; the engine does not automatically choose a tag-index route or template.
Display labels, sidebar limits and sorting remain theme choices.

`catalogue.PublicationCatalogue(records, languages)` supplies a stable article
tuple and cached `tag_counts(language)` projections. It counts listing-eligible records
directly into per-language totals in one pass and returns immutable
`TagCount(slug, count, label)` values sorted by slug. Repeated normalized tags
count once per record; the first written label is retained. This metadata
contract preserves Morpha's C++/C# normalized-membership counts and does not
relax the separate archive-output collision checks. Empty enabled languages
have empty counts; disabled/invalid language identities are rejected.

Catalogue records are borrowed and must remain unchanged for its lifetime;
the engine's frozen `CapturedArticle` records satisfy this directly. Counts
are derived once and are not another mutable publication-state owner. Retained
storage is proportional to article references and unique language/tag pairs;
no DOMs or native handles are retained. Site adapters own display dates,
sidebar ordering/limits and XML conversion. Use the actual `RouteCatalog`
for known routes, independently of sitemap inclusion, rather than rerunning
tag pagination to discover links.

`composition_contracts.ExtraArtifact(output_path, bytes)` declares a non-page generated
file. Pass `extra_artifacts` to `run_build`, `prepare_build`, `check_build` or
`build_site`. Artifacts share regular output-path, ownership, collision,
fingerprint-cache and publication/recovery checks; they are excluded from
sitemaps. Their bytes are immutable caller inputs. HTML pages continue to use
the rendering pipeline through `ExtraPage` or built-in sections.

A `BuildComposition.artifacts` factory may derive these bytes from captured
articles and the planned page catalog. Its artifacts are registered before the
template-data factory runs, so templates see the complete catalog. Factories
are synchronous and may not mutate staged output. All declared artifact bytes
must be admitted/funded by the caller; failed planning/rendering/validation
publishes none of them. Engine ownership is authoritative: a site report is
metadata, not a second ownership marker. Hosting directives and deployment
rules remain caller policy; declaring `.htaccess` locally authorizes no remote
overwrite, removal or hosting change.

## Prepare, render and validate

`builds.capture_site(cli, config, root)` offers the same lifetime-scoped source
capture for authoring/audit tools without rendering or publishing. It validates
the site configuration, captures source records/policies once and creates no
output/cache files or publication locks. Consumers may retain immutable article
records, but must finish/close borrowed iterators within its context. Morpha's
source requirements are applied by one `portal/source_policy.py` adapter shared
by ordinary builds and source-audit tools.

Pass `composer=captured_site_callback` to `prepare_build`, `check_build` or
`build_site` to compose against the engine's article generation. The callback
receives a `CapturedSite` and returns a [`BuildComposition`](../articulous/extensions.py).
Iterate
`snapshot.articles(language=None)` for immutable `CapturedArticle` records,
newest first with stable discovery-order ties. Records own their XML bytes;
they do not expose spool paths. All publication policies use `captured_at`.
`invalid_articles` lets a caller reject parse failures before rendering.

Before calling the composer, the engine captures configured XSLT sections,
stylesheets on directly supplied `extra_pages`, and their transitive local
includes and imports. Declare additional on-disk stylesheets needed by the
composer with `stylesheet_dependencies=(root / "xsl/pages/extra.xsl",)` on
`prepare_build`, `check_build` or `build_site`. Each entry is a `Path`, relative
to the working directory or absolute. The engine discovers its dependencies
using the original logical URI, including for files outside the XSL directory.
An empty declaration is the default.

Generated templates need no declaration. If a generated template introduces
an include or import from disk, declare that dependency unless it was already
captured. Preparation rejects undeclared disk reads before rendering.
Changes to captured files during callbacks apply to the next build.

The four optional fields take effect in this order.

1. `pages` adds a tuple of [extra pages](#composed-routes-and-extra-pages) to
   the caller's declarations. The planner records built-in routes, extra pages
   and any `extra_artifacts` supplied directly by the caller.
2. `artifacts(snapshot, routes)` sees that catalog and returns
   [`ExtraArtifact` values](../articulous/composition_contracts.py). The planner
   registers their routes before invoking the template factory.
3. `templates(snapshot, routes)` sees the complete, re-iterable catalog and
   returns unique `TemplateInput(relative_path, bytes)` values. The engine
   places them in a private in-memory overlay, rejects unsafe paths and symlinks,
   then freezes the final graph with generated bytes taking precedence.
   External resources keep their logical locations.
4. During rendering, workers call `project_model(model)` immediately before
   transforming captured article bytes or other in-memory XML. Each
   [`ModelInput`](../articulous/extensions.py) carries source bytes, a relative
   output path and read-only transform parameters. Return XML bytes for the
   transform. Calls may run concurrently. Path-based models and native writers
   bypass projection.

The prepared context owns source spools, active readers, the route catalog,
overlay and captured engines. It closes readers before reclaiming their storage;
resuming a borrowed iterator after exit fails before another native read. A
global merge explicitly registers and closes each child iterator; retaining
another reference cannot postpone that settlement. Cleanup exceptions still
run the remaining child/spool cleanup callbacks before propagation (LIFE-001).
This is explicit resource settlement, independent of garbage collection. A
retained article record remains valid because its bytes are owned. Template and
policy callbacks are synchronous trusted code, not sandboxed plugins. Exceptions,
invalid results and capture failures release their owned resources and do not
publish. Source/template storage scales with admitted content and generated
inputs; callbacks fund any records they retain and must not retain live handles
past context exit. These APIs do not promise an atomic snapshot of unrelated
source-tree files being edited by another writer.

Each snapshot lazily sorts a language once and reuses that immutable batch.
Every iterator opens its own read handles; closing one reader leaves other
readers and shared sort files valid. Snapshot close settles active readers and
clears batch references before its workspace removes the files, including after
sorting failures. The three-article/two-language regression retains five files
after both one and ten complete reads, with unchanged bytes after the first
read; the previous implementation retained 23 files after ten reads. Storage now
depends on captured content and sort chunks, rather than successful read count.

[`articulous.builds`](../articulous/builds.py) exposes a context-managed whole-site
lifecycle through the independent `build_contracts.BuildAPI` interface.
`build_contracts` defines opaque prepared/staged/validated capabilities, read-only
route/artifact views, diagnostics, reports, validators and errors without importing
planners, storage, native locking or XML implementations. Implementation state has
one private owner; handles expose no cache, task plan, workspace or build context.
These APIs merge and validate a copy of the supplied configuration,
resolve paths against `project_root` and require an unfiltered build. They reject
`only_sections`, `only_langs` and `only_slugs`; incremental partial builds remain
available through `run_build`. Whole-site preparation always captures and renders
a fresh generation, regardless of `cli.dry_run` or fingerprint-cache hits.

```python
from articulous.builds import (
    check_build, prepare_build, render_prepared, validate_generated,
)
from articulous.build_contracts import Diagnostic

def validate_about(staged):
    with staged.open_artifact("about/index.html") as source:
        if not source.read(4096).strip():
            return [Diagnostic("Empty about page", path="about/index.html")]
    return []

report = check_build(
    cli, config, root, extra_pages=[about], validators=[validate_about],
)
print(report.routes, report.diagnostics)

with prepare_build(cli, config, root, extra_pages=[about]) as prepared:
    staged = render_prepared(prepared)
    checked = validate_generated(staged, validators=[validate_about])
    print(checked.diagnostics)
```

`prepare_build` takes output/cache locks and captures article models, stylesheet
dependencies and assets. Its private stage sits beside the output directory;
callers do not provide a separate render target. Preparation does not publish the
site. `render_prepared` may run once per prepared build; it renders the captured
plan and fingerprints all staged file contents, directory paths and permission bits, including the output root. Source edits
after capture apply to the next build. The prepared context owns locks, route
storage and temporary resources; staged and validated handles expire when it
exits. `PreparedBuild.state` and `closed` are read-only views of its single
lifecycle state. Render on the thread that entered preparation. During rendering,
the state is `rendering` and both close and a second render reject. Calling `close()` retires handles and settles readers;
containing-context exit reclaims workspaces and locks. Settlement attempts
every open reader, then raises one failure directly or several as an
`ExceptionGroup`; publication stops before handoff. Keep the handle to retry
the readers that remain. Unknown close obligations stay attached to that owner.

Assets are copied safely into private inputs once during preparation. Rendering
renames that captured directory into staged output on the same filesystem;
the private-stage owner retains cleanup responsibility throughout the handoff.
No hardlinks or borrowed source files survive capture. Content and stylesheet
capture still use their existing snapshot boundaries.

`StagedBuild.routes` exposes a read-only `RouteReader` without storage mutation
or close methods. Read routes and close the build on the preparation thread.
Each iteration checks thread and lifetime before touching its native
reader. `open_artifact(relative)` admits a scoped `ArtifactReader` with
`read(size=-1)` and a read-only `closed` cutoff flag, without exporting descriptors.
Sizes are non-boolean integers: -1 or nonnegative. Reads are clamped to remaining
file bytes admitted on open, so huge integer sizes cannot allocate unbounded
buffers. Context exit and publication handoff settle retained artifact readers;
reads after cutoff fail before native access. Paths stay inside the stage;
absolute, dot-segment, backslash and drive-style paths are rejected.
`validate_generated` checks the stage fingerprint before verifying manifest
targets. With the default empty validator tuple, that single fingerprint check
suffices. When given validators or a custom iterable, it also checks the
fingerprint after consuming them and before accepting the stage. A validator
returns an iterable of `Diagnostic` values or `None`. Exceptions from the callback
or from consuming its iterator propagate unchanged. Severity `error` rejects
the build. On rejection, `BuildError.diagnostics` contains every returned error
and warning in validator order, including paths. Successful reports retain warnings. Exceptions and staged mutations also prevent publication.
Every revalidation retires earlier validation handles before checking artifacts
or invoking callbacks. Rejection leaves the generation rendered and requires a
fresh successful validation. Earlier handles stay invalid after a later success;
use the newly returned handle to publish.

Validators are trusted, read-only caller code. The engine does not sandbox them
or implement HTML/link/fragment/canonical/search checks for every theme. Provide
those checks through validators before publishing. `check_build` renders,
validates and discards its stage, leaving published output, cache and ownership
bytes unchanged. Lock files may remain after release. A changed staging-directory
identity is preserved for inspection instead of recursively deleting its replacement.

## Transformation boundary

Sites select built-in engines by name in the `engines` configuration block.
Each section accepts `lxml` or `saxonc`. Search and sitemap also accept
`native`. For an extra page, set `ExtraPage.engine` to `lxml` or `saxonc`.

Inside Articulous, `transform_contracts.TransformEngine` defines how the
pipeline calls an XSLT adapter. It accepts a path or XML bytes and read-only
string parameters, and returns `None` when the transform completes.

Concrete adapters use the shared `engines.XsltEngine` implementation. Their public
preparation/render boundary reports `TransformFailure(operation, detail,
returncode=None)` rather than requiring callers to catch lxml/subprocess types;
original exceptions remain chained for adapter diagnostics. Invalid parameter
types and capture states reject explicitly. Parameter names must be lexical XML
QNames, such as `title` or `theme:title`. Bind a parameter prefix on the stylesheet root. Inputs and parameter mappings are
stable caller borrows until synchronous return or failure. Keep the opaque string
returned by `prepare_stylesheet` and pass that object to the same engine for
each planned transform. The token owns the captured stylesheet graph. Task
queues hold tokens until close, and persistent caches store only digest text.
Passing plain digest text requires matching files on disk. Each lxml worker
keeps up to eight recently used compiled stylesheets per engine. Eviction
allows recompilation from a live token even after source edits. Existing
atomic-output scopes preserve prior output on failure.

The Linux Saxon adapter copies XML and stylesheet inputs into private directories
before starting native work. For path inputs it records the original effective
document base as `xml:base`; byte inputs retain the existing explicit-base policy.
The source copy may therefore contain this XML metadata attribute. The engine
cache identity includes the owned-input transport revision.

`backends.saxon.run_transform_command` owns native descriptor admission and
process supervision. Shared `browser_process.observe_session` consumes the
independent `ProcessSession` interface without descriptor arguments. Saxon enables
`SessionOptions.seal_on_exit`: observing the leader's exit stops remaining group
members, establishes quiescence, drains diagnostics and releases the PID lease
before atomic output installation. Sealing spends the caller's communication
budget and resumes on the next call; a group still running one second after the
first stop signal raises `TimeoutError`. Only a completed fence releases the
lease. Native stdout/stderr remain visible after supervised execution settles.
Commands that leave the admitted session/group are outside this
containment contract.

Uncertain native settlement raises the independent
`process_contracts.NativeCleanupError`, preserving its recovery token. Private
input directories transfer to the retained reservation instead of being deleted;
the previous output remains unchanged. Failed handoff storage preserves those
directories and adds manual-recovery paths to the same exception. Recover known
reservations before releasing their copies; unacknowledged paths or missing
identity evidence require manual inspection. See
[native supervision and recovery](#optional-native-test-supervision).

## Native publication boundary

`publication_contracts.PublicationCapabilities` and `lock_contracts` contain
independent data/interfaces. Importing capability, composition, catalogue and
resource-lock contracts does not load CLI or native locking. The checkout
launcher invokes `articulous.cli.main` directly; package initialization has no
eager CLI re-export.

`publication.lock_site(cli, config, root)` takes the same normalized output and
cache locks as whole-site and incremental builders. Use it while copying a
published generation for deployment or live comparison. It does not render,
publish or silently recover a pending transaction. `ownership.validate_owned_output`
is the shared read-only ownership check used by the publisher and release
adapters; a site's report file is not ownership proof. `resource_locks.resource_lock`
provides independent state-file exclusion, using the same native file-lock
primitive through a lazy backend. Its path names the lock file, whose parent
may be created; the persistent lock inode remains after release. Body exceptions
are not misreported as contention. Callers must exclude other writers that can
replace those lock paths. POSIX lock availability and Linux validation remain
separate from the Linux-only publication capability.

[`articulous.publication`](../articulous/publication.py) provides shared
orchestration through the independent `publication_contracts.PublicationBackend`
protocol: `capabilities`, `locked`, `recover` and `publish`. The contract module
imports no build, storage or native adapter implementation. `publish` accepts a
`PublicationInput`: staged root, destination, cache path, serialized cache text,
read-only output ownership entries and a `verify()` callback. The boundary adapter
also supplies immutable route values through read-only `output_routes`; the
Linux publication operation opts into pre-serialized state files. The adapter
streams the route catalog into private cache and ownership files. It encodes
route fields directly from catalog columns in key order. It hashes the
exact UTF-8 bytes and verifies both digests during installation. The preparation
context removes these files after publication or failure. Reading an existing
cache for retention still requires memory proportional to that cache. Ordinary
custom publish operations continue to receive the string and read-only mappings
in `PublicationInput`, including overrides of the Linux implementation. Native
backends borrow the serialized data and verification callback. Native operations live in
[`backends/posix.py`](../articulous/backends/posix.py) and the existing
[`filesystem.py`](../articulous/filesystem.py) adapter primitives. Configuration,
route serialization, models and validation hooks remain shared.

The preparation context owns the staged tree and validation capability.
Publish and exit the context on its preparation thread. A publication attempt
on a different thread fails before backend recovery or handoff. This keeps
the stage and site locks live until synchronous publication settles. The
adapter reserves the validated generation before backend recovery or handoff.
A second publication attempt using the same build is rejected during that
reservation. The backend borrows the staged tree and verification callback for
the synchronous publication call under the retained site locks. It verifies
immediately before native handoff and settles native work before returning or
raising. The callback expires when the backend returns or raises.
Serialized metadata is an immutable call-scoped snapshot bounded by the admitted
cache and output inventory. Success advances the authoritative build lifecycle to
published; failure preserves its existing rollback/recovery ownership. A saved
validation callback rejects use after lifecycle cutoff. These portable contracts
do not establish Windows or macOS native publication support.

Use `build_site` for the complete lifecycle, including recovery under locks
before preparation:

```python
from articulous.backends import publication_capabilities
from articulous.publication import build_site

print(publication_capabilities())
report = build_site(
    cli, config, root, extra_pages=[about], validators=[validate_about],
)
```

For explicit lifecycle control, select one backend and retain it throughout:

```python
from articulous.backends import get_publication_backend
from articulous.publication import publish_validated

backend = get_publication_backend()
with prepare_build(cli, config, root, extra_pages=[about], backend=backend) as prepared:
    checked = validate_generated(render_prepared(prepared), validators=[validate_about])
    publish_validated(checked, backend=backend)
```

Only Linux has an implemented, natively exercised publisher. Windows remains
unsupported; macOS native validation is unavailable, so its publisher is also
reported unavailable. Interface readiness does not establish native support.

| Capability | Linux publisher |
| --- | --- |
| Isolated staging and pre-publication validation | Supported |
| Exception rollback | Restores previous output, cache and ownership; failed rollback retains recovery data |
| Journal recovery after process interruption | Supported from publication journal creation onward |
| Atomic whole-site visibility | Unsupported: moving the old tree aside leaves a gap before installing the new tree |
| Power-loss durability | Unsupported: no durability claim for sudden power/storage failure |

`require_atomic=True` or `require_durable=True` rejects this backend before
staging in `build_site`; `publish_validated` also checks requested capabilities.
Every entry point, including direct `prepare_build`, rejects a backend that
lacks availability, staging, rollback or journal recovery before calling it.
There is no silent fallback to weaker guarantees. Cache and output locks reject
concurrent cooperating builds, including builds sharing only one of those resources.

The publisher rejects unowned files and unexpected path types in an existing
output tree. The Linux backend requires the staged root's parent to be a private
`.articulous-stage-*` directory beside the destination. It validates the journal
record before creating the transaction. Cleanup removes this private directory.
The entire `assets/` subtree remains mirror-owned. Symlink targets,
changed directory identities and unsafe state files stop publication or recovery.
Output, fingerprint cache and ownership state are committed as one recoverable
generation. This does not make readers observe all three atomically, and callers
must keep other writers from modifying the output while a build is running.

The journal lives beside output at `.<output-name>.articulous-transaction/`.
The sibling directory with suffix `-retired` holds the final journal during
cleanup. If that name exceeds the filesystem limit, the backend uses
`.<output-name>.articulous-retired/` so existing long names can still recover.
Admission checks the ownership, backup and journal paths before publication.
The backend removes backups before retiring the journal, records a
completed rollback before discarding its backups, and retries interrupted
directory removal during recovery. Incremental builds refuse to run while the
active whole-site transaction exists.
Shared path admission reserves both trees against configuration, source, cache,
log, lock and ownership paths. It checks both lexical and resolved aliases;
native lock/recovery/publication entry points also reject overlapping cache
paths before effects. Nearby filenames with a different path component remain
valid. The reservation prevents a cache write from replacing the journal
directory or rollback from treating that directory as a cache file.
Version 2 journals keep cache and ownership backups in private files. Phase
records carry the backup identities and digests. Recovery checks both before
using a backup. If a process stops while capturing these backups, recovery
keeps the live generation and removes the abandoned stage. Recovery rejects
unsupported journal versions and leaves their files available for manual recovery.
If another output updated the shared cache while recovery was pending, it restores only the
recovering output's cache record and preserves the other records.
Before the `committed` marker, recovery restores the previous generation (or
absence for an initial build); after it, recovery keeps the new generation and
finishes cleanup. Rename/state failures attempt rollback immediately. Failed
rollback retains backups and reports the journal location. A post-commit cleanup
failure logs `Publication committed; cleanup pending` with the affected path
and leaves publication successful. When native stage cleanup fails, the
committed journal retains the stage location for recovery.

Explicit recovery requires absolute paths for the destination and configured
cache. It rejects symlinks in the destination path before acquiring locks and
resolves a symlinked cache filename the same way as a build.

```python
from articulous.publication import recover_publication

recover_publication(
    root / config["paths"]["output_dir"],
    root / Path(config["build"]["cache_file"]).name,
)
```

Pass the configured cache filename to `recover_publication` for either cache
layout. For a partitioned cache, the publication adapter gives custom backends
the active cache file as `PublicationInput.cache_path`. The associated
`cache_text` keeps the same JSON envelope and contains the active output's
fingerprints. The separate immutable mappings `output_owners` and `output_routes`
supply path ownership and route metadata. A backend sharing incremental ownership state persists the supplied
`generation` and `translations` with the output owners and routes. Backends
use the paths they receive for locking, publication and recovery.
Custom backends sharing the partitioned store coordinate cache and output
locks with the incremental builder. Retention attempts each inactive cache
lock without waiting and leaves busy entries for a later build.

`build_site` performs this recovery automatically. Recover before resuming the
incremental CLI after interrupted whole-site publication; `run_build` retains its
own per-file ownership recovery and does not consume the directory journal.
Malformed journals or changed identities are preserved and require inspection;
do not delete the transaction backup to force a retry. A process killed before
journal creation may leave an unused private stage, but has not begun replacing
the published generation.

## Morpha integration decision

Morpha retains its content, localization choices, templates, concrete output
validators and hosting policy. Engine canonical roots, extra pages, route discovery,
validation hooks and local publication are available for an explicit migration.

Owner decision (2026-10-19): preserve Morpha's current portal-owned language
roots, numbered page-one redirect pages and `_redirects` rules during engine
integration. Register the roots as extra pages and the rule file as an auxiliary
artifact; keep the existing root/redirect/pagination regressions. Engine-owned
canonical roots remain an available opt-in capability for other callers. This
specific retained portal contract is the owner's explicit exception to its
general no-compatibility policy, not authorization for additional aliases.
Preserve the custom-404 directive and the separate live-hosting restrictions;
local rendering does not establish actual HTTP behavior.

## Verification

### Image maintenance

`articulous.image_optimization.optimize` is a separate, explicit maintenance
iterator. Supply an `image_contracts.ImageBackend`, roots, format choices and
size/quality thresholds. `backends.imagemagick.ImageMagick` adapts installed
`identify` and `convert`. PNG optimization also requires `optipng`. The adapter
treats source and target names literally, including names containing percent
signs, brackets, wildcard characters or leading hyphens. Each ImageMagick
command inherits a descriptor for a private directory holding fixed-name
aliases. Its process session settles before the directory is released. The
iterator owns one private scratch workspace until exhaustion/close. Consumers that can
stop early must close it, including on cancellation. Each conversion settles
before its result is yielded; apply mode atomically replaces a source only if
the result is smaller and its captured file identity, mutation metadata and content
still match. `ImageGeneration` retains device/inode, mode, link count, ownership,
size and nanosecond modification/change times. Read-access time is excluded:
ordinary fingerprint reads may update it without changing the source. Changed,
deleted, replaced and symlink sources are rejected. The final check and
replacement hold the persistent sibling lock returned by
`articulous.image_optimization.image_lock_path(source)`. Cooperating writers
must hold that lock for their edits using
`articulous.resource_locks.resource_lock(image_lock_path(source))` and leave
its inode in place. Callers must exclude uncooperative writers
and directory replacement during this handoff: content checks alone cannot
provide filesystem isolation. Conversion/replacement failure leaves owner edits
intact. The lock descriptor and replacement staging directory settle before yield;
the persistent lock file is retained for subsequent acquisitions. Asset mirroring
excludes these lock files and removes copies left by earlier builds.
The source batch and largest selected image bound storage; caller owns admission
and returned `ImageResult` records. Native PNG dimensions and EXIF-oriented JPEG
rotation/format/metadata stripping are tested on Linux; other native platforms
have no validation claim. Missing executables remain visibly unavailable.

### Local size metrics

`articulous.output_metrics.scan(output, regions=(("header", "//header"),))`
returns an `OutputMetrics` mapping suitable for JSON serialization. The report
functions `overall`, `repeated_markup`, `class_weight` and `one_page` accept
caller-selected data/regions; site selectors and styling advice stay outside
the engine. Each HTML file is read/parsed once per scan. DOMs and page bytes
are released between files; retained size rows scale with page count and
counters with distinct extensions, sections, regions and class strings.
Rankings preserve first-seen ties. The scan visits each directory's files in
name order before visiting its subdirectories in name order. Within a page
the caller's selector order and the document order determine ties.
Callers own the returned mutable metrics. Files containing only comments, a
doctype or processing instructions contribute raw and estimated gzip bytes and
have no regions or classes. Empty trees and empty HTML are valid. Each region XPath must select
a list of elements. Selectors sharing a label add their byte counts under one
region and count a matching page once. Invalid expressions and results such as counts, attributes
and text nodes fail without modifying artifacts. Gzip values are
local estimates, not measurements of HTTP encoding or transfers.

### Source editing

Source maintenance uses `articulous.source_files.replace_file(path, writer)`
and `articulous.source_transactions.source_transaction(root)`, independently
of generated-output publication. A transaction exposes `capture(relative)`,
`write(relative, bytes, force=False)` and its staged `stage` path. Normal context exit publishes once. An explicit
`publish()` ends staging immediately, including on failure. After publication or
context exit the transaction rejects further writes and publication. Before writing
a file directly under `stage`, call `capture(relative)` to record the original
destination. An uncaptured staged file rejects the whole batch. Supply
`final_paths=("manifest.json",)` when a caller's metadata must publish last;
the engine has no knowledge of an import manifest's schema or location.
`prefix` optionally selects the caller's temporary-directory label.

Single-file replacements stage beside their target on the same filesystem.
Directories beginning with `.articulous-source-stage-` are reserved for these
workspaces and excluded from article discovery, asset mirroring, taxonomy edits
and image candidate selection.

The context owns its private workspace and every staged file/backup until
commit or rollback settles. File streams close before replacement. Each
destination is checked against its captured hash before publication; paths
escaping the source root and symlink destinations are rejected. Existing
permissions survive replacement. Callers must exclude other writers that can
replace source directory identities during these operations; content checks
are not a native filesystem isolation mechanism. No process-crash or power-loss
atomicity is claimed for source edits.

Workspace identity is checked before publication and recursive cleanup.
Rollback checks the installed file's device/inode, permissions and content before
restoring or removing it. Conflicting edits, replacements and deletions remain
untouched; failed rollback retains its backups and names the workspace for caller-owned
recovery. Checks and replacements still require the caller to exclude concurrent
mutation during the individual filesystem operation; they provide no atomic compare-and-swap.
A cleanup failure reports the retained path without reversing a
successful commit or masking the original error. Unknown replacement
workspaces are preserved. Storage is proportional to the selected source
batch and its previous contents; callers admit/fund that batch before editing.
Keep immutable historical sources and project-specific overwrite rules in
the calling importer. `tests/test_source_editing.py` retains boundary,
partial-failure, replacement-identity and recovery controls alongside the
callers' import/translation/taxonomy regressions.

Permanent regression coverage lives in `test_index_roots.py`,
`test_composition.py`, `test_prepared_build.py` and `test_publication.py`, alongside
the existing routing, sitemap, ownership, asset, lock and output-safety suites.
Coverage includes invalid/boundary inputs, cached/retained route discovery,
native/XSLT sitemap inclusion, source snapshots, validator failure/mutation,
output/cache contention, unsafe replacements, rollback failure and real process
termination at the prepared, old-moved, installed and committed journal phases.

Follow the [local and CI verification commands](development.md#run-the-checks)
for default Ruff, Pyright, line and branch coverage reports, the 80% per-function
line threshold, and the aggregate and standalone XSLT complexity checks.
Every new or changed function must score at most 9. Ruff C901 provides
supplementary Python feedback. Real SaxonC tests require `ARTICULOUS_SAXONC_HOME`.
This evidence covers local Linux behavior, not Windows/macOS acceptance or
power-loss durability.

Morpha compatibility checks can be reproduced from its checkout with
`PYTHONPATH=.:tests .venv/bin/python -m unittest -q test_index_routes test_sitemap_listings test_validation test_tag_index test_not_found test_engine_contract`.
Those checks preserve existing portal behavior until its migration decision.

## Optional local preview

`python -m articulous.preview OUTPUT --port 0 --not-found /404.html` serves
loopback only. Supply repeatable `--internal` names for site hosting artifacts.
Preview uses the same path decoder as site validation. Malformed percent
escapes and invalid UTF-8 return 404. Encode a literal percent sign as `%25`.
Dotfiles, traversal, escaped symlinks and directory listings are refused; GET
and HEAD use the configured rendered 404, with a plain response when absent.
The custom response uses `text/html` and leaves the encoding to the document.
The built-in plain text response uses UTF-8.
Hidden/internal exclusions apply to both requested and resolved paths, including
directory indexes and the configured 404. Protected fallbacks use the plain 404;
symlinks to ordinary public files within the root remain supported.
Preview sends `no-store`; it defines no production hosting cache policy.

The server owns each admitted socket by object identity, cuts admission on
close, shuts down those sockets under the same lock used for worker release,
and joins non-daemon workers before returning. With `--open`, the serving loop
starts the browser launcher once as an owned worker so it can receive the first
response. Shutdown waits for the launcher to return. Read timeouts bound idle request
protocols; there is no aggregate session runtime cap. The caller must stop any
separate serving loop before closing the server. Root files are borrowed for the
server lifetime; preview is for trusted generated trees, not hostile concurrent
filesystem mutation. Native socket settlement is tested on Linux.

## Opt-in publication validation

`validation_contracts.ValidationPlan` supplies explicit output-page canonical
URLs, searchable URLs, sitemap URLs, JSON/XML locations and site-relative
redirects. `site_validation.validate_site` checks the staged tree before
publication and returns scalar counts. It follows same-origin links inside the
configured publication prefix, decodes paths/fragments, follows redirect
fragments, ignores inert templates and remote/outside-prefix URLs, and reads
sitemap indexes without revisiting a shard. No language or theme paths are
assumed. Sitemap XML disables entity resolution and networking.
Both validation switches require a Python boolean. Constructing a plan with
an integer, string or `None` for either switch raises `ValueError`.
Set `require_search_client_rows=True` to check the packaged SearchClient's
required text fields, optional tags, and HTTP(S) destinations. Relative hrefs
use the publication base. Root-relative and empty deployment bases use an
HTTPS origin for this check. The validator checks schemes and authority
structure. Internationalized host labels use nontransitional UTS #46 mapping
and checks for leading combining marks, joiner context and bidirectional
text, including Punycode labels. HTTP hosts can contain underscores, so
validation leaves DNS-specific spelling and length rules disabled.
URL parsers differ on mixed-direction labels. For example, Node 24 accepts
the letter x followed by Hebrew aleph. Chromium 159 rejects the Unicode
spelling but accepts `xn--x-0hc`. Strict validation rejects both spellings
because the decoded label violates the bidirectional text rule.
Search URL membership uses the strings stored in the index. Custom indexes can
use URL-only rows.
Set `require_canonicals=False` for relative-only output that omits canonical links.
HTML pages missing from `page_urls` fail validation under either setting.
Redirect sources and intermediate hops need no generated stub files; only the
terminal local target must exist. Validation also checks redirect chains that no
HTML page links to, including their terminal fragments and any cycles.
Rules match the requested URL path at each hop, so `/from`, `/from/` and
`/from/index.html` can have distinct destinations. At the deployment root
both spellings of the prefix (for example `/blog` and `/blog/`) identify
the site root. Both use the `/` redirect when present and otherwise resolve
to the root index. Redirect sources are site-relative paths starting with
one slash. Destinations follow the same rule and may include a query or fragment.
HTML references use the first non-template `base` element with an `href`, resolved
against the document URL. The base itself is not a resource to fetch; later bases
are ignored. Absent, unparseable, `data:` and `javascript:` bases use the document
URL. Base metadata is retained as a plain string, without retaining the DOM.
Absolute HTTP(S), root-relative and empty deployment bases all admit their local
links for checking. For originless bases, URLs with an explicit scheme or host
remain unowned. Each redirect carries the effective URL forward: a target
fragment replaces the incoming fragment, an absent fragment inherits it, and an
explicit empty fragment clears it. Anchors are checked against the final HTML
target, including percent-decoded fragments and text-fragment handling.

HTML reference extraction uses UTF-8 for valid UTF-8 bytes without a usable encoding declaration.
A declared charset the native parser does not support counts as no declaration.
Byte-order marks and supported legacy encodings retain the native parser's interpretation.
For direct parsing, pass `html_documents.HTMLParsers(remove_comments=True)`
as the second argument to `parse_html` to apply the same options to native
and UTF-8 parsing. The pair owns the encoding choice. Reuse it within one thread.
Supply an optional HTML error callback for a stricter parser. Morpha supplies
its HTML5 parser and retains its interface and mirror audits. Its standalone
link auditor uses Articulous to read page references, resolve document bases
and check links. Morpha reads its own redirect file and reports protocol-relative
host typos.
Validation borrows a stable staged tree and caller-owned expectation mappings
for one synchronous call. `read_pages` consumes `planned_paths` once. Planned
aliases keep their logical paths and share the parsed references of their target.
The parallelism threshold counts distinct physical HTML inputs after grouping
aliases. At 64 or more physical inputs and two or more available CPUs,
Articulous parses pages on two threads. Each batch contains
up to 16 pages and 1 MiB of source, with a larger individual page in its own
batch. At most three batches are submitted at a time. For each physical input with
available source bytes, the optional error callback runs once on the caller
thread, in order of the first filename in each group. The workers join before
return or exception. Link, search and sitemap checks run on the caller thread.
Compact records own plain strings, never parser DOM
references. File parsers close their inputs before return; retained state is
bounded by the admitted publication's pages, references, routes and sitemap
entries. Diagnostics retain all findings.

## Optional taxonomy authoring

`taxonomy_policy.TagPolicy.from_mapping` validates caller-owned removed/merged
rule data, rejects overlapping rules, merge chains and cycles, and reports the
required source correction. It never rewrites a generated route. Morpha's loader
selects `data/tag-policy.json`; exact owner vocabulary remains in that repository.
`taxonomy_completeness` offers opt-in literal/translation-group completeness
checks over immutable `TagSummary` records. Hyphens and whitespace are
interchangeable within phrases such as `command-line`. A tag made entirely of
hyphens and whitespace requires its exact trimmed spelling as a standalone
token, so `---` matches neither spaces nor `----`. Explicitly assigned tags
remain required throughout their translation group.

`taxonomy_reports` shares normalization, candidate/group matching and full
duplicate totals with a bounded sample (default 20, configurable); it does not
select vocabulary or print editorial advice. `taxonomy_editing.apply_map` takes
a `TaxonomyLayout` and optional `ProvenanceLayout` with caller-defined source
reference and fingerprint projection. The XML adapter matches trimmed scalar
tag text, including text split by comments. It renames tags in place, keeps the
first occurrence after a merge and preserves surrounding text when dropping a
tag. It stages all edits in one source transaction. Only provenance already
current before the edit can advance;
stale/missing hashes stay stale. Morpha supplies its language/file schema and
16-character digest projection. XML entity resolution and network access are
disabled.

The synchronous edit owns parsed documents and its transaction workspace until
publication/rollback settles; no DOM or workspace escapes. Inputs and callbacks
are borrowed for that call. Storage scales with the admitted XML corpus; output
report sampling does not cap findings. Source-edit and partial-failure tests
retain the existing identity-bound transaction cleanup guarantees.

## Protected-markup authoring

`markup_contracts.MarkupPolicy` defines opaque/inline/block/void tags and
translatable attributes independently of the lxml codec. Policy tags use
lowercase local names, optionally qualified as `{namespace}name`. Element local
names match without regard to case; namespace URIs match exactly.

`markup.encode_block`,
`decode_block`, `block_units` and `loose_text_nodes` share protected markup
handling. `encode_block` raises `ValueError` for an opaque root. Opaque children
remain protected by atomic placeholders. Signature comparison accepts an explicit
link-rewrite callback. The caller supplies language and route rules. Morpha adds its `site-value` and
`projects-list` widgets and provides its own language-link projection.

An `Encoded` object owns placeholder text/snapshot bytes and borrows the original
tree through its root/slots. Decode requires that exact, unchanged root and
consumes the borrow on success, rejection or exception. `close()` explicitly
settles an unused borrow. Source prose in a block or paired slot must remain
nonblank in that unit. Translated prose can move between leading text and
child tails within the unit. Candidate reconstruction happens on a detached tree;
rejection preserves original node identities as well as bytes. On success the
root remains, while its children are replaced by the validated candidate. No
slot may be reused after consumption. Callers retain selected block/loose-node
views only while their containing document remains owned and unchanged.
Storage is bounded by the admitted document and translated unit. These structural
checks establish no semantic translation accuracy.

## Optional translation jobs

`translation_contracts` defines provider/cache/job contracts and XML layout
configuration without HTTP, SQLite or portal types. `translation_client.Translator`
borrows a provider, cache and prompt/normalization/log callbacks for sequential
requests. One effective prompt snapshot participates in both cache identity and
the provider request. Identity includes provider/model/generation settings,
languages, input and markup mode; timeout/retry budgets do not change meaning.
Invalid cache values are evicted and invalid provider output remains retryable.
`backends.translation_http.HttpProvider` is explicitly invoked; it starts no
model server and closes HTTP responses on success, schema failure, interrupted
reads and rejected HTTP status. Status failures preserve the original
`urllib.error.HTTPError` diagnostics with the response closed. If response close
itself fails, the exception chain retains the response-owning error for explicit
cleanup retry. `TranslationProvider.model` is a read-only contract property;
providers may expose immutable model identity. The HTTP provider appends
`/v1/chat/completions` to the endpoint path after trimming trailing slashes.
Requests and cache identities preserve query parameters and omit fragments.

`tests/test_translation_http.py` uses a controlled loopback provider to verify
real request encoding, Unicode responses, malformed bodies, status failures,
disconnects, deadlines, retries, cancellation and socket settlement. Failed units
retain source text and add no successful cache entry; incomplete drafts carry no
clean provenance.
The [HTTP acceptance record](../reviews/http/README.md) states the regression,
fault-control and lifetime scope; no remote provider is needed.

`translation_cache.open_cache` owns the SQLite connection through all exits.
It buffers at most 64 distinct keys, with immediate visibility to the borrower.
Each full batch commits atomically. Exit flushes the remaining writes and
evictions even on caller failure or cancellation. A failed flush raises and
rolls back its batch. No SQLite write transaction spans provider calls.
It returns provider text exactly as stored, including unpaired surrogates that
the caller's normalization removes.
`translation_jobs` shares bounded file-budget selection, provenance-chain
confinement, handwritten/current-target filtering and queued target-change
fences. Create `original_resolver(root, read_origin)` once per stable discovery
pass and supply the returned callable to `select_original`. It remembers both
terminal sources and unresolved chains. Discard it before changing the tree.
`file_budget(jobs, limit)` takes up to the requested number of jobs from an
iterable and returns a list. A positive limit leaves the rest of an iterator
untouched. Zero and `None` consume the entire iterable.
`run_jobs(jobs, execute)` accepts a finite iterable, including a generator.
It snapshots the job order once before checking destinations and recording
target fingerprints. Each target is checked again immediately before execution.
A job cannot use another queued target as its source. The caller chooses corpus, languages, source preference, paths, current
checks and execution callback; dry-run stays outside cache/provider acquisition.
`translation_xml.mirror_xml` translates caller-configured XML fields and markup,
checks captured source/target state again before atomic replacement, and stamps
a clean digest only when no unit failed. Element-based prose, language and
provenance fields accept scalar text and comments. Translation discards the
inherited hash field. Other field updates preserve comments and replace the
complete field text. Blocks containing only protected markup and whitespace bypass the provider.
Configured attributes are translated independently. Loose body prose
includes descendant tails and ends at the configured body's closing tag.
Morpha owns its prompts, language names,
article/page layouts, provenance reader, link rewrite and all-language policy.

Jobs own temporary parsed trees and snapshots for one synchronous execution;
encoded borrows are closed even on provider exceptions. File replacement owns
its private workspace until publication or rollback settles. Provider responses
and caches have separate owners; completing a job does not close a borrowed
client/cache. Retry counts, HTTP deadlines and admitted corpus/response sizes
remain caller contracts. No model download, startup or remote request is implicit
in discovery, preview or import. Structural success is not semantic acceptance;
Morpha REV-139/HOST-017 remain separate owner work.

## Optional content and code resources

`theme_resources.code_resources()` returns immutable path/byte records from
installed package data. The caller exports them into its private source stage;
Morpha rejects any source file shadowing these shared paths. The bundle contains
the sanitizer/code XSL, pinned Prism dependency bytes, maintained copy plugin and
code adapter. Wheel import was verified locally without installing/downloading
packages. Provenance, upstream hashes and the maintained patch live under
`theme_assets/third_party/prism`; declarations live under `theme_assets/contracts`.
The unchanged-upstream coverage exemption remains exact-hash only.

Include `xsl/components/articulous/content.xsl`; call `render-code-block` with
copy/success/error labels and `render-paragraph` with the desired wrapper class.
Sanitization and exact code/leading-line handling are shared. Site-specific image,
table, embed, widget and localization policies remain in the site's stylesheet.
The JS adapter has no automatic DOM admission: call
`CodeBlocks.init(document, selector)` or mount individual code containers, then
dispose controllers before reusing those identities. If highlighting throws,
the failing mount retires its generated controls and restores the original
code markup before propagating the exception. If a batch fails, `init` also
disposes the controllers it already created, in reverse order.
A `language-*` class selects
a registered Prism grammar, including the aliases `cmd`, `vb`, `xml` and `js`.
Without that prefix, the adapter uses the first class naming a registered grammar
or alias. Both forms look up the lowercase language name, as Prism does.
Register custom grammars under a lowercase key. Unknown names and registry
helpers render as plain text. The plugin
captures the text on click and checks that the controller is still active
before writing it. The controller fences late results, timers and listeners.
A write that settles while its block is detached re-enables the button without
changing its label, so a reinserted block can copy again. A pending reset still
clears the success or failure label while the entire wrapper is detached if
the same controller owns the control. Prism remains optional theme
tooling; generator core adds no default JS dependency.

Repository acceptance runs `tests/test_code_browser.py` with
`tests/tooling/code-browser.mjs` and `code-block-page.js`. Native Chromium
scenarios cover invalid/detached admission, exact text and markup, language
normalization, labels, success/rejection, disposal, failed mounts, remounts,
wrapper ownership and stale callbacks.
V8 counters independently checked against parsed source inventory require >=80%
executable lines for every maintained function. The recorded Linux Chromium
149.0.7827.55 run measured all 25 functions and both module bodies at 100%; see
`reviews/browser/README.md` for source hashes, reproduction and limits. Clipboard
promises are controlled by the fixture; this is no claim of OS clipboard or
browser permission acceptance. No upstream hash exemption is expanded.

Resource reads close each package input before return; records own immutable
bytes bounded by the fixed package inventory. Exported stage files live under
the caller's private-stage owner and are released with it.

## Optional native test supervision

`browser_process.run_browser` preserves explicit protocol deadlines;
`run_browser_suite` observes settled-stage checkpoints without a total runtime
kill cap. `run_owned` adds native exit-status checking for local tools, including
the ImageMagick adapter. `python -m articulous.browser_process COMMAND ...` runs
a checkpointed command. The Linux backend owns each Popen child, captured pipes,
selector, private scratch and materialized JS helpers. It borrows stdin.

`process_contracts.SessionOptions` independently defines helper admission and
checkpoint snapshot policy, plus optional group sealing on leader exit.
Saxon selects sealing explicitly; browser entry points retain their existing
caller-owned lifecycle and admit the fixed helper
inventory by default. ImageMagick commands pass `tooling=False` through
`run_owned`, avoiding helper reads/writes and removing inherited helper URLs.
Admitted helpers still use session-owned captured bytes and the same cleanup
fence; converter targets retain their existing borrowed-workspace ownership.

Checkpointed suites copy only new complete stderr lines into timeout records;
they do not snapshot stdout at checkpoints. Two session-owned cursors scan each
new stderr byte once and commit only after snapshot allocation succeeds.
Temporary buffer views are released on success and failure. Partial lines stay
in the authoritative buffer until complete, and completion returns full stdout
and stderr. Fixed-deadline sessions retain accumulated timeout diagnostics.
The containing session owns diagnostic buffers until released; callers fund
their admitted finite command output. Checkpointing imposes no new output or
runtime cap, and cancellation follows the same native fence and recovery path.
Every communication call reads ready output and checks completion at least once.
Completion found after the budget expires still raises the timeout but is kept,
so repeated short calls progress and the next call returns the output.

The child PID remains reserved through `waitid(WNOWAIT)` observations, group
quiescence, byte drainage and selector/pipe closure. Reaping releases that lease
last. UTF-8 decoding happens separately: malformed diagnostics cannot prevent
native cleanup. Signal/reuse operations never rely on a cached numeric PID after
reaping. Uncertain fences retain the lease and scratch in a recovery broker.
`NativeCleanupError.token` is an opaque identity; `recover_session(token)` claims
that exact reservation, restores it on incomplete recovery and removes it only
after settlement. Cleanup interruption restores that exact token and its remaining
workspace obligations for retry; identity checks prevent deleting replacements.
Tokens with equal PID/path fields do not alias. ImageMagick
transfers its borrowed image workspace and allocation identity to the same
reservation when native settlement is uncertain. Recovery releases that directory
only after the process fence. A failed transfer preserves and names the directory
for manual recovery; it never deletes a potentially live conversion target.

The isolated Node session receives helper URLs through environment variables.
`connectCDP` owns request timers/listeners and exposes `dispose`; the caller owns
the socket. `createProfile` records directory identity. `stopBrowser` closes
HTTP admission and deletes that profile only after native evidence and server
closure. Linux libc pidfds bind signals to process generations; the force fence
freezes the admission-closed cohort, collects forked members, kills through
pidfds and waits for their native exit notifications. The containing Node group
leader remains alive during this fence. Commands must remain inside their
owned session/group and callers must stop new admission before teardown.
Workloads that leave the admitted session/group are outside this
containment contract.
Linux/libc behavior is validated locally; Windows/macOS supervision is unsupported.

Native tests cover real Chromium, stubborn descendants, unrelated-process
isolation, converter cancellation, partial initialization, retained recovery,
malformed output and interruption around reaping. A five-state exhaustive model
checks one group/workspace with two captured pipes; a native trace is checked
against its independent ownership ordering. This finite model assumes trusted
containment and eventual fence/recovery evidence; it does not prove unrestricted
OS/kernel behavior. Leak freedom is conditional on eventual native exit, successful
resource close and a caller/operator that performs retained recovery.

A retained native session also owns a private `WORKSPACE.recovery.json` file
beside its scratch directory. The versioned record contains the Linux boot ID,
owner and native PID/start-time generations, and every acknowledged scratch or
borrowed directory allocation identity. Replacement is atomic; file and parent
directory are synced before successful handoff. Records are bounded to 1 MiB.
The journal stays outside the directories it protects and is removed last, after
all cleanup succeeds. Interrupted cleanup can retry already absent directories;
replacement identities, storage failures and unavailable native evidence retain
the reservation. Recovery serializes claims on the journal's exact file identity.
New sessions skip scratch names with existing journals, including after partial
cleanup. Journal updates must match the existing boot/process reservation and
cover its workspace obligations before replacing it.

After Python-owner loss, an operator can run:

```sh
python -m articulous.backends.processes /tmp/articulous-owned-EXAMPLE.recovery.json
```

This command refuses a live owner, a live native generation, a live contained
group or changed identities. It never signals a numeric PID. The operator must
first establish any required native stop fence with identity-bound tooling;
recovery observes quiescence before releasing directories. A changed boot ID
establishes that the earlier kernel's processes cannot still access them.

The owner-loss model exhausts eight states for one owner, one native group, one
scratch directory, one borrowed directory and one durable journal. It checks
retention while either actor is live and reachability of full cleanup after
owner loss and a native fence. Conditional eventual cleanup assumes operator
retry, eventual native exit, successful storage/close operations, readable and
complete same-namespace `/proc` evidence, unchanged allocation identities and
the existing admission-closed group containment contract. It does not cover
detached workloads, kernel failures or automated termination by an external
supervisor. Owner loss before a durable reservation is established, or during a
failed workspace handoff, still requires manual recovery. No unknown workspace
may be reused or deleted without exact identity and quiescence evidence.

When native work has settled, or never started, but its scratch or borrowed
directory cannot be removed, the command keeps its original outcome. Articulous
writes the same recovery file with no native process and prints the retry command
to stderr. That retry works while the owner is still running. A directory whose
identity changed is left alone and gets no record. If the record cannot be
written, the error names the directory for manual removal.

Native V8 counters gate every measured tooling function at >=80%, alongside the
repository code/clipboard browser gate and the search client's Node gate.
Sources are retained by native script identity
before context destruction; missing or changed sources/counters fail. Unit faulty
controls remain separate from production native measurements.

The coverage gate independently parses each source with installed Acorn 8.17.0
(ES2022 modules) and requires counters for every explicit function, method and
module body. Missing lazy/nested functions cannot disappear from acceptance.
Ranges must have finite integer counts, valid source boundaries and nested
containment; duplicate or unknown function boundaries fail. Module counters
cannot substitute for a function spanning the same source range. Native mapping
for implicit class-field initializers and static blocks is unsupported and fails
explicitly; no maintained measured module uses those scopes. ASTs and inventory
records are scoped to a report call and bounded by its admitted source/counters.
Only scalar coverage rows escape; the caller retains ownership of source data.
Configure `ARTICULOUS_ACORN` for an existing parser outside Node's lookup path;
the tooling performs no dependency download.

## Optional search client

`theme_resources.search_resources()` supplies `assets/js/search-client.js`.
Its `SearchClient` factory takes an explicit origin, loader, metadata preparation,
selection/matching policy and renderer callbacks. The controller validates and
prepares loaded index rows in batches of 200. Preparation yields through the injected scheduler with the controller’s
lifetime signal. Render waits use individual signals aborted by a superseding
query, reset or disposal, leaving shared index preparation intact. The controller owns
immutable prepared data and one retryable request/cache, and renders every
match in bounded batches (default 200, configurable). It assumes
no language segment, tag destination, search URL, card DOM or localized labels.
`prepare` must synchronously return a plain record: only its own enumerable
properties reach the entry. Class instances, arrays, promises and non-objects
fail with a `TypeError`, and the declarations reject them; describe metadata with
a type alias, because TypeScript does not match interfaces to the record boundary.
The controller snapshots and freezes plain metadata records and ordinary arrays
from any realm, including nested records and arrays of any depth. It preserves
shared and cyclic references. TypeScript exposes these snapshots as recursively
readonly for record aliases, arrays and nested data-only interfaces. TypeScript
cannot distinguish all classes from structurally identical plain records. Describe
plain objects with methods using record aliases. Interfaces with methods preserve
their original type, and class fields without methods can appear readonly through
the snapshot. URLs, dates, functions and class instances retain their caller-owned
identity at runtime. The controller
snapshots the selection array's membership and order before caching it.
`select` and `match` can return arrays or promises for arrays.
`match(entries, query, signal)` receives the complete selection once per query
so it can rank across all results. For expensive queries, yield between chunks
or use a worker and check `signal.throwIfAborted()` before resuming. A newer
query, reset or disposal aborts pending matching and releases the search wait.
The caller owns worker cleanup. Synchronous matching still runs to completion.
It also snapshots each match array before rendering starts, so a matcher may reuse
a scratch array; frozen match arrays with dense, defined data properties are rendered without a copy.
Array gaps and `undefined` entries are dropped without a warning from the loaded
index, the selection and the matches. `null` and malformed index rows still fail.
Slug normalization shares the engine contract. Declarations are packaged under
`theme_assets/contracts/search-client.d.ts`. Run `npm run check:types` after `npm ci` to compile the search and code-block
consumer fixtures in strict mode with the same TypeScript version as CI.

A nonempty search admits the first load synchronously, preserving Morpha's
existing request/reset contract. Exceptions from loading, matching or rendering
reach `renderer.failed` while the request is current. Reset advances a revision and retains reusable
validated data. Dispose advances the cutoff, aborts the loader/task signal, closes
owned MessageChannel ports and clears callback/data references. A selection that
settles after disposal is discarded without being read. Stale loads and
render batches cannot publish or invoke released render callbacks. Custom loaders
and schedulers must honor abort/eventual settlement; their external resources
remain caller-owned. Storage is bounded by the admitted index, matches and
in-flight renderer containers; there is no result cap. Morpha's static document
owns its controller until browser context destruction. Reusable consumers must
call `dispose` before releasing/reusing their render owner.

Morpha keeps language inference under its guarded article-route contract,
exact-tag-first/fallback matching, three-chip card presentation, selectors and
wording. Repository tests in `tests/test_search_resources.py` run neutral Node
consumers for complete results, malformed/retryable input, batching, callback
failures and reset/disposal interleavings, with native >=80% function counters
for the shared client. Native Chromium acceptance for Morpha's search UI is
outside this repository's suite; its browser gate covers the code adapter and
clipboard plugin.
