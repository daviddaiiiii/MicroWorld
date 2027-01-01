"""Build, search and acquire entries in the local pathology resource index."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import urllib.parse
import urllib.request

DATA = Path(__file__).resolve().parent / "data_catalog"
FIELDS = ("name", "description", "tissue", "stain", "source", "access", "license", "split_notes")


def _validate_acquisition(item):
    acquisition = item.get("acquisition")
    if acquisition is None:
        return
    if not isinstance(acquisition, dict):
        raise ValueError(f"{item['name']} acquisition must be an object")
    kind = acquisition.get("kind")
    if kind != "github-tree":
        raise ValueError(f"{item['name']} has unsupported acquisition kind: {kind!r}")
    for field in ("provider", "repo", "commit"):
        if not isinstance(acquisition.get(field), str) or not acquisition[field].strip():
            raise ValueError(f"{item['name']} acquisition needs nonempty {field}")
    if not re.fullmatch(r"[0-9a-f]{40}", acquisition["commit"]):
        raise ValueError(f"{item['name']} acquisition commit must be a 40-character git SHA")
    paths = acquisition.get("paths")
    if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p.strip() for p in paths):
        raise ValueError(f"{item['name']} acquisition paths must be a nonempty list of repository paths")
    destination = acquisition.get("destination", "")
    if not isinstance(destination, str):
        raise ValueError(f"{item['name']} acquisition destination must be relative path text")
    target = Path(destination)
    if target.is_absolute() or ".." in target.parts:
        raise ValueError(f"{item['name']} acquisition destination must remain below data root")
    manifest = acquisition.get("manifest")
    manifest_sha256 = acquisition.get("manifest_sha256")
    if (manifest is None) != (manifest_sha256 is None):
        raise ValueError(f"{item['name']} acquisition manifest and manifest_sha256 must be paired")
    if manifest is not None:
        if not isinstance(manifest, str) or not manifest.strip():
            raise ValueError(f"{item['name']} acquisition manifest must be relative path text")
        manifest_target = Path(manifest)
        if manifest_target.is_absolute() or ".." in manifest_target.parts:
            raise ValueError(f"{item['name']} acquisition manifest must remain below data_catalog")
        if not isinstance(manifest_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256):
            raise ValueError(f"{item['name']} acquisition manifest_sha256 must be a SHA-256 hex digest")


def records(directory):
    names = set()
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink():
            raise ValueError(f"Use a local metadata file: {path.name}")
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError(f"{path.name} must contain a list of resources")
        for item in entries:
            if not isinstance(item, dict) or any(
                not isinstance(item.get(key), str) or not item[key].strip() for key in FIELDS
            ):
                raise ValueError(f"{path.name} needs nonempty fields {FIELDS}")
            schema = item.get("schema")
            if not isinstance(schema, dict) or not schema:
                raise ValueError(f"{path.name} needs an annotation or table schema")
            _validate_acquisition(item)
            name = item["name"].strip().casefold()
            if name in names:
                raise ValueError(f"Duplicate resource: {item['name']}")
            names.add(name)
            yield item


def build(database, directory=DATA):
    """Replace the index only after every resource validates and commits."""
    database = Path(database)
    if database.suffix != ".sqlite":
        raise ValueError("Use a .sqlite output path")
    database.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=database.parent) as scratch:
        temporary = Path(scratch) / "catalog.sqlite"
        connection = sqlite3.connect(temporary)
        try:
            with connection:
                connection.execute("CREATE VIRTUAL TABLE resources USING fts5(name, details, record UNINDEXED)")
                count = 0
                for item in records(directory):
                    record = json.dumps(item, ensure_ascii=False, sort_keys=True)
                    connection.execute("INSERT INTO resources VALUES (?, ?, ?)",
                                       (item["name"], record, record))
                    count += 1
                if not count:
                    raise ValueError("No catalog entries found")
        finally:
            connection.close()
        temporary.replace(database)
    return count


def search(database, query):
    terms = re.findall(r"\w+", query)
    if not terms:
        raise ValueError("Enter at least one search term")
    expression = " AND ".join(f'"{term}"' for term in terms)
    connection = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = connection.execute("SELECT record FROM resources WHERE resources MATCH ? ORDER BY rank, name",
                                  (expression,))
        return [json.loads(row[0]) for row in rows]
    finally:
        connection.close()


def _git_blob_sha(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def _github_headers():
    headers = {"User-Agent": "microworld-catalog-acquisition/1.0"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _github_tree(repo, commit):
    url = f"https://api.github.com/repos/{repo}/git/trees/{commit}?recursive=1"
    last_error = None
    for attempt in range(5):
        try:
            request = urllib.request.Request(url, headers=_github_headers())
            with urllib.request.urlopen(request, timeout=300) as response:
                payload = json.loads(response.read())
            break
        except Exception as exc:
            last_error = exc
            if attempt < 4:
                time.sleep(2 ** attempt)
    else:
        raise RuntimeError(f"GitHub tree request failed: {last_error}") from last_error
    if payload.get("truncated"):
        raise ValueError("GitHub tree response was truncated; use an explicit file manifest")
    return {entry["path"]: entry for entry in payload.get("tree", []) if entry.get("type") == "blob"}


def _manifest_tree(record):
    acquisition = record.get("acquisition")
    manifest = acquisition.get("manifest")
    if manifest is None:
        return None
    path = _safe_destination(DATA, manifest)
    if not path.is_file():
        raise ValueError(f"{record['name']} acquisition manifest is missing: {manifest}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != acquisition["manifest_sha256"]:
        raise ValueError(f"{record['name']} acquisition manifest SHA-256 mismatch")
    payload = json.loads(data)
    if not isinstance(payload, dict) or payload.get("repo") != acquisition["repo"] \
            or payload.get("commit") != acquisition["commit"]:
        raise ValueError(f"{record['name']} acquisition manifest repo/commit does not match the recipe")
    files = payload.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError(f"{record['name']} acquisition manifest has no files")
    tree = {}
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError(f"{record['name']} acquisition manifest entry must be an object")
        relative, size, sha = entry.get("path"), entry.get("size"), entry.get("sha")
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute() \
                or ".." in Path(relative).parts:
            raise ValueError(f"{record['name']} acquisition manifest has an unsafe path")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"{record['name']} acquisition manifest has an invalid size")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"{record['name']} acquisition manifest has an invalid blob SHA-1")
        if relative in tree:
            raise ValueError(f"{record['name']} acquisition manifest has a duplicate path: {relative}")
        tree[relative] = {"size": size, "sha": sha}
    return tree


def _selected_tree_entries(record):
    acquisition = record.get("acquisition")
    if not isinstance(acquisition, dict) or acquisition.get("kind") != "github-tree":
        raise ValueError(f"{record['name']} has no github-tree acquisition recipe")
    tree = _manifest_tree(record)
    if tree is None:
        tree = _github_tree(acquisition["repo"], acquisition["commit"])
    prefixes = [path for path in acquisition["paths"] if path.endswith("/")]
    exact = {path for path in acquisition["paths"] if not path.endswith("/")}
    selected = []
    for path in sorted(tree):
        entry = tree[path]
        if path in exact or any(path.startswith(prefix) for prefix in prefixes):
            selected.append({"path": path, "size": int(entry["size"]), "sha": entry["sha"]})
    if not selected:
        raise ValueError(f"{record['name']} acquisition did not match any repository files")
    return selected


def _safe_destination(root, relative):
    target = (root / relative).resolve()
    base = root.resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"Unsafe acquisition path: {relative}")
    return target


def _download_github_file(repo, commit, item, destination):
    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{urllib.parse.quote(item['path'])}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    last_error = None
    for attempt in range(5):
        try:
            request = urllib.request.Request(url, headers=_github_headers())
            with urllib.request.urlopen(request, timeout=300) as response:
                data = response.read()
            if len(data) != item["size"]:
                raise ValueError(f"size {len(data)} != {item['size']}")
            if _git_blob_sha(data) != item["sha"]:
                raise ValueError("Git blob SHA-1 mismatch")
            temporary.write_bytes(data)
            temporary.replace(destination)
            return len(data)
        except Exception as exc:
            last_error = exc
            temporary.unlink(missing_ok=True)
            if attempt < 4:
                time.sleep(1 + attempt)
    raise RuntimeError(f"{item['path']}: {last_error}")


def check_or_fetch(record, data_root, fetch=False, workers=8):
    """Verify a catalog entry against its pinned primary-source tree; optionally fetch missing files."""
    acquisition = record.get("acquisition")
    if not isinstance(acquisition, dict) or acquisition.get("kind") != "github-tree":
        raise ValueError(
            f"{record['name']} has no supported acquisition recipe; verify access with the primary publisher"
        )
    if not isinstance(data_root, (str, Path)) or not str(data_root):
        raise ValueError("Supply --data-root for the dataset directory")
    root = Path(data_root) / acquisition.get("destination", "")
    selected = _selected_tree_entries(record)
    report = {
        "dataset": record["name"],
        "provider": acquisition["provider"],
        "repo": acquisition["repo"],
        "commit": acquisition["commit"],
        "root": str(root),
        "expected_files": len(selected),
        "expected_bytes": sum(item["size"] for item in selected),
        "verified_files": 0,
        "missing": [],
        "downloaded_files": 0,
        "downloaded_bytes": 0,
        "failed": [],
    }
    pending = []
    for item in selected:
        destination = _safe_destination(root, item["path"])
        if destination.is_file() and destination.stat().st_size == item["size"]:
            if _git_blob_sha(destination.read_bytes()) == item["sha"]:
                report["verified_files"] += 1
                continue
        pending.append((item, destination))
    if fetch and pending:
        def worker(pair):
            item, destination = pair
            size = _download_github_file(acquisition["repo"], acquisition["commit"], item, destination)
            return item, destination, size
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futures = {pool.submit(worker, pair): pair for pair in pending}
            for future in concurrent.futures.as_completed(futures):
                item, destination = futures[future]
                try:
                    _, _, size = future.result()
                    report["verified_files"] += 1
                    report["downloaded_files"] += 1
                    report["downloaded_bytes"] += size
                except Exception as exc:
                    report["failed"].append({"path": item["path"], "error": str(exc)})
        report["missing"] = [item["path"] for item, destination in pending
                             if not destination.is_file() or _git_blob_sha(destination.read_bytes()) != item["sha"]]
    else:
        report["missing"] = [item["path"] for item, _ in pending]
    report["verified"] = report["verified_files"] == report["expected_files"] and not report["failed"]
    return report


def _find_record(directory, name):
    needle = name.strip().casefold()
    matches = [item for item in records(directory) if item["name"].strip().casefold() == needle]
    if not matches:
        raise ValueError(f"No catalog dataset named {name!r}")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATA / "catalog.sqlite")
    parser.add_argument("--search", help="Match all terms across descriptions, schemas and provenance")
    parser.add_argument("--check", action="store_true", help="Verify a dataset against its pinned acquisition recipe")
    parser.add_argument("--fetch", action="store_true", help="Fetch and verify missing files from the pinned primary source")
    parser.add_argument("--dataset", help="Catalog dataset name for --check or --fetch")
    parser.add_argument("--data-root", type=Path, help="Dataset root directory used with --check or --fetch")
    parser.add_argument("--workers", type=int, default=8, help="Parallel downloads for --fetch")
    parser.add_argument("--receipt", type=Path, help="Optional path to write the acquisition verification JSON")
    args = parser.parse_args()
    if args.check and args.fetch:
        parser.error("--check and --fetch are mutually exclusive")
    if args.check or args.fetch:
        if not args.dataset or args.data_root is None:
            parser.error("--check/--fetch require --dataset and --data-root")
        record = _find_record(DATA, args.dataset)
        report = check_or_fetch(record, args.data_root, fetch=args.fetch, workers=args.workers)
        if args.receipt:
            args.receipt.parent.mkdir(parents=True, exist_ok=True)
            args.receipt.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))
        raise SystemExit(0 if report["verified"] else 1)
    if args.search is None:
        print(f"Indexed {build(args.database)} resources in {args.database}")
    else:
        print(json.dumps(search(args.database, args.search), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
