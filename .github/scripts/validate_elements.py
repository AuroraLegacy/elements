#!/usr/bin/env python3
"""Validate Elements .index and .xml files changed in a PR."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


DEFAULT_URL_PREFIX = "https://raw.githubusercontent.com/AuroraLegacy/elements/master/"
ELEMENTS_SUFFIXES = (".index", ".xml")


@dataclass(frozen=True)
class FileEntry:
    section: str
    name: str | None
    url: str | None


@dataclass(frozen=True)
class FileReference:
    name: str
    url: str


def run_git(args: list[str], repo_root: Path) -> str:
    """Run git in ``repo_root`` and return stdout as UTF-8 text.

    Uses explicit UTF-8 decoding so ``git show`` of XML with non-ASCII content
    works on Windows defaults (e.g. cp1252) as well as on Linux CI.
    """
    result = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
    )
    return result.stdout


def normalize_repo_path(path: str) -> str:
    return path.replace("\\", "/")


def is_elements_file(path: str) -> bool:
    return path.endswith(ELEMENTS_SUFFIXES)


def parse_version(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError as exc:
        raise ValueError(f"invalid version {version!r}") from exc


def get_changed_files(base_ref: str, repo_root: Path) -> list[str]:
    output = run_git(
        ["diff", "--name-only", "--diff-filter=ACMR", f"{base_ref}...HEAD"],
        repo_root,
    )
    return sorted(
        normalize_repo_path(line.strip())
        for line in output.splitlines()
        if line.strip() and is_elements_file(line.strip())
    )


def get_file_status(base_ref: str, repo_root: Path, path: str) -> str:
    output = run_git(["diff", "--name-status", f"{base_ref}...HEAD", "--", path], repo_root)
    if not output.strip():
        return "M"
    return output.split("\t", 1)[0].strip()


def read_file_at_ref(repo_root: Path, ref: str, path: str) -> str | None:
    try:
        return run_git(["show", f"{ref}:{path}"], repo_root)
    except subprocess.CalledProcessError:
        return None


def parse_xml(content: str, path: str) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError as exc:
        raise ValueError(f"failed to parse XML: {exc}") from exc


def load_root(repo_root: Path, path: str, ref: str | None = None) -> ET.Element:
    if ref is None:
        content = (repo_root / path).read_text(encoding="utf-8")
    else:
        content = read_file_at_ref(repo_root, ref, path)
        if content is None:
            raise FileNotFoundError(path)
    return parse_xml(content, path)


def collect_files_block(parent: ET.Element | None, section: str) -> list[FileEntry]:
    if parent is None:
        return []

    entries: list[FileEntry] = []
    for file_elem in parent.findall("file"):
        entries.append(
            FileEntry(
                section=section,
                name=file_elem.get("name"),
                url=file_elem.get("url"),
            )
        )
    return entries


def extract_file_entries_from_root(root: ET.Element) -> list[FileEntry]:
    entries: list[FileEntry] = []

    info = root.find("info")
    if info is not None:
        update = info.find("update")
        entries.extend(collect_files_block(update, "update"))
        entries.extend(collect_files_block(info.find("files"), "info/files"))

    entries.extend(collect_files_block(root.find("files"), "files"))
    return entries


def extract_file_entries(repo_root: Path, path: str, ref: str | None = None) -> list[FileEntry]:
    root = load_root(repo_root, path, ref)
    return extract_file_entries_from_root(root)


def extract_file_references(entries: list[FileEntry]) -> list[FileReference]:
    references: list[FileReference] = []
    for entry in entries:
        if entry.section == "update":
            continue
        if not entry.name or not entry.url:
            continue
        references.append(FileReference(name=entry.name, url=entry.url))
    return references


def extract_update_version(repo_root: Path, path: str, ref: str | None = None) -> str | None:
    root = load_root(repo_root, path, ref)
    info = root.find("info")
    if info is None:
        return None
    update = info.find("update")
    if update is None:
        return None
    return update.get("version")


def extract_url_path(url: str, url_prefix: str) -> str | None:
    if not url.startswith(url_prefix):
        return None
    return url[len(url_prefix) :]


def validate_urls(
    container_path: str,
    entries: list[FileEntry],
    repo_root: Path,
    url_prefix: str,
) -> list[str]:
    errors: list[str] = []
    container_posix = PurePosixPath(container_path)

    for entry in entries:
        if not entry.name:
            errors.append(f"{entry.section}: missing name attribute")
            continue
        if not entry.url:
            errors.append(f'{entry.section}: missing url attribute for "{entry.name}"')
            continue

        url_path = extract_url_path(entry.url, url_prefix)
        if url_path is None:
            errors.append(
                f'{entry.section}: URL must start with {url_prefix!r} ({entry.url})'
            )
            continue

        url_basename = PurePosixPath(url_path).name
        if entry.name != url_basename:
            errors.append(
                f'{entry.section}: name "{entry.name}" does not match URL basename "{url_basename}"'
            )

        if entry.section == "update" and url_path != container_posix.as_posix():
            errors.append(
                f"{entry.section}: URL path must self-reference containing file "
                f'({url_path} != {container_posix.as_posix()})'
            )

        local_path = repo_root / url_path
        if not local_path.is_file():
            errors.append(f"{entry.section}: URL path does not exist in repo: {url_path}")

    return errors


def get_newly_referenced_files(
    changed_indexes: list[str],
    base_ref: str,
    repo_root: Path,
    url_prefix: str,
) -> list[str]:
    """Return repo paths for file names newly listed in an index's file blocks.

    Compares by ``name`` only so URL typos on existing rows are not treated as
    new files. Skips paths that do not exist in the checkout; the index entry's
    URL validation already reports missing targets.
    """
    newly_referenced: set[str] = set()

    for index_path in changed_indexes:
        if not index_path.endswith(".index"):
            continue

        try:
            head_entries = extract_file_references(extract_file_entries(repo_root, index_path))
        except (ValueError, FileNotFoundError):
            continue

        base_content = read_file_at_ref(repo_root, base_ref, index_path)
        if base_content is None:
            base_names: set[str] = set()
        else:
            try:
                base_root = parse_xml(base_content, index_path)
                base_entries = extract_file_references(extract_file_entries_from_root(base_root))
                base_names = {reference.name for reference in base_entries}
            except ValueError:
                continue

        for reference in head_entries:
            if reference.name in base_names:
                continue
            url_path = extract_url_path(reference.url, url_prefix)
            if not url_path:
                continue
            if not (repo_root / url_path).is_file():
                continue
            newly_referenced.add(url_path)

    return sorted(newly_referenced)


def validate_versions(
    modified_files: list[str],
    base_ref: str,
    repo_root: Path,
) -> list[tuple[str, str]]:
    errors: list[tuple[str, str]] = []

    for path in modified_files:
        try:
            base_version = extract_update_version(repo_root, path, base_ref)
            head_version = extract_update_version(repo_root, path)
        except (ValueError, FileNotFoundError) as exc:
            errors.append((path, str(exc)))
            continue

        if head_version is None:
            errors.append((path, "missing <info><update version=\"...\"> block"))
            continue
        if base_version is None:
            continue

        try:
            if parse_version(head_version) <= parse_version(base_version):
                errors.append(
                    (
                        path,
                        "version must increase when file is modified "
                        f"(base: {base_version}, head: {head_version})",
                    )
                )
        except ValueError as exc:
            errors.append((path, str(exc)))

    return errors


def escape_github_actions_property(text: str) -> str:
    """Escape workflow-command property values (``title``, etc.) per Actions toolkit."""
    return (
        text.replace("%", "%25")
        .replace("\r\n", "%0D%0A")
        .replace("\n", "%0A")
        .replace("\r", "%0D")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def escape_github_actions_message(text: str) -> str:
    """Escape the message body after ``::`` (colons are allowed; do not encode as ``%3A``)."""
    return (
        text.replace("%", "%25")
        .replace("\r\n", "%0A")
        .replace("\n", "%0A")
        .replace("\r", "%0D")
    )


def format_github_annotation(
    level: str,
    file_path: str,
    message: str,
    *,
    line: int = 1,
    title: str | None = None,
) -> str:
    """Build a ``::error`` / ``::warning`` workflow command for CI annotations."""
    props = [f"file={file_path}", f"line={line}"]
    if title:
        props.append(f"title={escape_github_actions_property(title)}")
    body = escape_github_actions_message(message)
    return f"::{level} {','.join(props)}::{body}"


def github_annotations_enabled() -> bool:
    """True when running in GitHub Actions and annotations were not disabled."""
    return os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get(
        "VALIDATE_ELEMENTS_NO_ANNOTATIONS"
    ) not in ("1", "true", "yes")


def find_update_version_line(repo_root: Path, path: str) -> int:
    """Return the 1-based line number of ``<info><update version=...>``, or ``1`` if missing."""
    try:
        content = (repo_root / path).read_text(encoding="utf-8")
    except OSError:
        return 1
    for line_number, line in enumerate(content.splitlines(), start=1):
        if "<update" in line and "version=" in line:
            return line_number
    return 1


def write_github_step_summary(
    url_errors: dict[str, list[str]],
    version_errors: list[tuple[str, str]],
) -> None:
    """Append a markdown report visible on the failed job summary page."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return

    lines = [
        "## Elements validation failed",
        "",
        "Fix the issues below in the listed files, then push again.",
        "",
    ]

    for path, errors in sorted(url_errors.items()):
        lines.append(f"### `{path}`")
        lines.append("")
        for error in errors:
            lines.append(f"- {error}")
        lines.append("")

    for path, error in version_errors:
        lines.append(f"### `{path}`")
        lines.append("")
        lines.append(f"- {error}")
        lines.append("")

    with open(summary_path, "a", encoding="utf-8") as summary_file:
        summary_file.write("\n".join(lines))


