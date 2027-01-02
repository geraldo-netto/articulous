# Development and verification

[Documentation](../README.md#documentation)

Run these commands from the repository root with the intended Python
environment activated. Installation commands can use the network; offline checks
reuse tools that are already installed.

## Acceptance checks

The [review-fix verification record](../reviews/correctness/README.md) links the
recent correctness fixes to their permanent regressions and states the tested
resource-ownership limits.

The [composition and publication guide](generator-composition.md) documents
implemented route, page, validation and publication APIs and their regression
coverage. Remaining decisions and declined work are tracked in [TODO.md](../TODO.md).

The package is covered by a pytest suite with fixture‑based site builds,
unit tests, and section‑order fuzz tests. Rendered fixture feeds are checked
for required RSS channel metadata, namespaced sitemap structure with both
native and lxml backends, and links to generated HTML pages. The RSS fixture
uses the test site's English first index page as its channel website.
Pytest reports overall line and branch coverage without a minimum percentage.
The subsequent native per-function gate independently inventories source, rejects
stale or inconsistent counters, and requires at least 80% executable lines for
each function. Each file's executed and missing lines must partition its executable
lines and agree with its function and module-code counters. The pytest session records the SHA-256 of each maintained Python
source before collecting tests and binds those digests to its native JSON report.
Run pytest again after editing measured source. A missing inventory directory or
source digest fails validation. Empty protocol declarations must have genuinely empty native
regions; executable functions cannot substitute empty counters.
Native Python reports key functions by qualified name. The gate rejects repeated
names, including same-name property getters/setters and conditional redefinitions,
instead of attributing one callable's counters to another. Distinctly named
accessors composed with `property(getter, setter)` remain measurable.

Seeded fuzz tests mutate configuration types and URL syntax, duplicate XML
metadata, and out-of-range dates. Boundary probes cover numeric minima,
platform-sized integers, URL lengths, ports, sitemap resource budgets, and
the target filesystem's byte limits. Valid boundary cases prevent excessive
rejection; failing builds must preserve published outputs and cache state.
Seeds are fixed for reproducibility.

## Run the checks

The tests use lxml for XML validation; `xmllint` is not required. Native JavaScript
tests require Node 24 and an installed Chromium executable. The browser test uses
`ARTICULOUS_CHROMIUM`, or finds `chromium`/`google-chrome` on PATH; missing native
tools fail acceptance. In an activated virtual environment, install the test
extra and run:

```sh
python -m pip install -e ".[test]"
npm ci --ignore-scripts --no-audit --no-fund
npm run check:types
export ARTICULOUS_ACORN="$PWD/node_modules/acorn"
python -m pytest
python -m articulous.coverage_gate coverage.json --directory articulous
python -m articulous.complexity_gate check
python -m articulous.complexity_xslt check
ruff check --no-cache .
PYRIGHT_PYTHON_IGNORE_WARNINGS=1 pyright --pythonpath .venv/bin/python
```

CI runs only on manual dispatch. In GitHub Actions, select
**Test Articulous Generator** and choose **Run workflow**.

## Offline tools

For offline checks, reuse installed dependencies and skip installation commands.
The full Linux test suite needs the project's locked Python test dependencies,
Node with the locked Acorn parser, Chromium, ImageMagick `identify` and `convert`
with JPEG, PNG and WebP support, OptiPNG, and a system libxml2 exporting the XPath
debug dump function. Check native image and XPath tools before running pytest.

```sh
command -v identify convert optipng
python -m articulous.backends.xpath -- 'a[b and c]'
```

`PYRIGHT_PYTHON_IGNORE_WARNINGS=1` disables the Python launcher's registry query
for update warnings; use its already installed bundled engine. Do not request
`latest` or install missing tools on a metered connection without authorization.
The native JavaScript coverage gate uses the installed Acorn 8.17.0 parser.
Use the absolute package directory in `ARTICULOUS_ACORN`. Browser tests copy
tooling to a scratch directory where Node resolves packages relative to that
copy. Export the path from the repository root before starting pytest.
For a browser outside PATH, set `ARTICULOUS_CHROMIUM` to its absolute executable path.

`tests/test_code_browser.py` runs the maintained code adapter and copy plugin in
native Chromium against a loopback fixture. It checks DOM/controller lifetimes,
clipboard failures and stale callbacks, and requires >=80% native executable-line
coverage for every function. Called functions must carry V8 block coverage;
function-only counters are rejected, as is any measured script that differs from
the maintained file bytes. The live browser collector is the one exception: V8 can
return a called function of a document the page has left without its block ranges.
The collector ignores that record, and the function still needs detailed counters
from another capture. `collector(...).counters()` returns JSON values that
`mergeCounters(expectedFiles, runs)` combines into one report, so parallel browser
runs of the same files share the 80% requirement. Clipboard calls use controlled promises; the test
does not write to the system clipboard. See the [recorded browser evidence](../reviews/browser/README.md).
The test never downloads a browser; manual CI uses its runner's installed Chrome.

`package-lock.json` pins Acorn and TypeScript for manual CI runs.
The parser and test commands never install them automatically; CI's explicit
`npm ci --ignore-scripts --no-audit --no-fund` step requires network access unless
the dependencies are already cached. For an existing installation, point
`ARTICULOUS_ACORN` at its absolute Acorn 8.17.0 package directory.

## Installed distribution acceptance

`tests/test_distributions.py` builds a wheel and an sdist, rebuilds the wheel from
the sdist, and installs each wheel outside the checkout. It verifies the complete
package byte inventory, tooling/theme resources, declarations and provenance,
both console commands, and a multilingual fixture build through the console and
module entry points. A deliberately missing-resource control checks the oracle.

The test extra includes setuptools, wheel and pip. Builds use their installed
PEP 517 backend directly; installation uses `--no-index --no-deps` in disposable
virtual environments. The installed idna and lxml packages and their metadata are
copied into those environments, without downloading dependencies. Set
`ARTICULOUS_BUILD_PYTHON` to another installed interpreter with setuptools >=68,
wheel and pip >=24 when the test interpreter lacks those tools. For example:

```sh
ARTICULOUS_BUILD_PYTHON=/usr/bin/python3 python -m pytest --no-cov tests/test_distributions.py
```

Native commands use the owned-session runner without a total runtime cap.
Commands settle before their borrowed source, artifact or environment paths may
be released. Pytest owns the finite temporary source copies, distributions and
virtual environments through test/fixture retirement and its temporary-directory
retention policy. These Linux checks do not establish native Windows/macOS support.

## Locked dependencies and complexity

CI installs the versions in `uv.lock` with
`uv sync --locked --extra test --no-build --no-install-project` for each
Python version. To use those locked dependencies locally, run that
command with `--python 3.11` (or another CI version), then use the tools
in `.venv/bin/`. CI runs default Ruff, Pyright, pytest, the per-function coverage
gate and both complexity checks shown above. Every new or
changed function requires cyclomatic complexity <=9 without exemptions, measured
by SonarQube or an equivalent installed local analyzer. Record analyzer/version,
counting conventions, supported syntax and per-function results; validate analyzer
gaps rather than treating missing results as passes. Unsupported syntax fails
acceptance rather than receiving an estimated or missing score.
The [offline complexity workflow](../reviews/complexity/README.md) records calibrated
Lizard/ESLint and native XPath/XSLT measurements in one source-bound report.
For remeasurement, set `LIZARD_PYTHON` and `ESLINT` to your installed interpreter
and package paths and run the version checks in that workflow.
`python -m articulous.complexity_gate check` validates every language component
without downloads. The standalone XSLT check also verifies `xslt.json`.

For supplementary local Python feedback, run
`ruff check --no-cache --select C901 --config 'lint.mccabe.max-complexity = 9' articulous tests`.
CI relies on the calibrated measurements for the complexity limit.

## Native Saxon acceptance

A separate Linux integration job downloads the
[SaxonC-HE 12.10 executable](https://downloads.saxonica.com/SaxonC/HE/12/index.html),
verifies its pinned SHA-256 checksum, and runs all six sections with the real
backend. It also checks cache reuse, blocked file/HTTP reads and external
entities, disabled XInclude expansion and secondary writes, and preservation
of previous output when compilation or execution fails. The ordinary suite
keeps fast mocked subprocess tests and skips these integration checks unless
`ARTICULOUS_SAXONC_HOME` is set. A configured but unavailable executable fails
the integration checks rather than falling back to lxml.

To reproduce with the extracted Linux 12.10 archive:

```sh
saxonc_root=/path/to/SaxonCHE-linux-x86_64-12-10-1
ARTICULOUS_SAXONC_HOME="$saxonc_root/SaxonCHE" \
LD_LIBRARY_PATH="$saxonc_root/SaxonCCoreHE/lib:$saxonc_root/SaxonCHE/lib" \
.venv/bin/pytest --no-cov tests/test_saxonc_integration.py
```
