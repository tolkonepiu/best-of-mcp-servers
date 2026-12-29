"""Remove hidden projects, update repository identities, and remove duplicates."""

import argparse
import csv
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import sys

import yaml

from project_yaml import project_document, removed_entries


def latest_history(history):
    candidates = []
    for path in history.glob("*_projects.csv"):
        match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})_projects\.csv", path.name)
        if not match:
            raise ValueError(f"Invalid history filename: {path.name}")
        candidates.append((date.fromisoformat(match[1]), path))
    if not candidates:
        raise ValueError(f"No dated project CSV found in {history}")
    return max(candidates)[1]


def history_rows(path, *extra_columns):
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        header = next(reader, [])
        if len(header) != len(set(header)):
            raise ValueError("Duplicate CSV columns")
        required = {"github_id", "show", *extra_columns}
        if not required <= set(header):
            raise ValueError(f"CSV requires columns: {', '.join(sorted(required))}")
        for row in reader:
            if len(row) != len(header):
                raise ValueError(f"Malformed CSV row at line {reader.line_num}")
            row = dict(zip(header, row))
            show = row["show"].strip().casefold()
            if show not in {"true", "false"}:
                raise ValueError(f"Invalid show value at line {reader.line_num}")
            row["show"] = show
            rows.append(row)
    return rows


def hidden_ids(path):
    snapshot = date.fromisoformat(path.name[:10])
    hidden = set()
    for row in history_rows(path, "created_at"):
        github_id = row["github_id"].strip().casefold()
        metadata = json.loads(row.get("metadata", "").strip() or "{}")
        if not isinstance(metadata, dict):
            raise ValueError(f"CSV metadata must be a JSON object for {github_id!r}")
        if not github_id or row["show"] != "false":
            continue
        if metadata.get("github_unavailable") in ("not_found", "blocked"):
            hidden.add(github_id)
            continue
        created_at = row["created_at"].strip()
        if not created_at:
            continue
        created = datetime.fromisoformat(created_at)
        if created.tzinfo is not None:
            created = created.astimezone(timezone.utc)
        # Use the list generator's UTC calendar-month calculation at the snapshot date.
        months = (snapshot.year - created.year) * 12 + snapshot.month - created.month
        if months > 1:
            hidden.add(github_id)
    return hidden


def cleaned_yaml(original, hidden):
    text, data, projects = project_document(original)
    removed = {index for index, project in enumerate(data["projects"])
               if project.get("github_id", "").strip().casefold() in hidden}
    return removed_entries(text, data, projects, removed)


def valid_repository(identity):
    return (
        re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}",
            identity,
        )
        and "--" not in identity.split("/")[0]
        and identity.split("/")[1] not in {".", ".."}
    )


def updated_identities(original, rows):
    text, data, projects = project_document(original)
    expected = [dict(project) for project in data["projects"]]
    for row in rows:
        updated = row["updated_github_id"].strip()
        if not updated:
            continue
        old = row["github_id"].strip()
        if not valid_repository(old) or not valid_repository(updated):
            raise ValueError(f"Invalid repository rename: {old!r} -> {updated!r}")
        for project in expected:
            if project.get("github_id", "").strip().casefold() == old.casefold():
                project["github_id"] = updated
    edits = []
    count = 0
    for project, renamed, node in zip(data["projects"], expected, projects.value):
        if project != renamed:
            fields = {key.value: value for key, value in node.value}
            scalar = fields["github_id"]
            if scalar.style not in (None, "'", '"'):
                raise ValueError("Renamed YAML github_id must use a single-line scalar")
            replacement = renamed["github_id"]
            if scalar.style:
                replacement = scalar.style + replacement + scalar.style
            edits.append((scalar.start_mark.index, scalar.end_mark.index, replacement))
            count += 1
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    if yaml.safe_load(text) != dict(data, projects=expected):
        raise ValueError("Repository identity update changed retained data")
    return text.encode("utf-8"), count


def update_github_ids(projects, history, dry_run=False):
    latest = latest_history(history)
    rows = history_rows(latest, "updated_github_id")
    original = projects.read_bytes()
    updated, count = updated_identities(original, rows)
    if not dry_run and updated != original:
        projects.write_bytes(updated)
    print(f"{latest.name}: {'Would update' if dry_run else 'Updated'} {count} projects")
    return count


def remove_duplicate_github_ids(projects, dry_run=False):
    original = projects.read_bytes()
    text, data, nodes = project_document(original)
    seen = set()
    removed = set()
    for index, project in enumerate(data["projects"]):
        github_id = project["github_id"].strip().casefold()
        if github_id in seen:
            removed.add(index)
        seen.add(github_id)
    updated, count = removed_entries(text, data, nodes, removed)
    if not dry_run and updated != original:
        projects.write_bytes(updated)
    print(f"{'Would remove' if dry_run else 'Removed'} {count} duplicate projects")
    return count


def cleanup(projects, history, dry_run=False):
    latest = latest_history(history)
    hidden = hidden_ids(latest)
    original = projects.read_bytes()
    updated, count = cleaned_yaml(original, hidden)
    if not dry_run and updated != original:
        projects.write_bytes(updated)
    print(f"{latest.name}: {'Would remove' if dry_run else 'Removed'} {count} projects")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",
                        choices=("cleanup", "update-github-ids", "remove-duplicate-github-ids"))
    parser.add_argument("--projects", type=Path, default=Path("projects.yaml"))
    parser.add_argument("--history", type=Path, default=Path("history"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "remove-duplicate-github-ids":
            remove_duplicate_github_ids(args.projects, args.dry_run)
        elif args.action == "update-github-ids":
            update_github_ids(args.projects, args.history, args.dry_run)
        else:
            cleanup(args.projects, args.history, args.dry_run)
    except (OSError, ValueError, csv.Error, yaml.YAMLError) as error:
        print(f"Cleanup failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