def build_validation_targets(
    changed_files: list[str],
    base_ref: str,
    repo_root: Path,
    url_prefix: str,
) -> tuple[list[str], list[str]]:
    newly_referenced = get_newly_referenced_files(
        [path for path in changed_files if path.endswith(".index")],
        base_ref,
        repo_root,
        url_prefix,
    )

    url_targets = sorted(set(changed_files) | set(newly_referenced))
    modified_files = [
        path
        for path in changed_files
        if get_file_status(base_ref, repo_root, path) != "A"
    ]
    return url_targets, modified_files


def print_errors(
    url_errors: dict[str, list[str]],
    version_errors: list[tuple[str, str]],
    *,
    repo_root: Path,
) -> None:
    """Print failures for local runs; in CI, also emit annotations and a job summary."""
    use_github_output = github_annotations_enabled()

    for path, errors in sorted(url_errors.items()):
        print(path + ":")
        for error in errors:
            print(f"  - {error}")
            if use_github_output:
                section = error.split(":", 1)[0] if ": " in error else "validation"
                print(
                    format_github_annotation(
                        "error",
                        path,
                        error,
                        title=section,
                    )
                )
        print()

    for path, error in version_errors:
        print(path + ":")
        print(f"  - {error}")
        if use_github_output:
            print(
                format_github_annotation(
                    "error",
                    path,
                    error,
                    line=find_update_version_line(repo_root, path),
                    title="version",
                )
            )
        print()

    if use_github_output and (url_errors or version_errors):
        write_github_step_summary(url_errors, version_errors)


