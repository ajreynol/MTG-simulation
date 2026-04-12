#!/usr/bin/env python3
import argparse
import hashlib
import itertools
import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


INITIAL_ELO = 1000.0
SCHEMA_VERSION = "1"


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decks (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    rel_path TEXT NOT NULL UNIQUE,
    source_path TEXT NOT NULL,
    elo REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS matchups (
    deck_a_id TEXT NOT NULL,
    deck_b_id TEXT NOT NULL,
    wins_a INTEGER NOT NULL DEFAULT 0,
    wins_b INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (deck_a_id, deck_b_id),
    FOREIGN KEY (deck_a_id) REFERENCES decks(id),
    FOREIGN KEY (deck_b_id) REFERENCES decks(id),
    CHECK (deck_a_id < deck_b_id),
    CHECK (wins_a >= 0),
    CHECK (wins_b >= 0)
);

CREATE INDEX IF NOT EXISTS idx_decks_name ON decks(name);
CREATE INDEX IF NOT EXISTS idx_decks_owner_name ON decks(owner, name);
"""


@dataclass(frozen=True)
class Deck:
    id: str
    owner: str
    name: str
    rel_path: str
    source_path: str
    elo: float = INITIAL_ELO


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def validate_db_name(name: str) -> str:
    if not name or name in {".", ".."}:
        raise ValueError("Database name must not be empty, '.' or '..'")
    if "/" in name or "\\" in name:
        raise ValueError("Database name must be a single directory name, not a path")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ValueError("Database name may only contain letters, numbers, '.', '_' and '-'")
    return name


def db_dir_for(root: Path, name: str) -> Path:
    return root / "data" / validate_db_name(name)


def db_path_for(root: Path, name: str) -> Path:
    return db_dir_for(root, name) / "matchups.sqlite"


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "deck"


def normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def owner_label(owner_key: str) -> str:
    return owner_key.capitalize() if owner_key else ""


def make_deck_id(rel_path: Path, used: set[str]) -> str:
    owner_key = rel_path.parts[0] if len(rel_path.parts) > 1 else ""
    stem = rel_path.stem
    base = f"{safe_name(owner_key)}_{safe_name(stem)}" if owner_key else safe_name(stem)
    if base not in used:
        used.add(base)
        return base

    expanded = safe_name("__".join(rel_path.with_suffix("").parts))
    if expanded not in used:
        used.add(expanded)
        return expanded

    digest = hashlib.sha1(rel_path.as_posix().encode("utf-8")).hexdigest()[:8]
    unique = f"{expanded}_{digest}"
    used.add(unique)
    return unique


def scan_decklists(deck_root: Path) -> list[Deck]:
    if not deck_root.exists():
        raise FileNotFoundError(f"Decklist directory not found: {deck_root}")

    paths = sorted(
        deck_root.rglob("*.txt"),
        key=lambda path: path.relative_to(deck_root).as_posix().lower(),
    )
    used_ids: set[str] = set()
    decks: list[Deck] = []
    for path in paths:
        rel_path = path.relative_to(deck_root)
        owner_key = rel_path.parts[0] if len(rel_path.parts) > 1 else ""
        decks.append(
            Deck(
                id=make_deck_id(rel_path, used_ids),
                owner=owner_label(owner_key),
                name=path.stem,
                rel_path=rel_path.as_posix(),
                source_path=str(path),
            )
        )
    return decks


def connect_existing(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_database(root: Path, name: str, force: bool = False) -> tuple[Path, int, int]:
    db_dir = db_dir_for(root, name)
    db_path = db_path_for(root, name)
    deck_root = root / "data" / "decklists"

    if db_path.exists() and not force:
        raise FileExistsError(f"Database already exists: {db_path}. Use --force to rebuild it.")

    decks = scan_decklists(deck_root)
    if not decks:
        raise ValueError(f"No deck files found under {deck_root}")

    db_dir.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()

    created_at = datetime.now(UTC).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode = TRUNCATE")
        conn.executescript(SCHEMA)
        conn.executemany(
            """
            INSERT INTO metadata (key, value)
            VALUES (?, ?)
            """,
            [
                ("schema_version", SCHEMA_VERSION),
                ("created_at", created_at),
                ("deck_source", "data/decklists"),
                ("deck_count", str(len(decks))),
                ("initial_elo", f"{INITIAL_ELO:.1f}"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO decks (id, owner, name, rel_path, source_path, elo)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [(deck.id, deck.owner, deck.name, deck.rel_path, deck.source_path, deck.elo) for deck in decks],
        )

        pairs = []
        for left, right in itertools.combinations((deck.id for deck in decks), 2):
            deck_a_id, deck_b_id = sorted((left, right))
            pairs.append((deck_a_id, deck_b_id, 0, 0))
        conn.executemany(
            """
            INSERT INTO matchups (deck_a_id, deck_b_id, wins_a, wins_b)
            VALUES (?, ?, ?, ?)
            """,
            pairs,
        )
        conn.commit()
    return db_path, len(decks), len(pairs)


def fetch_metadata(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM metadata ORDER BY key").fetchall()
    return {str(row["key"]): str(row["value"]) for row in rows}


def fetch_decks(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, owner, name, rel_path, source_path, elo
        FROM decks
        ORDER BY owner COLLATE NOCASE, name COLLATE NOCASE, id COLLATE NOCASE
        """
    ).fetchall()


