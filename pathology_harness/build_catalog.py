"""Build and search a local, metadata-only pathology resource index."""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import tempfile

DATA = Path(__file__).resolve().parent / "data_catalog"
FIELDS = ("name", "description", "tissue", "stain", "source", "access", "license", "split_notes")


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATA / "catalog.sqlite")
    parser.add_argument("--search", help="Match all terms across descriptions, schemas and provenance")
    args = parser.parse_args()
    if args.search is None:
        print(f"Indexed {build(args.database)} resources in {args.database}")
    else:
        print(json.dumps(search(args.database, args.search), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
