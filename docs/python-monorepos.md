# Python monorepo review

SRG can discover Python distribution boundaries, compare declared dependencies with
static imports, check an interpreter's source resolution, and select tests for a
Git change. All commands return JSON. They do not run a repository's tests, build
backend, verifier commands, or application imports.

## 1. Package graph

```sh
system-review-graph package-graph --repo . --out package-graph.json
```

Every named `[project]` in `pyproject.toml` becomes a package. The nearest enclosing
project owns a file. Distribution names use Python's case/dash/underscore
normalization. Flat and `src/` layouts, single modules and namespace packages are
supported. Imports are parsed from the AST, including relative namespace imports.
Each cross-package import records its source, target, file, line and whether it
executes at module load. No application code executes during scanning.

`packages` records distribution names, paths, import names, required dependencies
and optional extras. `imports` contains actual cross-package edges. `dependencies`
unions declared local dependencies, optional local dependencies and observed
imports: impact analysis deliberately includes optional and conditional edges.
Requirement version constraints and environment markers do not remove an edge.

`findings` includes:

- `undeclared_import`: an observed local dependency absent from required and optional declarations.
- `declared_but_unused`: a required local dependency with no observed source import.
- `dependency_cycle`: a strongly connected group in the combined dependency graph.
- `optional_module_load`: an optional dependency imported eagerly. Imports inside
  functions, `TYPE_CHECKING` bodies and ImportError-protected try bodies are guarded;
  class bodies, else branches and exception handlers remain eager.
- `parse_error`, `invalid_pyproject`, `dynamic_dependencies`: incomplete evidence,
  which makes impact analysis select all known packages conservatively.

Declared-but-unused is review evidence, not permission to delete dependencies:
plugins, entry points and dynamic imports may use them. Dependency comparisons are
between workspace packages. Optional external imports are matched only when the
normalized distribution name matches the import name; aliases such as a distribution
and module with different spellings cannot be inferred reliably.

The scanner skips symlinks and `.git`, `.venv`, `venv`, `__pycache__`, `node_modules`,
`dist` and `build`. It excludes top-level tests, scripts and docs from production
import edges. Package ownership still covers those paths for test selection.
Custom build-backend source remapping, legacy setup.py-only projects, runtime
import hooks and dynamically generated imports require source review. This is a
static graph, not proof that a build backend will include every scanned module.

## 2. Environment edges

```sh
system-review-graph environment --repo . --graph-path package-graph.json \
  --interpreter /path/to/venv/bin/python --out environment.json
```

The selected interpreter reports `direct_url.json`, loaded editable finder
`MAPPING` entries and import specs (origin and namespace search paths). A spec's
origin supplies the file that would become `__file__`, without importing the
application. Missing finder targets remain visible even when import resolution
fails. Findings distinguish `missing_source`, `different_source_tree`, `unresolved`
and probe errors. Paths are resolved before comparison with the owning package's
source tree. Installed wheel copies outside that tree are intentionally reported.

Only use an interpreter you trust: Python startup and `.pth` hooks can execute code.
The probe disables bytecode writes and has a 30-second timeout. It uses the
interpreter's directory as its working directory, preserving inherited environment
variables such as PYTHONPATH. It does not emulate a launcher's working directory
or subsequent sys.path mutations. Namespace paths are reported at the top-level
import name and may span several distributions; inspect all evidence for them.
Raw environment JSON contains local paths: keep it private or sanitize it before sharing.

## 3. Change impact

```sh
system-review-graph impact --repo . --graph-path package-graph.json \
  --diff main..HEAD --previous base-package-graph.json --out impact.json
```

The graph must describe the checkout at `head`. Two-endpoint `base..head` diffs
include additions, modifications, deletions and both sides of renames. JSON includes
`changed_files`, directly touched `packages`, `workflows`, `decision_gates`,
`test_packages` and `deleted_packages`. A runner can consume `test_packages` and map
distribution names to its own test commands; SRG never guesses or runs commands.

Tests are selected through the transitive reverse dependency closure. A previous
base graph preserves old import edges and deleted ownership. Without one, SRG still
recovers removed distribution metadata from Git. Supply a base graph for the most
complete historical edges. Unowned changes (for example shared CI configuration)
or incomplete parsing select all known packages, with `conservative_all_tests`
set to true. Gate and route selection uses the same conservative affected set.

