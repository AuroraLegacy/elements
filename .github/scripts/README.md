# Validate Elements (PR check)

Automated checks for Aurora Builder **Elements** metadata in `.index` and `.xml` files. Pull requests use [`.github/workflows/validate-elements.yml`](../workflows/validate-elements.yml). Optional manual runs use [`.github/workflows/validate-elements-manual.yml`](../workflows/validate-elements-manual.yml) (separate workflow so PRs do not get a second check name).

This enforces the link and version rules described in [CONTRIBUTING.md](../CONTRIBUTING.md).

## When CI runs

- **Pull request** targeting `master` (always). If the PR has no changed `.index` / `.xml` files, the script prints a short message and exits successfully so the required **Validate Elements** check still appears on docs-only or workflow-only PRs.
- **Manual run:** Actions → **CI / validate elements (manual)** → **Run workflow**, on any branch; compares that branch to `origin/master` by default (optional **base_ref** input overrides the base branch name). Check name **Validate Elements (manual)** is not used for branch protection.

## What gets validated

The script compares the PR branch to the base branch (`origin/master` by default) using `git diff base...HEAD`.

### Scope

1. Every **added, modified, copied, or renamed** `.index` / `.xml` file in the PR.
2. Any **newly listed** child file in a **changed** `.index` (new `name` in a `<files>` block that was not on the base branch), if that file exists in the PR checkout.

### XML blocks that are read

Only `<file name="..." url="...">` entries inside:

| Block | File types | Error label |
|-------|------------|-------------|
| `<info><update>` | `.index`, `.xml` | `update` |
| `<files>` (top-level, sibling of `<info>`) | `.index` | `files` |
| `<info><files>` | `.index` | `info/files` |

Other attributes (for example `<author url="...">`) and tags like `<obsolete>` are ignored.

### URL and filename checks

For each `<file>` in those blocks:

| Rule | Description |
|------|-------------|
| Prefix | `url` must start with `https://raw.githubusercontent.com/AuroraLegacy/elements/master/` unless overridden (see below). |
| Basename | `name` must match the filename in the URL path after that prefix. |
| Exists on disk | The URL path must point to a file present in the PR checkout (no HTTP fetch; unmerged PRs are validated locally). |
| Self-reference | In `<update>`, the URL path must be the same as the containing file’s repo-relative path. |

If an index lists a file that is not in the repo, the error is reported on the **index** only (the missing path is not parsed as a second container).

New index rows are detected by **`name`**, not by URL changes, so fixing a typo on an existing row does not treat a wrong path as a new file.

### Version checks

Applies only to **modified** `.index` / `.xml` files (not git status **Added**).

| Rule | Description |
|------|-------------|
| Present | PR version must have `<info><update version="...">`. |
| Increased | `version` on the PR branch must be **strictly greater** than on the base branch (numeric tuple comparison; any bump is allowed, not only +1 on the last segment). |

New files in the PR, or existing `.xml` files only newly linked from an index, do not require a version bump by this script.

## Local usage

From the repository root, with changes **committed** on your branch (same as CI):

```bash
python .github/scripts/validate_elements.py --base-ref origin/master
```

Options:

| Flag / env | Purpose |
|------------|---------|
| `--base-ref` | Git ref for the merge base comparison (default: `origin/master`). |
| `--repo-root` | Repository root (default: inferred from script location). |
| `ELEMENTS_URL_PREFIX` | Expected raw URL prefix when forks use different hosts or paths. |
| `VALIDATE_ELEMENTS_NO_ANNOTATIONS` | Set to `1` / `true` / `yes` in CI to print errors only (no PR annotations or job summary). |

Exit codes: `0` success, `1` validation failures, `2` git or usage error.

In GitHub Actions (`GITHUB_ACTIONS=true`), each failure is also emitted as a workflow `::error` command so it appears inline on the PR **Files changed** tab, and a short report is appended to the job summary. Version failures anchor to the `<update version="...">` line when it can be found.

### Example failures

```text
core/players-handbook-2024/classes/class-bard.xml:
  - version must increase when file is modified (base: 0.0.1, head: 0.0.1)

core/monster-manual.index:
  - files: URL path does not exist in repo: core/monster-manual/missing.xml
```

## CI implementation

- **Runner:** `ubuntu-latest`
- **Python:** 3.12 via `actions/setup-python@v5`
- **Dependencies:** none (stdlib only)
- **Checkout:** full history (`fetch-depth: 0`) so base-branch versions and index diffs are available

## Requiring checks before merge

After these workflows are on `master`, enable branch protection on `master` and require **exactly these two names** (no event suffixes):

| Required check name | Kind | Workflow | Purpose |
| --- | --- | --- | --- |
| **Validate Elements** | Actions job check | `validate-elements.yml` | Index/XML validation |
| **team-approvals** | Commit status | `team-approvals.yml` | Two approvals from org team **Reviewers** (excl. author) |

**Validate Elements** — The workflow `name` (`CI / validate elements (PR)`) is only for the Actions tab. Branch protection must use the **job** name **Validate Elements**. Manual runs live in `validate-elements-manual.yml` so they do not create **Validate Elements (pull_request)** duplicate entries.

**team-approvals** — Uses the commit statuses API with context `team-approvals` so one name updates on open, push, and review. Do not require the job **Publish team-approvals status** in branch protection.

### Team approvals setup

Applies only to **same-repository** pull requests into **`master`** on **`AuroraLegacy/elements`**. Fork copies of the repo do not run this workflow; PRs whose head branch is on a fork are skipped (no `team-approvals` status).

1. Create an org team named **Reviewers** (slug `reviewers`) and add members who may approve merges.
2. Add repository secret **`ORG_READ_TOKEN`** on **AuroraLegacy/elements**: a fine-grained PAT or GitHub App token with **read access to organization members and teams** for this org.
3. In branch protection / rulesets on **master**, require **`team-approvals`** only (commit status context, not the job **Publish team-approvals status**).

## Out of scope

- Aurora Builder runtime / sheet validation
- Element content, IDs, or formatting
- External URLs outside `<update>` / `<files>` `<file>` entries
- Automatic version bumps