def resolve_deck(conn: sqlite3.Connection, query: str) -> sqlite3.Row:
    decks = fetch_decks(conn)
    raw = query.strip()
    normalized = normalize(raw)
    pathish = raw.replace("\\", "/")

    exact = [
        deck
        for deck in decks
        if raw == deck["id"] or pathish == deck["rel_path"] or pathish == deck["source_path"].replace("\\", "/")
    ]
    if len(exact) == 1:
        return exact[0]

    owner_hint = ""
    wanted = raw
    for sep in (":", "/"):
        if sep in raw:
            prefix, rest = raw.split(sep, 1)
            owner_hint = normalize(prefix)
            wanted = rest.strip()
            break
    wanted_normalized = normalize(Path(wanted).stem)

    matches = []
    for deck in decks:
        owner_matches = not owner_hint or normalize(deck["owner"]) == owner_hint
        if not owner_matches:
            continue
        if normalized == normalize(deck["id"]):
            matches.append(deck)
        elif wanted_normalized == normalize(deck["name"]):
            matches.append(deck)
        elif wanted_normalized == normalize(Path(str(deck["rel_path"])).stem):
            matches.append(deck)

    unique: dict[str, sqlite3.Row] = {str(deck["id"]): deck for deck in matches}
    if len(unique) == 1:
        return next(iter(unique.values()))
    if not unique:
        raise ValueError(f"Could not resolve deck '{query}' in this database")

    choices = ", ".join(f"{deck['id']} ({deck['rel_path']})" for deck in unique.values())
    raise ValueError(f"Deck '{query}' matched multiple decks: {choices}")