## 4. Fix placement

```sh
system-review-graph fix-placement --repo . --graph-path package-graph.json \
  --diff main..HEAD --failing-path packages/core/src/core/worker.py \
  --launcher 'bin/*' --out placement.json
```

AST checks report added or modified sys.path assignments and mutating calls,
including imported aliases, multiline expressions, and common os.environ / putenv
PYTHONPATH writes. Other file types use an assignment matcher for PYTHONPATH.
Reads of sys.path are not mutations. Tests, conftest.py and explicitly supplied
launcher globs are exempt from the import-path check. Scripts are not implicitly
launchers. Indirect aliases, dynamically computed attribute names and arbitrary
shell evaluation are outside this heuristic.

Repeat `--failing-path` to identify source paths owning failing behavior. A changed
file outside those owners gets a `fix_outside_owner` review finding. This does not
prove a fix is wrong: callers sometimes need changes too. Without failure evidence,
`ownership_status` is `no_failure_owner_evidence`; SRG does not infer a root cause
from a diff or test name. Findings include paths and lines, not source excerpts.

## 5. User manifest and existing reports

Keep your own manifest in your own repository. Pass `--manifest review.json`:

```json
{
  "workflows": [
    {"step_id": "submit", "name": "Submit request", "packages": ["service"],
     "paths": ["packages/service/**"], "gates": ["verify-response"]}
  ],
  "decision_gates": [
    {"gate_id": "verify-response", "name": "Verify response",
     "packages": ["service"], "paths": ["checks/response.py"]}
  ],
  "contracts": [
    {"name": "response", "packages": ["service"], "required_fields": ["id", "status"]}
  ]
}
```

Package references, identifiers, gate references and repository-relative paths are
validated. Paths are case-sensitive glob patterns or directory prefixes. Entries
without package/path bindings produce an explicit gap and binding action. Findings
are associated with bound routes, gates and contracts. Actions describe what to
inspect or verify for each finding kind.

An optional inline `project_os` object accepts the existing
`ai-development-os.project.v1` export: workflow lanes become routes and
`verification.commands` become gates with an `argv` field. The full contract stays
in `contracts`. Missing path bindings on exported lanes/commands conservatively
apply to all changed paths. These are declared obligations, not passing verifier
receipts. Existing `load-repo-context-bundle --project-os export.json` remains
available for full Project OS readiness/semantic checks.

The generated package graph is also a valid SRG build manifest. Existing report
building uses its package systems, dependency edges, workflows and decision gates;
its gap/action registers retain package findings and verifier associations.

## 6. Incremental rebuild

```sh
system-review-graph package-graph --repo . --previous base-package-graph.json \
  --diff main..HEAD --manifest review.json --out package-graph.json
```

The manifest stores a versioned per-file AST import cache. Each rebuild inventories
the working tree, rereads project metadata, removes deleted files and recalculates
ownership and graph findings. Unchanged files reuse imports when size and nanosecond
mtime match; paths in the supplied diff always reparse, even with identical stat
values. Missing/incompatible caches perform a full parse. Keep the previous graph
from the same checkout lineage and supply the complete diff. Unreported content
changes that preserve both size and mtime cannot be detected by this cache.

The performance target is an incremental rebuild below ten seconds on a 15k-file
monorepo. This is a measured target, not a universal latency guarantee. See
[benchmark results](monorepo-benchmark.md). Run the aggregate-only benchmark with:

```sh
uv run python scripts/benchmark_monorepo.py --repo /path/to/repo --diff HEAD~1..HEAD
```

## MCP tools

The stdio server exposes `srg_package_graph`, `srg_environment`, `srg_impact` and
`srg_fix_placement`. All require `repo`. Their arguments match the CLI options with
underscores (`graph_path`, `previous`, `diff`, `manifest`, `interpreter`,
`failing_paths`, `launchers`); results are returned directly without writing a file.
`interpreter` is required for environment; `diff` is required for impact/placement.
No dependency installation, test execution or deployment is performed by these tools.
