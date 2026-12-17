# Monorepo benchmark

Measured on 2026-12-16 using a large private repository in read-only mode, macOS
arm64, Python 3.13.9. Repository identity, paths, package names, source and raw
manifests are intentionally omitted. Only aggregate measurements are recorded.

The scanner discovered **51 named Python projects**, **25,794 eligible files** and
**4,312 production Python files**. Counts reflect scanner discovery, including
auxiliary named projects, rather than a manually curated package inventory.
The real `HEAD~1..HEAD` diff touched nine files; one cached production Python file
needed reparsing. No source files or environment configuration were changed.

| Feature | Wall time (seconds) | Work measured |
| --- | ---: | --- |
| Package graph, full | 15.8120 | Discovery, AST parsing, dependency findings, default registers |
| Environment edges | 0.0546 | One interpreter subprocess, metadata/finder/spec inspection for 51 packages |
| Change impact | 0.1079 | Git diff, historical metadata recovery, reverse dependency selection |
| Fix-placement findings | 0.3985 | Real diff and changed-source AST inspection |
| Manifest ingestion | 0.1356 | Bind a synthetic route across all discovered packages, a verifier gate and a contract |
| Incremental rebuild | **1.1505** | JSON cache load/save, diff, inventory, one reparse, all edges and registers rebuilt |

The incremental run reused **4,311 / 4,312** AST results and met the under-ten-second
target on a checkout larger than 15k files. Full builds currently exceed ten
seconds. Measurements are single local wall-clock samples with ordinary filesystem
caching, not a cold-disk result, percentile, or cross-machine guarantee. The full
and incremental phases share a process; the incremental measurement includes JSON
serialization/deserialization but not output-file disk writes.

The checkout did not contain a usable `.venv/bin/python`. Environment timing uses
SRG's interpreter against the real package inventory, producing 153 resolution
findings; it does **not** establish the health of that repository's runtime.
A separate automated test creates a real temporary environment with stale editable
finder and direct-URL metadata, then verifies missing-source and wrong-tree findings
without importing the application. The measured real diff produced zero
fix-placement findings; controlled Git fixtures verify positive findings, alias
handling, multiline mutations and ownership mismatches.

The package scan produced 616 findings. Manifest ingestion produced 616 associated
gaps. Findings are static review evidence; they have not been individually triaged
and are not an assertion of 616 defects.

Reproduce with `scripts/benchmark_monorepo.py` as documented in
[Python monorepos](python-monorepos.md). The script prints only aggregate counts and
timings. All six operations are measured against the supplied repository; test
execution remains the caller's responsibility.