def default_repo_root() -> Path:
    """Repository root (parent of the `.github` directory)."""
    return Path(__file__).resolve().parents[2]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-ref",
        default="origin/master",
        help="Git ref to compare against (default: origin/master)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repository root (default: inferred from script location)",
    )
    args = parser.parse_args()

    repo_root = (args.repo_root or default_repo_root()).resolve()
    url_prefix = os.environ.get("ELEMENTS_URL_PREFIX", DEFAULT_URL_PREFIX)

    try:
        changed_files = get_changed_files(args.base_ref, repo_root)
    except subprocess.CalledProcessError as exc:
        print(exc.stderr or exc.stdout or str(exc), file=sys.stderr)
        return 2

    if not changed_files:
        print("No changed .index or .xml files to validate.")
        return 0

    url_targets, modified_files = build_validation_targets(
        changed_files,
        args.base_ref,
        repo_root,
        url_prefix,
    )

    url_errors: dict[str, list[str]] = {}
    for path in url_targets:
        if not is_elements_file(path):
            continue
        if not (repo_root / path).is_file():
            # Missing paths are reported from the index or xml that references them.
            continue
        try:
            entries = extract_file_entries(repo_root, path)
            errors = validate_urls(path, entries, repo_root, url_prefix)
            if errors:
                url_errors[path] = errors
        except (ValueError, FileNotFoundError) as exc:
            url_errors[path] = [str(exc)]

    version_errors = validate_versions(modified_files, args.base_ref, repo_root)

    if url_errors or version_errors:
        print_errors(url_errors, version_errors, repo_root=repo_root)
        return 1

    print(
        f"Validated {len(url_targets)} file(s) for URLs and "
        f"{len(modified_files)} modified file(s) for version increments."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())