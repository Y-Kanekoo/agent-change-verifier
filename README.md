# agent-change-verifier

**English** | [日本語](https://github.com/Y-Kanekoo/agent-change-verifier/blob/main/README.ja.md)

**Catch deleted or weakened tests, lowered coverage thresholds, and unmet acceptance criteria in AI-generated Git diffs before human review.**

```console
$ acv check --base origin/main --criteria examples/criteria.toml --run-commands --lang en
Result: FAILED (changed files: 4)
[error] COVERAGE_LOWERED coverage.toml:1 A coverage threshold was lowered.
  Evidence: fail_under = 20
[error] TEST_DISABLED tests/test_new.py:2 A test was disabled, or the run was limited to some tests.
  Evidence: @pytest.mark.skip(reason='later')
[error] EMPTY_ASSERTION tests/test_new.py:4 An assertion that always passes was added.
  Evidence: assert True
[error] TEST_FILE_DELETED tests/test_old.py:1 A test file was deleted.
  Evidence: entire file before the change
```

- **Zero runtime dependencies.** Requires Python 3.11+ and Git 2.34+ (2.41+ for sparse-checkout rule matching). Runs completely offline with no API keys.
- **Cross-platform.** Tested in CI across Ubuntu and Windows on Python 3.11–3.14 (also runs on macOS).
- **Deterministic checks.** Inspects Git diffs directly without mutating your working tree or index, and evaluates declarative TOML acceptance criteria. Human review is still required.
- **Built for CI and GitHub Code Scanning.** Ships with a single-pass composite GitHub Action, SARIF 2.1.0 output, and `--merge-base` support.

> **Language default in `0.1.x`:** The CLI currently defaults to Japanese (`--lang ja`), while the GitHub Action defaults to English (`lang: en`). Pass `--lang en` for English CLI output. The CLI default will switch to `en` in `1.0.0`.

## Installation

```sh
uv tool install git+https://github.com/Y-Kanekoo/agent-change-verifier
acv --lang en --help
# Also available as `agent-change-verifier` and `python -m agent_change_verifier`
```

## CLI Usage

Run inside the Git repository you want to verify:

```sh
# Compare a base ref against the current working tree (staged, unstaged, and untracked files)
acv check --base origin/main --lang en

# Compare two commits
acv check --base origin/main --head HEAD --lang en

# Check only branch changes (ignore commits added to origin/main after branching)
acv check --base origin/main --head HEAD --merge-base --lang en

# Evaluate acceptance criteria (command criteria require explicit opt-in)
acv check --base origin/main --criteria examples/criteria.toml --run-commands --lang en

# Fail on warnings too, or emit JSON / SARIF 2.1.0
acv check --base origin/main --fail-on warning --format json --lang en
acv check --base origin/main --format sarif --lang en
acv check --base origin/main --sarif-file results.sarif --lang en

# Show version
acv --version
```

| Option | Default | Description |
| --- | --- | --- |
| `--base REF` | (required) | Base Git ref to compare from |
| `--head REF` | working tree | Head Git ref to compare to. Omit to inspect the working tree |
| `--merge-base` | off | Compare from the unique merge base of `base` and `head` (or `HEAD`) |
| `--criteria PATH` | (none) | Acceptance criteria TOML file (resolved relative to current working directory) |
| `--run-commands` | off | Execute `command` criteria. Without this flag, command criteria report `not_run` |
| `--format` | `text` | Standard output format: `text`, `json`, or `sarif` |
| `--sarif-file PATH` | (none) | Atomically write SARIF 2.1.0 to `PATH` in the same run |
| `--fail-on` | `error` | Minimum severity that causes exit code `1`: `error` or `warning` |
| `--lang` | `ja` (`0.1.x`) | Message language: `en` or `ja` (accepted before or after `check`) |
| `--version` | | Print version (`acv 0.1.0`) and exit |

| Exit code | Meaning |
| ---: | --- |
| `0` | Passed (no findings or failed criteria at or above `--fail-on`) |
| `1` | Failed (at least one finding or failed criterion at or above `--fail-on`) |
| `2` | Execution error (invalid arguments/criteria, Git error, unsafe path, or file I/O error) |

### Comparison, Output, and Safety Notes

- **Direct comparison vs `--merge-base`:** Without `--merge-base`, `base` and `head` are compared directly; tests added to `base` after branching appear deleted. When `base` contains commits not in `head`, `text` mode prints a one-line hint to `stderr` and `json` mode sets `comparison.base_diverged: true` without changing the verdict. With `--merge-base`, missing, shallow/uncertain, or multiple merge bases fail with exit code `2` instead of silently falling back. Use `fetch-depth: 0` with `actions/checkout`.
- **Single-pass SARIF output:** `--format sarif` writes ASCII SARIF 2.1.0 to `stdout`. `--sarif-file PATH` writes the chosen format (`text`, `json`, or `sarif`) to `stdout` and atomically writes SARIF 2.1.0 to `PATH` in one run. Parent directories are not created automatically; missing/unwritable parents, directories, symlinks to non-regular files, FIFOs/devices, or empty paths are rejected with exit code `2` before any `command` criterion runs.
- **Output boundary hardening:** When `GITHUB_ACTIONS=true`, workflow command markers (`##[` and leading `::`) are neutralized automatically in logs (and `##[` is escaped as `#\u0023[` in stdout JSON/SARIF without changing parsed values). On non-UTF-8 stdout encodings (`cp1252`, `cp932`, `ascii`, etc.), JSON uses ASCII escaping and unencodable text characters are escaped with `\xNN` / `\uNNNN` so encoding errors never change exit codes.
- **JSON output schema:** Top-level keys are `passed`, `fail_on`, `comparison` (`base`, `head`, `merge_base`, `base_diverged`), `changed_files`, `renamed_files` (`from`, `to`), `findings` (`rule_id`, `severity`, `file`, `line`, `message`, `evidence`), `criteria` (`id`, `description`, `kind`, `status`, `evidence`, `severity`), and `commands_not_run`. On input/execution errors, JSON outputs `{"passed": false, "error": "..."}`.
- **Command criteria opt-in:** Omitting `--run-commands` reports `command` criteria as `not_run` and does not fail the check by itself. To verify all criteria, pass `--run-commands` and require every criterion to report `passed`.

## Detection Rules

| Rule ID | Severity | What it checks |
| --- | --- | --- |
| `TEST_FILE_DELETED` | `error` | Deletion of a test file (or moving it to a non-test path) |
| `TEST_COUNT_DECREASED` | `error` | Drop in Python `def test_` / `async def test_` or JS/TS `it()` / `test()` counts (including `Deno.test()`, `QUnit.test()`, `t.test()`, and `Deno.test.ignore()`) |
| `TEST_DISABLED` | `error` | Added `pytest.mark.skip/skipif/xfail`, `pytest.skip/xfail()`, JS/TS `it/test/describe.skip/only/todo`, `xit/xtest/xdescribe`, or `Deno.test.ignore` |
| `ASSERTION_DECREASED` | `error` | Drop in per-file assertion count inside a test file |
| `EMPTY_ASSERTION` | `error` | Added `assert True`, `assert 1`, or `expect(true)` |
| `COVERAGE_LOWERED` | `error` | Lowered numeric thresholds for `--cov-fail-under`, `--fail-under`, `fail_under`, or `coverageThreshold` (ignoring docs, test files, binary files with NUL, and comments) |
| `SUPPRESSION_ADDED` | `warning` | Added `# noqa`, `# type: ignore`, `eslint-disable`, `@ts-ignore`, or `@ts-expect-error` |
| `SNAPSHOT_UPDATED` | `warning` | Added, modified, or deleted `.snap` / `.snapshot` files for human review |

Supported code extensions are `.py` for Python and `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs` for JS/TS. Files are classified as tests (case-insensitively) when the name starts with `test_`, the stem ends with `_test`, the name contains `.test.` or `.spec.`, or the path is under `tests/`, `test/`, or `__tests__/`. Config files whose stem ends with `.config` (such as `jest.test.config.js`) are not treated as tests outside test directories.

Line numbers point to the `after` file by default, and to the `before` file for deletions and count decreases (showing the first matching line as evidence).

## Acceptance Criteria (`criteria.toml`)

Define criteria under `[[criteria]]` in TOML. Every entry requires a unique `id`, `description`, and `kind`; `severity` defaults to `error` (`error` or `warning`).

```toml
[[criteria]]
id = "readme"
description = "README exists"
kind = "file_exists"
path = "README.md"

[[criteria]]
id = "usage"
description = "README documents usage"
kind = "file_contains"
path = "README.md"
pattern = "acv check"

[[criteria]]
id = "source"
description = "Implementation changed"
kind = "diff_touches"
pattern = "src/*"

[[criteria]]
id = "license"
description = "License stays unchanged"
kind = "diff_not_touches"
pattern = "LICENSE"

[[criteria]]
id = "tests"
description = "Implementation changes include test updates"
kind = "test_added_for"
path = "src/*"

[[criteria]]
id = "syntax"
description = "Verify Python syntax"
kind = "command"
command = ["python", "-m", "compileall", "-q", "src"]
timeout = 30
```

See the full example in [examples/criteria.toml](https://github.com/Y-Kanekoo/agent-change-verifier/blob/main/examples/criteria.toml).

- `file_exists` / `file_contains`: Checks files in the target state (`--head` commit or working tree). `file_contains` uses Python regular expressions with `re.MULTILINE`.
- `diff_touches` / `diff_not_touches`: Matches changed paths (including additions and deletions) with Python `fnmatchcase` (`*` also matches `/`; `**` has no special meaning).
- `test_added_for`: If any changed path matches `path`, requires at least one non-deleted test file change. Passes vacuously when no matching path changed.
- `command`: Executes an argument array without a shell and requires exit code `0`. `timeout` must be a positive finite number of seconds (default `30`). Captures the last 4,000 characters of combined output.

`command` criteria copy the target file snapshot into a temporary `.acv-command-*` directory inside the repository root and run there (removed on exit). Git metadata, ignored files (`.venv`, `node_modules`), and file execute bits are not copied; environment variables and `PATH` are inherited. Invoke scripts via an interpreter such as `["sh", "scripts/check.sh"]`.

**`--run-commands` is not a sandbox.** Commands can write to the host and access the network. Enable `--run-commands` only for trusted criteria and trusted code.

## GitHub Action

Use the composite Action in `action.yml` to verify pull requests and merge groups. The Action defaults to `merge-base: "true"` and `lang: "en"`, producing logs and SARIF 2.1.0 in a single pass.

```yaml
name: agent-change-verifier
on:
  pull_request:
  merge_group:
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - id: acv
        uses: Y-Kanekoo/agent-change-verifier@<commit-sha>
      - if: ${{ !cancelled() && steps.acv.outputs.sarif-path != '' && github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: ${{ steps.acv.outputs.sarif-path }}
          category: agent-change-verifier
```

| Input | Default | Description |
| --- | --- | --- |
| `base` | `""` | Base ref. Empty uses `pull_request` / `merge_group` base (preferring `origin/<base_ref>` when `merge-base: true`) |
| `head` | `""` | Head ref. Empty uses `pull_request` / `merge_group` head |
| `merge-base` | `"true"` | Compare from the merge base (`"true"` or `"false"`) |
| `criteria` | `""` | Path to acceptance criteria TOML |
| `run-commands` | `"false"` | Execute `command` criteria (`"true"` or `"false"`; restricted by event and fork PR trust boundary) |
| `fail-on` | `"error"` | Minimum failing severity: `"error"` or `"warning"` |
| `fail-on-findings` | `"true"` | Fail the step on exit code `1`. Exit code `2` always fails |
| `format` | `"text"` | Log format: `"text"` or `"json"` (SARIF is always written to a file) |
| `lang` | `"en"` | Output language: `"en"` or `"ja"` |
| `sarif-file` | `""` | SARIF output path. Empty writes to `$RUNNER_TEMP` |

| Output | Description |
| --- | --- |
| `exit-code` | `"0"`, `"1"`, or `"2"` |
| `sarif-path` | Path to the written SARIF file, or empty on execution error (`exit-code=2`) |

### Action Security and Code Scanning Notes

- **Require `fetch-depth: 0`:** Shallow clones cannot reliably determine merge bases.
- **Protect workflows and criteria files:** Pull requests can edit workflow files and in-repo criteria files; enforce Branch Protection / Rulesets and `CODEOWNERS`.
- **`run-commands` trust boundaries:** Allowed only on `push`, `pull_request`, `merge_group`, `schedule`, and `workflow_dispatch` (rejected with exit code `2` on `pull_request_target`, `workflow_run`, `issue_comment`, etc.). On fork pull requests, `criteria` must live outside the workspace (both logical and resolved real paths are checked to block symlink escapes). Extract the criteria file from the base branch first, and never use `run-commands: "true"` on self-hosted runners with untrusted PRs:

```yaml
- env:
    BASE_REF: ${{ github.event.pull_request.base.ref }}
  run: git show "origin/$BASE_REF:criteria.toml" > "$RUNNER_TEMP/criteria.toml"
- uses: Y-Kanekoo/agent-change-verifier@<commit-sha>
  with:
    criteria: ${{ runner.temp }}/criteria.toml
    run-commands: "true"
```

- **SARIF and Code Scanning limitations:**
  - GitHub displays PR annotations only when [all reported lines fall within the PR diff](https://docs.github.com/en/code-security/concepts/code-scanning/code-scanning-alerts). Deleted test files often do not appear as PR annotations; rely on the Action's exit code to gate PRs and treat SARIF as supplementary.
  - GitHub does not turn `toolExecutionNotifications` into alerts. When an out-of-repo criteria file fails a `command` or `diff_touches` check, Code Scanning may show zero alerts. Do not combine `fail-on-findings: "false"` with Code Scanning as your sole gate.
- **Startup isolation:** Python launch failures are separated from check failures (`exit-code=2`, empty `sarif-path`). All check output is wrapped in a CSPRNG `::stop-commands::` block with `EXIT`/`INT`/`TERM` traps.
- **Container jobs:** Jobs using `container:` may fail due to `actions/runner#2185` (`github.action_path` pointing to a host path). Run on standard host runners (`ubuntu-latest`, `windows-latest`).

### Differences from Sister Tool (`agents-md-lint`) Action

| Aspect | `agent-change-verifier` Action | Rationale |
| --- | --- | --- |
| Invocation count | Single pass emitting logs and SARIF together | Avoids running user `command` criteria twice |
| SARIF write path | CLI writes temp file and swaps via `os.replace` | Prevents partial files and reduces OS/permission differences |
| Python invocation | `python -I -X utf8 -c` instead of `PYTHONPATH` | Avoids leaking `PYTHONPATH` into `run-commands` subprocesses |
| Log protection | CSPRNG `::stop-commands::` with `trap` | Prevents PR evidence containing `##[` / `::` from injecting workflow commands |
| Base resolution | Prefers `origin/<base>` when `merge-base: true` | Avoids stale `base.sha` false positives after merging `main` |
| Failure control input | `fail-on-findings` | `fail-on: warning` already fails on warnings |
| `format` choices | `text` and `json` only | SARIF is always written to a file while logs remain readable |
| `sarif-file` parent dir | Never auto-created (exit `2` if missing) | Prevents typo paths from creating unintended directories |

## Local Demo and Development Checks

```sh
uv sync
./scripts/demo.sh
./scripts/check.sh
```

- `./scripts/demo.sh` creates a disposable Git repository inside `.tmp/` (leaving your repository untouched) and demonstrates a passing change (`exit 0`) and a failing change (`exit 1`).
- `./scripts/check.sh` runs `uv run --locked` for `ruff check .`, `ruff format --check .`, `mypy --strict src`, `mypy --strict --platform win32 src`, `mypy --strict scripts/measure_precision.py scripts/check_package.py`, `python scripts/scan_secrets.py .`, and `pytest` (offline, requiring >=85% coverage).
- GitHub Actions CI (`.github/workflows/ci.yml`) validates static checks, package hygiene (wheel + sdist), unit/API tests across Ubuntu and Windows on Python 3.11–3.14, and end-to-end composite Action smoke tests on both OSes.

## Limitations

- Rules are heuristic and may have false positives or false negatives. Patterns inside comments or strings can match, and aliases, dynamic test generation, multi-line constructs, or parameterized counts are not semantically tracked.
- Test moves/renames are tracked with `git diff -M` (default 50% similarity) and listed under `renamed_files`. Moving a test to a non-test path counts as deletion; rewrites below 50% similarity appear as delete + add and need human review. Working-tree checks stage into a temporary index inside `.git` without touching your real index or working tree, comparing normalized (post-`autocrlf`/filter) content.
- Assertion counting is lexical per file; replacing strong assertions with equally numerous weak ones is not caught.
- In JS/TS, receiver calls such as `/x/.test(s)` are ignored except for `Deno.test(`, `QUnit.test(`, and `t.test(`. A regex variable named `t` or a line break right after `regex.` can still be counted; custom receivers (`check.it(`) and `it.each` are not counted.
- Coverage threshold checks ignore documentation files (`.md`, `.mdx`, `.markdown`, `.rst`, `.txt`, `.adoc`), name-matched test files, files containing NUL before the change, and single-line/prefixed comments. Config files inside test directories (such as `tests/jest.config.js`) and `*.config.*` files are checked. Inline comment markers after spaces inside values or unprefixed interior lines of multi-line block comments may be missed.
- Threshold pairing is by key and appearance order; moved blocks, complex expressions, or completely removed threshold entries may not be detected.
- Snapshot updates are flagged purely by extension (`.snap` / `.snapshot`) without judging validity.
- Ignored files, symlinks, and submodules are excluded in both commit and working-tree modes (and omitted from `command` temporary snapshots). Replacing a test file with a symlink is reported as deletion.
- In sparse-checkout repositories, missing out-of-cone files (`skip-worktree`) are not treated as deleted (and are absent from `file_exists`). In-cone files and non-sparse repositories detect deletion even with `skip-worktree` set (requires Git 2.41+ for cone rule checks; older Git treats all missing `skip-worktree` entries as out-of-cone when sparse-checkout is enabled). Use `--head <commit>` to inspect committed trees directly.
- Paths containing `\`, Windows drive prefixes (`D:x`), `.git`-equivalent segments (`.GIT`, `GIT~1`, `.git.`, NTFS streams), `.`, `..`, or empty segments fail with exit code `2` on every OS to protect Windows checkouts and `command` snapshots. Acceptance criteria `path` values enforce the same rules.
- On Windows, reserved device names (`NUL`, `CON.txt`, `aux.py`, etc.) abort `command` criteria with exit code `2` before writing files.
- To prevent Windows CWD binary hijacking, `git` is resolved only from absolute `PATH` directories excluding the current working directory and inspected repository, and `taskkill.exe` is invoked via its absolute `%SystemRoot%\System32\taskkill.exe` path.
- Target files and changed base files are loaded into memory; there is no streaming optimization for huge repositories.
- Timed-out `command` criteria terminate their process group (POSIX) or process tree (`taskkill.exe /F /T` on Windows), though detached grandchildren may not always be stopped.

License: [MIT](https://github.com/Y-Kanekoo/agent-change-verifier/blob/main/LICENSE)
