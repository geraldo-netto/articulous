# Offline complexity acceptance

CC-003 uses installed Lizard 1.23.0 for Python and cached ESLint 10.8.1
(`complexity`, classic variant) for JavaScript. No package installation, network
access or modification of the cached analyzers is required.

From the repository root, follow the [locked Acorn setup](../../docs/development.md#run-the-checks).
Set `LIZARD_PYTHON` to an interpreter containing Lizard and `ESLINT` to the
absolute ESLint package directory. The examples default to user-local installs.
Verify Lizard 1.23.0, ESLint v10.8.1 and Acorn 8.17.0 in both locations before measuring.

```sh
export ARTICULOUS_ACORN="$PWD/node_modules/acorn"
export LIZARD_PYTHON="${LIZARD_PYTHON:-$HOME/.local/share/articulous-tools/lizard/bin/python}"
export ESLINT="${ESLINT:-$HOME/.local/share/articulous-tools/eslint/node_modules/eslint}"
"$LIZARD_PYTHON" -c 'from importlib.metadata import version; print(version("lizard"))'
node "$ESLINT/bin/eslint.js" --version
node -p 'require(process.env.ARTICULOUS_ACORN).version'
node -p 'require(process.env.ESLINT + "/../acorn").version'
```

```sh
.venv/bin/python -m articulous.complexity_gate measure \
  --python-analyzer "$LIZARD_PYTHON" --eslint "$ESLINT"
.venv/bin/python -m articulous.complexity_gate check
```

Both complexity CLIs resolve the default report and any relative `--report`
against `--root` in check and measure modes. An absolute report path is used directly.

`functions.json` is the schema-2 aggregate: `python_javascript` contains the
schema-1 callable inventory, and `xslt` contains its independent schema-1
per-template report. Both components record source identities, analyzer versions
and calibration. Both must validate before the aggregate is atomically published.
Missing, invalid or stale components fail the whole check; the Python/JavaScript
component alone cannot satisfy aggregate acceptance. There is no legacy fallback.
The check validates a trusted snapshot without rerunning complexity analyzers or
authenticating an edited report. It independently parses JavaScript with installed
Acorn 8.17.0, compares the complete multiset of callable kinds, UTF-16 source
boundaries and body/projection hashes, and rejects changes during parsing.
Missing, extra and mismatched JavaScript functions fail even when the enclosing
file hash still matches. Record ordering is immaterial. Remeasure after source edits. `xslt.json` remains
the standalone XSLT workflow's snapshot; the aggregate embeds its own measured
XSLT component. CI checks both snapshots using installed test dependencies.
Checking committed evidence requires neither Lizard nor ESLint. The manual CI
workflow explicitly installs the lockfile-pinned Acorn verification dependency;
local checks reuse the installed parser selected by `ARTICULOUS_ACORN` and perform
no installation or network transfer. Parser workers borrow persistent source files
through process settlement. A worker returns compact scope inventories for a batch
of files and releases each full syntax tree after extracting its scopes.

The inventory includes root Python entry points, all Python files under
`articulous` and `tests`, and maintained JS/MJS in those trees. Stock Prism JS is
excluded only while its exact bytes match the existing `upstream_unmodified`
manifest. The maintained copy plugin is measured. The separate
[XSLT workflow](xslt.md) uses the installed native XPath compiler and an independent
control-flow contract. Python/JavaScript analyzers do not measure XSLT.

Python counts start at 1 and use Lizard's native decisions: `if`, `elif`, `for`,
`while`, `except`, `finally`, `and`, `or`, conditional expressions and comprehension
branches. This includes Lizard's conservative `finally` increment. Python's AST
independently inventories named functions, methods, async functions and lambdas.
Each lexical body is projected into an isolated callable before Lizard measures
it. Nested callable bodies belong to their own measurements; nested definition
defaults and decorators belong to the containing evaluation scope, as do
class bases and statements executed while building a nested class.
Own defaults/decorators/annotations are counted in each callable's projection, preserving
header decisions conservatively even when they execute in an enclosing scope.
Formatted strings and Python 3.14 template strings use the same tuple projection
for interpolated values and nested format specifications. Only the expression
tree contributes decisions. Template source text is inert. Regression tests
compare both projections through the threshold of 9 and the first excess at 10.
The projection is parsed, never executed, and its normalized AST hash is recorded
to tolerate Python 3.11/3.12 unparse quoting differences. Original callable
identities include both AST semantics and exact source text. Calibration covers
nested functions, lambdas/defaults, classes, async, comprehensions, boolean
branches, exception handling, inert string tokens and the threshold of 9.
Structural pattern matching, exception groups and Python 3.12 generic declarations
are rejected explicitly; they are not used in the measured inventory.
A qualified Python name defined more than once in a file, including property
accessors sharing one name, is also rejected, as in the native coverage gate.

JavaScript counts come directly from ESLint's native classic rule, including
default arguments, logical expressions, optional-chain segments, conditional
expressions, loops, catches and switch cases. Installed Acorn independently
inventories lexical functions, methods, class-field initializers and static
blocks. Results must map one-to-one to those regions; unknown, missing, duplicate,
fatal or suppressed results fail. CLI inline configuration is disabled. The
calibration fixture covers regex tokens, nesting, methods, arrows, optional chains,
defaults, implicit class scopes and the threshold of 9. Acorn's ES2022 module
grammar is the admitted syntax; unsupported syntax fails parsing. BigInt literal
values are omitted from the transported tree; source hashes still bind their text. Analyzer and
parser implementation digests are recorded and checked across measurement.

The TypeScript consumer fixture is outside the aggregate inventory. For
REVIEW31-023, Node 24.18.0 `stripTypeScriptTypes` removed the erasable types in
`tests/tooling/search-client-types.ts` before the same ESLint 10.8.1 classic
and Acorn 8.17.0 ES2022 checks. The `select` method scored 1, its filter
callback scored 2, and the custom preparation callback and its nested
`action` each scored 1. Strict TypeScript checking covered the declarations.

The policy applies to new/changed functions. `baseline.json` pins exact callable
identities from the preserved pre-policy revision
`d879c1c3b8f5523fc41dc9ebf4e54a2934411ac3`. All current callable scores are
at or below 9, including the former exceptions for ownership reconciliation,
publication capabilities and first-page URL validation.

Eight scoped violations were decomposed without changing their contracts:
slot placement, loose-text eligibility, owned-entry validation, planning input
normalization, output-character validation, native fence admission, taxonomy
provenance fixture setup and output-fault construction. Existing invalid-input,
boundary, ownership, provenance and native-fence regressions remain intact.
`tests/test_complexity_gate.py` adds permanent malformed-input/property and
deliberately faulty-provider controls. The normal pytest coverage gate and
`articulous.coverage_gate` retain their existing thresholds.

All measurement data is owned by one synchronous invocation. ASTs, projections,
source bytes and decoded evidence are temporary owned values; providers borrow
repository paths only while their owned process group is alive. Native commands
use the existing Linux session/fence backend, including its cancellation and
recovery ownership. No callback, open file or borrowed AST escapes into results.
Inputs are the finite caller-funded repository inventory; evidence admission is
bounded at 32 MiB. Files are closed before parsing, source identities are checked
after measurement, and report publication uses the existing atomic writer.
Failure leaves prior published evidence intact; no retained native resource is
released based solely on a JSON result. Native backend validation remains Linux.

CC-002's aggregate contract composes the two independent metric workflows.
Permanent controls reject missing/unknown components, wrong schemas, a stale
XSLT source while Python/JavaScript stay current, and a failed XSLT measurement
before publication. The normal quality workflow invokes aggregate acceptance
after pytest and individual-function coverage. Runtime evidence is separate:
the exact SaxonC-HE 12.10 integration run passed all 16 unchanged tests on Linux
x86_64; see [native acceptance evidence](../saxonc/README.md).