def fetch_matchup(conn: sqlite3.Connection, deck_a: sqlite3.Row, deck_b: sqlite3.Row) -> dict[str, object]:
    if deck_a["id"] == deck_b["id"]:
        raise ValueError("Choose two different decks")

    left_id, right_id = sorted((str(deck_a["id"]), str(deck_b["id"])))
    row = conn.execute(
        """
        SELECT deck_a_id, deck_b_id, wins_a, wins_b
        FROM matchups
        WHERE deck_a_id = ? AND deck_b_id = ?
        """,
        (left_id, right_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"No matchup row for {deck_a['id']} and {deck_b['id']}")

    if deck_a["id"] == row["deck_a_id"]:
        wins_a = int(row["wins_a"])
        wins_b = int(row["wins_b"])
    else:
        wins_a = int(row["wins_b"])
        wins_b = int(row["wins_a"])

    return {
        "deck_a_id": deck_a["id"],
        "deck_a": deck_a["name"],
        "deck_b_id": deck_b["id"],
        "deck_b": deck_b["name"],
        "wins_a": wins_a,
        "wins_b": wins_b,
    }


def table(headers: list[str], rows: list[list[object]]) -> str:
    rendered = [[str(value) for value in row] for row in rows]
    widths = [
        max(len(headers[idx]), *(len(row[idx]) for row in rendered)) if rendered else len(headers[idx])
        for idx in range(len(headers))
    ]
    header_line = "  ".join(headers[idx].ljust(widths[idx]) for idx in range(len(headers)))
    rule_line = "  ".join("-" * widths[idx] for idx in range(len(headers)))
    body = ["  ".join(row[idx].ljust(widths[idx]) for idx in range(len(headers))) for row in rendered]
    return "\n".join([header_line, rule_line, *body])


def inspect_database(args: argparse.Namespace) -> None:
    root = repo_root()
    db_path = db_path_for(root, args.name)
    output: dict[str, object] = {"database": str(db_path)}

    with connect_existing(db_path) as conn:
        wants_summary = not args.decks and not args.elo and not args.matchup
        if wants_summary:
            metadata = fetch_metadata(conn)
            deck_count = conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0]
            pair_count = conn.execute("SELECT COUNT(*) FROM matchups").fetchone()[0]
            output["summary"] = {
                "created_at": metadata.get("created_at", ""),
                "deck_source": metadata.get("deck_source", ""),
                "deck_count": deck_count,
                "matchup_count": pair_count,
                "initial_elo": metadata.get("initial_elo", f"{INITIAL_ELO:.1f}"),
            }

        if args.decks:
            decks = fetch_decks(conn)
            output["decks"] = [
                {
                    "id": deck["id"],
                    "owner": deck["owner"],
                    "name": deck["name"],
                    "rel_path": deck["rel_path"],
                    "elo": float(deck["elo"]),
                }
                for deck in decks
            ]

        if args.elo:
            rows = conn.execute(
                """
                SELECT id, owner, name, elo
                FROM decks
                ORDER BY elo DESC, owner COLLATE NOCASE, name COLLATE NOCASE, id COLLATE NOCASE
                """
            ).fetchall()
            output["elo"] = [
                {
                    "rank": idx,
                    "id": row["id"],
                    "owner": row["owner"],
                    "name": row["name"],
                    "elo": float(row["elo"]),
                }
                for idx, row in enumerate(rows, start=1)
            ]

        if args.matchup:
            deck_a = resolve_deck(conn, args.matchup[0])
            deck_b = resolve_deck(conn, args.matchup[1])
            output["matchup"] = fetch_matchup(conn, deck_a, deck_b)

    if args.json:
        print(json.dumps(output, indent=2) + "\n", end="")
        return

    sections: list[str] = []
    if "summary" in output:
        summary = output["summary"]
        assert isinstance(summary, dict)
        sections.append(
            "\n".join(
                [
                    f"Database: {output['database']}",
                    f"Created: {summary['created_at']}",
                    f"Deck source: {summary['deck_source']}",
                    f"Decks: {summary['deck_count']}",
                    f"Matchups tracked: {summary['matchup_count']}",
                    f"Initial Elo: {summary['initial_elo']}",
                ]
            )
        )
    if "decks" in output:
        decks = output["decks"]
        assert isinstance(decks, list)
        sections.append(
            table(
                ["id", "owner", "deck", "path"],
                [[deck["id"], deck["owner"], deck["name"], deck["rel_path"]] for deck in decks],
            )
        )
    if "elo" in output:
        elo_rows = output["elo"]
        assert isinstance(elo_rows, list)
        sections.append(
            table(
                ["rank", "id", "owner", "deck", "elo"],
                [
                    [row["rank"], row["id"], row["owner"], row["name"], f"{float(row['elo']):.1f}"]
                    for row in elo_rows
                ],
            )
        )
    if "matchup" in output:
        matchup = output["matchup"]
        assert isinstance(matchup, dict)
        sections.append(
            "\n".join(
                [
                    f"{matchup['deck_a_id']} ({matchup['deck_a']}) vs {matchup['deck_b_id']} ({matchup['deck_b']})",
                    f"{matchup['deck_a']}: {matchup['wins_a']} wins",
                    f"{matchup['deck_b']}: {matchup['wins_b']} wins",
                ]
            )
        )

    print("\n\n".join(sections))


def cmd_mk(args: argparse.Namespace) -> None:
    root = repo_root()
    db_path, deck_count, pair_count = create_database(root, args.name, force=args.force)
    print(f"Created database: {db_path}")
    print(f"Decks: {deck_count}")
    print(f"Matchups tracked: {pair_count}")
    print(f"Initial Elo: {INITIAL_ELO:.1f}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create and inspect deck matchup databases.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    mk_parser = subparsers.add_parser("mk", help="Create data/<name>/matchups.sqlite from data/decklists.")
    mk_parser.add_argument("name")
    mk_parser.add_argument("--force", action="store_true", help="Rebuild an existing database with the current decklists.")
    mk_parser.set_defaults(func=cmd_mk)

    inspect_parser = subparsers.add_parser("inspect", help="Inspect a named database.")
    inspect_parser.add_argument("name")
    inspect_parser.add_argument("--decks", "--list-decks", action="store_true", help="List decks in the database.")
    inspect_parser.add_argument("--elo", "--ratings", action="store_true", help="List Elo ratings.")
    inspect_parser.add_argument(
        "--matchup",
        "--wl",
        "--vs",
        "--versus",
        nargs=2,
        metavar=("DECK_A", "DECK_B"),
        help="Show wins and losses between two decks.",
    )
    inspect_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    inspect_parser.set_defaults(func=inspect_database)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except (FileExistsError, FileNotFoundError, ValueError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
