#!/usr/bin/env python3
import argparse
import csv
import hashlib
import itertools
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import run_matchup
import xmage_phase1


INITIAL_ELO = 1000.0
ELO_K = 20.0
SCHEMA_VERSION = "1"
COMMENT_PREFIXES = ("#", "//")
SECTION_NAMES = {
    "artifact",
    "artifacts",
    "creature",
    "creatures",
    "enchantment",
    "enchantments",
    "instant",
    "instants",
    "land",
    "lands",
    "other spells",
    "planeswalker",
    "planeswalkers",
    "sideboard",
    "sideboard cards",
    "sorceries",
    "sorcery",
}
COLOR_COLUMNS = {
    "white": "WHITE",
    "blue": "BLUE",
    "black": "BLACK",
    "red": "RED",
    "green": "GREEN",
}
COLOR_SYMBOLS = {
    "white": "{W}",
    "blue": "{U}",
    "black": "{B}",
    "red": "{R}",
    "green": "{G}",
}
COLOR_DISPLAY = {
    "white": "W",
    "blue": "U",
    "black": "B",
    "red": "R",
    "green": "G",
}
BASIC_LAND_COLORS = {
    "Plains": "white",
    "Island": "blue",
    "Swamp": "black",
    "Mountain": "red",
    "Forest": "green",
}
COMPOSITION_CATEGORIES = [
    "land",
    "creature",
    "damage_spell",
    "kill_creature",
    "creature_buff_instant",
    "counterspell",
    "artifact_enchantment",
    "planeswalker",
    "card_advantage",
    "mana_ramp_fixing",
    "other",
]
CATEGORY_LABELS = {
    "land": "Land",
    "creature": "Creature",
    "damage_spell": "Damage instant/sorcery",
    "kill_creature": "Kill creature",
    "creature_buff_instant": "Creature-buff instant",
    "counterspell": "Counterspell",
    "artifact_enchantment": "Artifact/enchantment",
    "planeswalker": "Planeswalker",
    "card_advantage": "Card advantage",
    "mana_ramp_fixing": "Mana ramp/fixing",
    "other": "Other",
}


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

CREATE TABLE IF NOT EXISTS matchup_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    label TEXT NOT NULL,
    deck_a_id TEXT NOT NULL,
    deck_b_id TEXT NOT NULL,
    wins_a INTEGER NOT NULL,
    wins_b INTEGER NOT NULL,
    winner_id TEXT NOT NULL,
    loser_id TEXT NOT NULL,
    elo_a_before REAL NOT NULL,
    elo_b_before REAL NOT NULL,
    elo_a_after REAL NOT NULL,
    elo_b_after REAL NOT NULL,
    games_requested INTEGER NOT NULL,
    wins_needed INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    debug_log TEXT NOT NULL,
    FOREIGN KEY (deck_a_id) REFERENCES decks(id),
    FOREIGN KEY (deck_b_id) REFERENCES decks(id)
);

CREATE INDEX IF NOT EXISTS idx_decks_name ON decks(name);
CREATE INDEX IF NOT EXISTS idx_decks_owner_name ON decks(owner, name);
CREATE INDEX IF NOT EXISTS idx_matchup_runs_created_at ON matchup_runs(created_at, id);
"""


@dataclass(frozen=True)
class Deck:
    id: str
    owner: str
    name: str
    rel_path: str
    source_path: str
    elo: float = INITIAL_ELO


@dataclass(frozen=True)
class CardEntry:
    name: str
    qty: int


@dataclass(frozen=True)
class CardMetadata:
    name: str
    mana_value: int
    types: frozenset[str]
    mana_costs: str
    rules: str
    colors: frozenset[str]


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
    return root / "data" / "dbs" / validate_db_name(name)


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


def resolve_deck_source_path(root: Path, deck: sqlite3.Row) -> Path:
    source_path = Path(str(deck["source_path"]))
    if source_path.is_absolute():
        return source_path
    return root / source_path


def parse_deck_cards(path: Path) -> list[CardEntry]:
    entries: list[CardEntry] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if lowered.startswith(COMMENT_PREFIXES) or lowered in SECTION_NAMES:
            continue
        if lowered.startswith("sb:"):
            stripped = stripped[3:].strip()

        parsed = xmage_phase1.parse_deck_line(stripped)
        if not parsed:
            continue
        name, qty = parsed
        if not name or name.lower() in SECTION_NAMES:
            continue
        entries.append(CardEntry(name=name, qty=qty))
    return entries


def find_java(root: Path, explicit: str = "") -> str:
    if explicit:
        return explicit
    env_java = os.environ.get("JAVA_BIN", "")
    if env_java:
        return env_java
    local_java = root / "java" / "temurin8-jdk" / "bin" / ("java.exe" if os.name == "nt" else "java")
    if local_java.exists():
        return str(local_java)
    found = shutil.which("java")
    if found:
        return found
    raise FileNotFoundError("Java not found. Run ./install_deps.sh or pass --java-bin.")


def sql_quote(value: str) -> str:
    return value.replace("'", "''")


def bool_from_csv(value: str) -> bool:
    return value.strip().upper() == "TRUE"


def split_xmage_list(value: str) -> frozenset[str]:
    parts = [part.strip().upper() for part in value.split("@@@") if part.strip()]
    return frozenset(parts)


def canonical_card_key(name: str) -> str:
    return name.casefold().strip()


def cleanup_xmage_metadata_scratch(scratch_db_base: Path, metadata_csv: Path) -> None:
    for path in [
        metadata_csv,
        Path(f"{scratch_db_base}.mv.db"),
        Path(f"{scratch_db_base}.trace.db"),
        Path(f"{scratch_db_base}.lock.db"),
    ]:
        try:
            path.unlink(missing_ok=True)
        except PermissionError:
            pass


def load_xmage_card_metadata(root: Path, xmage_dir: Path, java_bin: str) -> dict[str, CardMetadata]:
    server_dir = xmage_dir / "mage-server"
    h2_jar = server_dir / "lib" / "h2-1.4.197.jar"
    db_file = server_dir / "db" / "cards.h2.mv.db"
    if not h2_jar.exists():
        raise FileNotFoundError(f"H2 jar not found: {h2_jar}")
    if not db_file.exists():
        raise FileNotFoundError(f"XMage cards database not found: {db_file}")

    scratch = root / ".deps" / "xmage_inspect"
    scratch.mkdir(parents=True, exist_ok=True)
    scratch_name = f"cards_metadata_{os.getpid()}_{int(time.time() * 1000)}"
    scratch_db_base = scratch / f"{scratch_name}.h2"
    scratch_db_file = Path(f"{scratch_db_base}.mv.db")
    shutil.copy2(db_file, scratch_db_file)
    metadata_csv = scratch / f"{scratch_name}.csv"
    if metadata_csv.exists():
        metadata_csv.unlink()

    query = (
        "SELECT NAME, MANAVALUE, TYPES, MANACOSTS, RULES, "
        "BLACK, BLUE, GREEN, RED, WHITE "
        "FROM CARD "
        "ORDER BY NAME, SETCODE, CARDNUMBERASINT"
    )
    sql = f"CALL CSVWRITE('{sql_quote(str(metadata_csv.resolve()))}', '{query}')"
    cmd = [
        java_bin,
        "-cp",
        str(h2_jar),
        "org.h2.tools.Shell",
        "-url",
        f"jdbc:h2:file:./{scratch_name}.h2;IGNORECASE=TRUE",
        "-sql",
        sql,
    ]
    cards: dict[str, CardMetadata] = {}
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(scratch),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            details = (completed.stderr or completed.stdout).strip()
            raise RuntimeError(f"Could not read XMage card database: {details}")
        if not metadata_csv.exists():
            raise RuntimeError("XMage card database query did not produce a metadata export")

        with metadata_csv.open("r", encoding="utf-8", errors="replace", newline="") as handle:
            for row in csv.DictReader(handle):
                name = str(row.get("NAME") or "").strip()
                if not name:
                    continue
                key = canonical_card_key(name)
                if key in cards:
                    continue
                colors = {
                    color
                    for color, column in COLOR_COLUMNS.items()
                    if bool_from_csv(str(row.get(column) or ""))
                }
                mana_costs = str(row.get("MANACOSTS") or "")
                rules = str(row.get("RULES") or "")
                for color, symbol in COLOR_SYMBOLS.items():
                    if symbol in mana_costs or symbol in rules:
                        colors.add(color)
                if name in BASIC_LAND_COLORS:
                    colors.add(BASIC_LAND_COLORS[name])
                mana_value_raw = str(row.get("MANAVALUE") or "0").strip()
                try:
                    mana_value = int(mana_value_raw)
                except ValueError:
                    mana_value = 0
                cards[key] = CardMetadata(
                    name=name,
                    mana_value=mana_value,
                    types=split_xmage_list(str(row.get("TYPES") or "")),
                    mana_costs=mana_costs,
                    rules=rules,
                    colors=frozenset(colors),
                )
    finally:
        cleanup_xmage_metadata_scratch(scratch_db_base, metadata_csv)
    if not cards:
        raise RuntimeError("XMage card metadata export was empty")
    return cards


def rules_text(info: CardMetadata) -> str:
    return info.rules.replace("@@@", " ").casefold()


def is_damage_spell(info: CardMetadata) -> bool:
    if "INSTANT" not in info.types and "SORCERY" not in info.types:
        return False
    rules = rules_text(info)
    return bool(re.search(r"\bdeals?\b.+\bdamage\b", rules))


def is_kill_creature_spell(info: CardMetadata) -> bool:
    rules = rules_text(info)
    if "creature" not in rules:
        return False
    patterns = [
        r"\bdestroy\b.+\bcreature",
        r"\bexile\b.+\bcreature",
        r"\bcreature\b.+\bdestroy",
        r"\bcreature\b.+\bexile",
        r"\bcreature\b.+gets\s+-[x0-9]+/-[x0-9]+",
        r"\bcreature\b.+\bsacrifices?\b",
        r"\bsacrifices?\b.+\bcreature",
    ]
    return any(re.search(pattern, rules) for pattern in patterns)


def is_creature_buff_instant(info: CardMetadata) -> bool:
    if "INSTANT" not in info.types:
        return False
    rules = rules_text(info)
    if "creature" not in rules:
        return False
    patterns = [
        r"\btarget creature\b.+gets\s+\+",
        r"\bcreature\b.+gets\s+\+",
        r"\bcreatures\b.+get\s+\+",
        r"\bdouble\b.+\bcreature.+\bpower\b",
        r"\bdouble\b.+\bpower\b.+\bcreature\b",
        r"\btarget creature.+\bpower\b.+\bdoubled\b",
        r"\bput\b.+\+1/\+1 counter",
        r"\bgains?\b.+\bfirst strike\b",
        r"\bgains?\b.+\bflying\b",
        r"\bgains?\b.+\bindestructible\b",
        r"\bgains?\b.+\blifelink\b",
        r"\bgains?\b.+\btrample\b",
        r"\bgains?\b.+\bvigilance\b",
        r"\bprevent\b.+\bdamage\b.+\bcreature\b",
        r"\bregenerate\b.+\bcreature\b",
    ]
    return any(re.search(pattern, rules) for pattern in patterns)


def is_counterspell(info: CardMetadata) -> bool:
    rules = rules_text(info)
    return bool(re.search(r"\bcounter target\b.+\bspell\b", rules))


def is_card_advantage_spell(info: CardMetadata) -> bool:
    rules = rules_text(info)
    return any(
        phrase in rules
        for phrase in (
            "draw a card",
            "draw two cards",
            "draw three cards",
            "search your library",
            "return target card",
            "return up to",
        )
    )


def is_mana_ramp_or_fixing(info: CardMetadata) -> bool:
    rules = rules_text(info)
    return "add {" in rules or "search your library for a land" in rules or "search your library for up to" in rules


def is_creature_making_spell(info: CardMetadata) -> bool:
    if "INSTANT" not in info.types and "SORCERY" not in info.types:
        return False
    rules = rules_text(info)
    patterns = [
        r"\bcreate\b.+\bcreature tokens?\b",
        r"\bput\b.+\bcreature tokens?\b.+\bonto the battlefield\b",
    ]
    return any(re.search(pattern, rules) for pattern in patterns)


def classify_card(info: CardMetadata | None) -> str:
    if info is None:
        return "other"
    if "LAND" in info.types:
        return "land"
    if "PLANESWALKER" in info.types:
        return "planeswalker"
    if "CREATURE" in info.types:
        return "creature"
    if is_damage_spell(info):
        return "damage_spell"
    if is_kill_creature_spell(info):
        return "kill_creature"
    if is_creature_buff_instant(info):
        return "creature_buff_instant"
    if is_counterspell(info):
        return "counterspell"
    if "ARTIFACT" in info.types or "ENCHANTMENT" in info.types:
        return "artifact_enchantment"
    if is_card_advantage_spell(info):
        return "card_advantage"
    if is_mana_ramp_or_fixing(info):
        return "mana_ramp_fixing"
    if is_creature_making_spell(info):
        return "creature"
    return "other"


def deck_composition(deck: sqlite3.Row, root: Path, card_metadata: dict[str, CardMetadata]) -> dict[str, object]:
    path = resolve_deck_source_path(root, deck)
    entries = parse_deck_cards(path)
    counts = {category: 0 for category in COMPOSITION_CATEGORIES}
    category_card_quantities: dict[str, dict[str, int]] = {category: {} for category in COMPOSITION_CATEGORIES}
    colors = {color: False for color in COLOR_COLUMNS}
    unknown_cards: list[str] = []
    total_cards = 0
    known_cards = 0
    nonland_cards = 0
    nonland_mana_total = 0

    for entry in entries:
        total_cards += entry.qty
        info = card_metadata.get(canonical_card_key(entry.name))
        category = classify_card(info)
        counts[category] += entry.qty
        category_card_quantities[category][entry.name] = category_card_quantities[category].get(entry.name, 0) + entry.qty
        if info is None:
            unknown_cards.append(entry.name)
            continue
        known_cards += entry.qty
        for color in info.colors:
            colors[color] = True
        if "LAND" not in info.types:
            nonland_cards += entry.qty
            nonland_mana_total += entry.qty * info.mana_value

    scale = 60.0 / total_cards if total_cards > 60 else 1.0
    counts_per_60 = {category: counts[category] * scale for category in COMPOSITION_CATEGORIES}
    category_cards = {
        category: [
            {
                "name": name,
                "qty": qty,
                "qty_per_60": qty * scale,
                "missing_metadata": canonical_card_key(name) not in card_metadata,
            }
            for name, qty in cards.items()
        ]
        for category, cards in category_card_quantities.items()
        if cards
    }
    average_mana_value = nonland_mana_total / nonland_cards if nonland_cards else 0.0
    return {
        "id": deck["id"],
        "owner": deck["owner"],
        "name": deck["name"],
        "rel_path": deck["rel_path"],
        "total_cards": total_cards,
        "known_cards": known_cards,
        "unknown_cards": sorted(set(unknown_cards), key=str.casefold),
        "normalization_factor": scale,
        "counts": counts,
        "counts_per_60": counts_per_60,
        "category_cards": category_cards,
        "colors": colors,
        "average_mana_value": average_mana_value,
    }


def connect_existing(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = TRUNCATE")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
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


def sync_current_decklists(conn: sqlite3.Connection, root: Path) -> dict[str, object]:
    current_decks = scan_decklists(root / "data" / "decklists")
    existing_rows = conn.execute(
        """
        SELECT id, rel_path
        FROM decks
        ORDER BY rel_path
        """
    ).fetchall()
    existing_by_rel = {str(row["rel_path"]): str(row["id"]) for row in existing_rows}
    current_by_rel = {deck.rel_path: deck for deck in current_decks}

    missing = sorted(set(existing_by_rel) - set(current_by_rel))
    if missing:
        formatted = ", ".join(missing)
        raise ValueError(f"Deck files previously recorded in the database are missing from data/decklists: {formatted}")

    id_mismatches = [
        (rel_path, existing_by_rel[rel_path], current_by_rel[rel_path].id)
        for rel_path in sorted(set(existing_by_rel) & set(current_by_rel))
        if existing_by_rel[rel_path] != current_by_rel[rel_path].id
    ]
    if id_mismatches:
        formatted = ", ".join(
            f"{rel_path}: database has {old_id}, current scan wants {new_id}"
            for rel_path, old_id, new_id in id_mismatches
        )
        raise ValueError(f"Deck ids changed for existing deck files: {formatted}")

    current_ids = {deck.id for deck in current_decks}
    existing_ids = set(existing_by_rel.values())
    new_decks = [deck for deck in current_decks if deck.id not in existing_ids]

    for deck in current_decks:
        if deck.id in existing_ids:
            conn.execute(
                """
                UPDATE decks
                SET owner = ?, name = ?, source_path = ?
                WHERE id = ?
                """,
                (deck.owner, deck.name, deck.source_path, deck.id),
            )

    conn.executemany(
        """
        INSERT INTO decks (id, owner, name, rel_path, source_path, elo)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [(deck.id, deck.owner, deck.name, deck.rel_path, deck.source_path, deck.elo) for deck in new_decks],
    )

    pair_rows = []
    for left, right in itertools.combinations(sorted(current_ids), 2):
        deck_a_id, deck_b_id = sorted((left, right))
        pair_rows.append((deck_a_id, deck_b_id, 0, 0))
    conn.executemany(
        """
        INSERT OR IGNORE INTO matchups (deck_a_id, deck_b_id, wins_a, wins_b)
        VALUES (?, ?, ?, ?)
        """,
        pair_rows,
    )
    conn.execute(
        """
        INSERT INTO metadata (key, value)
        VALUES ('deck_count', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(len(current_decks)),),
    )
    conn.execute(
        """
        INSERT INTO metadata (key, value)
        VALUES ('last_deck_sync', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (datetime.now(UTC).isoformat(),),
    )
    conn.commit()
    return {
        "deck_count": len(current_decks),
        "new_decks": new_decks,
        "pair_count": len(pair_rows),
    }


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


def deck_total_matches(conn: sqlite3.Connection) -> dict[str, int]:
    totals = {str(row["id"]): 0 for row in conn.execute("SELECT id FROM decks").fetchall()}
    rows = conn.execute(
        """
        SELECT deck_a_id, deck_b_id, wins_a, wins_b
        FROM matchups
        """
    ).fetchall()
    for row in rows:
        games = int(row["wins_a"]) + int(row["wins_b"])
        totals[str(row["deck_a_id"])] += games
        totals[str(row["deck_b_id"])] += games
    return totals


def deck_win_loss_records(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    records = {
        str(row["id"]): {"wins": 0, "losses": 0, "games": 0}
        for row in conn.execute("SELECT id FROM decks").fetchall()
    }
    rows = conn.execute(
        """
        SELECT deck_a_id, deck_b_id, wins_a, wins_b
        FROM matchups
        """
    ).fetchall()
    for row in rows:
        deck_a_id = str(row["deck_a_id"])
        deck_b_id = str(row["deck_b_id"])
        wins_a = int(row["wins_a"])
        wins_b = int(row["wins_b"])
        records[deck_a_id]["wins"] += wins_a
        records[deck_a_id]["losses"] += wins_b
        records[deck_a_id]["games"] += wins_a + wins_b
        records[deck_b_id]["wins"] += wins_b
        records[deck_b_id]["losses"] += wins_a
        records[deck_b_id]["games"] += wins_a + wins_b
    return records


def pair_total(row: sqlite3.Row) -> int:
    return int(row["wins_a"]) + int(row["wins_b"])


def choose_next_pair(conn: sqlite3.Connection, rng: random.Random) -> tuple[sqlite3.Row, sqlite3.Row, int, int, int]:
    decks = conn.execute(
        """
        SELECT id, owner, name, rel_path, source_path, elo
        FROM decks
        ORDER BY id
        """
    ).fetchall()
    if len(decks) < 2:
        raise ValueError("At least two decks are required to run a matchup")

    decks_by_id = {str(deck["id"]): deck for deck in decks}
    totals = deck_total_matches(conn)
    fewest_total = min(totals.values())
    deck1_candidates = [deck for deck in decks if totals[str(deck["id"])] == fewest_total]
    deck1 = rng.choice(deck1_candidates)

    pair_rows = conn.execute(
        """
        SELECT deck_a_id, deck_b_id, wins_a, wins_b
        FROM matchups
        WHERE deck_a_id = ? OR deck_b_id = ?
        """,
        (deck1["id"], deck1["id"]),
    ).fetchall()
    if not pair_rows:
        raise ValueError(f"Deck {deck1['id']} has no eligible opponents")

    fewest_pair_games = min(pair_total(row) for row in pair_rows)
    opponent_ids = [
        str(row["deck_b_id"]) if row["deck_a_id"] == deck1["id"] else str(row["deck_a_id"])
        for row in pair_rows
        if pair_total(row) == fewest_pair_games
    ]
    fewest_opponent_total = min(totals[opponent_id] for opponent_id in opponent_ids)
    deck2_candidates = [
        decks_by_id[opponent_id]
        for opponent_id in opponent_ids
        if totals[opponent_id] == fewest_opponent_total
    ]
    deck2 = rng.choice(deck2_candidates)
    return deck1, deck2, fewest_total, fewest_pair_games, fewest_opponent_total


def expected_score(rating_a: float, rating_b: float) -> float:
    return 1.0 / (1.0 + 10.0 ** ((rating_b - rating_a) / 400.0))


def apply_single_elo_win(winner_elo: float, loser_elo: float) -> tuple[float, float]:
    expected_winner = expected_score(winner_elo, loser_elo)
    delta = ELO_K * (1.0 - expected_winner)
    return winner_elo + delta, loser_elo - delta


def compute_new_elos(elo_a: float, elo_b: float, wins_a: int, wins_b: int) -> tuple[float, float]:
    current_a = elo_a
    current_b = elo_b
    for _ in range(wins_a):
        current_a, current_b = apply_single_elo_win(current_a, current_b)
    for _ in range(wins_b):
        current_b, current_a = apply_single_elo_win(current_b, current_a)
    return current_a, current_b


def owner_key_for(deck: sqlite3.Row) -> str:
    rel_path = Path(str(deck["rel_path"]))
    if len(rel_path.parts) > 1:
        return normalize(rel_path.parts[0])
    return normalize(str(deck["owner"])) or "unknown"


def as_runner_deck(deck: sqlite3.Row) -> dict[str, str]:
    return {
        "owner_key": owner_key_for(deck),
        "owner": str(deck["owner"]),
        "deck": str(deck["name"]),
        "path": str(deck["source_path"]),
    }


def extract_wins(payload: dict, deck_a_id: str, deck_b_id: str) -> tuple[int, int]:
    wins = payload.get("wins", {})
    if not isinstance(wins, dict):
        raise ValueError("XMage result payload did not contain a wins object")
    wins_a = int(wins.get(deck_a_id, 0) or 0)
    wins_b = int(wins.get(deck_b_id, 0) or 0)
    if wins_a + wins_b <= 0:
        raise ValueError(f"XMage result did not record a winner for {deck_a_id} vs {deck_b_id}")
    return wins_a, wins_b


def run_xmage_for_pair(
    root: Path,
    db_name: str,
    deck_a: sqlite3.Row,
    deck_b: sqlite3.Row,
    args: argparse.Namespace,
    iteration: int,
) -> tuple[dict, float, str]:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    label = (
        f"db_{safe_name(db_name)}_"
        f"{safe_name(str(deck_a['name']))}__vs__{safe_name(str(deck_b['name']))}_"
        f"{timestamp}_{iteration}"
    )

    xmage_dir = Path(args.xmage_dir)
    if not xmage_dir.is_absolute():
        xmage_dir = root / xmage_dir
    env = run_matchup.build_env(root, xmage_dir, args.java_bin, args.javac_bin)
    batch_args = [
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--username",
        args.username,
        "--password",
        args.password,
        "--deck-a",
        str(deck_a["source_path"]),
        "--deck-b",
        str(deck_b["source_path"]),
        "--deck-a-name",
        str(deck_a["id"]),
        "--deck-b-name",
        str(deck_b["id"]),
        "--player-type",
        args.player_type,
        "--ai-profile",
        str(args.ai_profile),
        "--games",
        str(args.games),
        "--wins-needed",
        str(args.wins_needed),
        "--timeout-sec",
        str(args.timeout_sec),
        "--out-json",
        "-",
    ]
    cmd = run_matchup.shell_script_cmd(root / "tools/run_xmage_ai_batch.sh", batch_args)
    started_at = time.perf_counter()
    completed = subprocess.run(
        cmd,
        cwd=str(root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    elapsed_sec = time.perf_counter() - started_at
    output = completed.stdout or ""
    if args.debug:
        print(output, end="")
    if completed.returncode != 0:
        raise subprocess.CalledProcessError(completed.returncode, cmd, output=output)

    marker = "JSON_RESULT: "
    result_line = ""
    for line in output.splitlines():
        if line.startswith(marker):
            result_line = line[len(marker) :].strip()
    if not result_line:
        raise ValueError("XMage runner did not print a JSON_RESULT line")

    payload = json.loads(result_line)
    payload.update(
        {
            "label": label,
            "deck_a_id": deck_a["id"],
            "deck_b_id": deck_b["id"],
            "deck_a_owner": deck_a["owner"],
            "deck_b_owner": deck_b["owner"],
            "deck_a_display": deck_a["name"],
            "deck_b_display": deck_b["name"],
            "deck_a_path": deck_a["source_path"],
            "deck_b_path": deck_b["source_path"],
        }
    )
    return payload, elapsed_sec, output


def record_named_match(
    conn: sqlite3.Connection,
    deck_a: sqlite3.Row,
    deck_b: sqlite3.Row,
    wins_a: int,
    wins_b: int,
    payload: dict,
    result_ref: str,
    debug_ref: str,
) -> dict[str, object]:
    deck_a_id = str(deck_a["id"])
    deck_b_id = str(deck_b["id"])
    left_id, right_id = sorted((deck_a_id, deck_b_id))
    if deck_a_id == left_id:
        add_left = wins_a
        add_right = wins_b
    else:
        add_left = wins_b
        add_right = wins_a

    elo_a_before = float(deck_a["elo"])
    elo_b_before = float(deck_b["elo"])
    elo_a_after, elo_b_after = compute_new_elos(elo_a_before, elo_b_before, wins_a, wins_b)

    if wins_a > wins_b:
        winner_id = deck_a_id
        loser_id = deck_b_id
    elif wins_b > wins_a:
        winner_id = deck_b_id
        loser_id = deck_a_id
    else:
        winner_id = ""
        loser_id = ""

    conn.execute(
        """
        UPDATE matchups
        SET wins_a = wins_a + ?, wins_b = wins_b + ?
        WHERE deck_a_id = ? AND deck_b_id = ?
        """,
        (add_left, add_right, left_id, right_id),
    )
    conn.execute("UPDATE decks SET elo = ? WHERE id = ?", (elo_a_after, deck_a_id))
    conn.execute("UPDATE decks SET elo = ? WHERE id = ?", (elo_b_after, deck_b_id))
    conn.execute(
        """
        INSERT INTO matchup_runs (
            created_at,
            label,
            deck_a_id,
            deck_b_id,
            wins_a,
            wins_b,
            winner_id,
            loser_id,
            elo_a_before,
            elo_b_before,
            elo_a_after,
            elo_b_after,
            games_requested,
            wins_needed,
            result_json,
            debug_log
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(payload.get("generated_at") or datetime.now(UTC).isoformat()),
            str(payload.get("label") or ""),
            deck_a_id,
            deck_b_id,
            wins_a,
            wins_b,
            winner_id,
            loser_id,
            elo_a_before,
            elo_b_before,
            elo_a_after,
            elo_b_after,
            int(payload.get("games_requested", wins_a + wins_b) or 0),
            int(payload.get("wins_needed", 1) or 1),
            result_ref,
            debug_ref,
        ),
    )
    conn.commit()
    return {
        "winner_id": winner_id,
        "loser_id": loser_id,
        "elo_a_before": elo_a_before,
        "elo_b_before": elo_b_before,
        "elo_a_after": elo_a_after,
        "elo_b_after": elo_b_after,
    }


def append_result_log(
    results_path: Path,
    payload: dict,
    wins_a: int,
    wins_b: int,
    summary: dict[str, object],
    elapsed_sec: float,
) -> None:
    results_path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "status": "ok",
        "recorded_at": datetime.now(UTC).isoformat(),
        "label": payload.get("label", ""),
        "deck_a_id": payload.get("deck_a_id", ""),
        "deck_b_id": payload.get("deck_b_id", ""),
        "deck_a": payload.get("deck_a_display", ""),
        "deck_b": payload.get("deck_b_display", ""),
        "wins_a": wins_a,
        "wins_b": wins_b,
        "winner_id": summary.get("winner_id", ""),
        "elo_a_before": summary.get("elo_a_before", 0.0),
        "elo_b_before": summary.get("elo_b_before", 0.0),
        "elo_a_after": summary.get("elo_a_after", 0.0),
        "elo_b_after": summary.get("elo_b_after", 0.0),
        "elapsed_sec": round(elapsed_sec, 3),
        "generated_at": payload.get("generated_at", ""),
        "games_requested": payload.get("games_requested", 0),
        "details": payload.get("details", []),
    }
    with results_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")


def append_error_log(
    results_path: Path,
    deck_a: sqlite3.Row,
    deck_b: sqlite3.Row,
    iteration: int,
    elapsed_sec: float,
    exc: Exception,
) -> None:
    results_path.parent.mkdir(parents=True, exist_ok=True)
    output = getattr(exc, "output", "") or ""
    tail = "\n".join(str(output).splitlines()[-20:])
    if isinstance(exc, subprocess.CalledProcessError):
        error_text = f"runner exited with code {exc.returncode}"
    else:
        error_text = str(exc)
    row = {
        "status": "error",
        "recorded_at": datetime.now(UTC).isoformat(),
        "iteration": iteration,
        "deck_a_id": deck_a["id"],
        "deck_b_id": deck_b["id"],
        "deck_a": deck_a["name"],
        "deck_b": deck_b["name"],
        "elapsed_sec": round(elapsed_sec, 3),
        "error_type": exc.__class__.__name__,
        "error": error_text,
        "output_tail": tail,
    }
    with results_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")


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


def format_composition_card(entry: dict[str, object], scale: float) -> str:
    qty = int(entry["qty"])
    name = str(entry["name"])
    missing = " [missing metadata]" if entry.get("missing_metadata") else ""
    if scale == 1.0:
        return f"{qty}x {name}{missing}"
    return f"{qty}x {name} ({float(entry['qty_per_60']):.1f}/60){missing}"


def composition_breakdown_text(composition: dict[str, object]) -> str:
    scale = float(composition["normalization_factor"])
    category_cards = composition["category_cards"]
    assert isinstance(category_cards, dict)
    lines = [f"{composition['id']} ({composition['name']}) card classifications:"]
    for category in COMPOSITION_CATEGORIES:
        cards = category_cards.get(category, [])
        if not cards:
            continue
        assert isinstance(cards, list)
        formatted_cards = ", ".join(format_composition_card(card, scale) for card in cards)
        lines.append(f"{CATEGORY_LABELS[category]}: {formatted_cards}")
    return "\n".join(lines)


def inspect_database(args: argparse.Namespace) -> None:
    root = repo_root()
    db_path = db_path_for(root, args.name)
    output: dict[str, object] = {"database": str(db_path)}

    with connect_existing(db_path) as conn:
        wants_summary = not args.decks and not args.elo and not args.matchup and args.composition is None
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
            records = deck_win_loss_records(conn)
            output["decks"] = [
                {
                    "id": deck["id"],
                    "owner": deck["owner"],
                    "name": deck["name"],
                    "rel_path": deck["rel_path"],
                    "elo": float(deck["elo"]),
                    "wins": records[str(deck["id"])]["wins"],
                    "losses": records[str(deck["id"])]["losses"],
                    "games": records[str(deck["id"])]["games"],
                }
                for deck in decks
            ]

        if args.elo:
            records = deck_win_loss_records(conn)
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
                    "wins": records[str(row["id"])]["wins"],
                    "losses": records[str(row["id"])]["losses"],
                    "games": records[str(row["id"])]["games"],
                }
                for idx, row in enumerate(rows, start=1)
            ]

        if args.matchup:
            deck_a = resolve_deck(conn, args.matchup[0])
            deck_b = resolve_deck(conn, args.matchup[1])
            output["matchup"] = fetch_matchup(conn, deck_a, deck_b)

        if args.composition is not None:
            if args.composition:
                decks = [resolve_deck(conn, query) for query in args.composition]
            else:
                decks = fetch_decks(conn)
            xmage_dir = Path(args.xmage_dir)
            if not xmage_dir.is_absolute():
                xmage_dir = root / xmage_dir
            card_metadata = load_xmage_card_metadata(root, xmage_dir, find_java(root, args.java_bin))
            output["composition"] = [deck_composition(deck, root, card_metadata) for deck in decks]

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
                ["id", "owner", "deck", "wins", "losses", "games", "path"],
                [
                    [
                        deck["id"],
                        deck["owner"],
                        deck["name"],
                        deck["wins"],
                        deck["losses"],
                        deck["games"],
                        deck["rel_path"],
                    ]
                    for deck in decks
                ],
            )
        )
    if "elo" in output:
        elo_rows = output["elo"]
        assert isinstance(elo_rows, list)
        sections.append(
            table(
                ["rank", "id", "owner", "deck", "elo", "wins", "losses", "games"],
                [
                    [
                        row["rank"],
                        row["id"],
                        row["owner"],
                        row["name"],
                        f"{float(row['elo']):.1f}",
                        row["wins"],
                        row["losses"],
                        row["games"],
                    ]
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
    if "composition" in output:
        compositions = output["composition"]
        assert isinstance(compositions, list)
        color_order = ["white", "blue", "black", "red", "green"]
        sections.append(
            table(
                [
                    "id",
                    "cards",
                    "land/60",
                    "creature/60",
                    "damage/60",
                    "kill/60",
                    "buff/60",
                    "counter/60",
                    "art_ench/60",
                    "walkers/60",
                    "draw/60",
                    "mana/60",
                    "other/60",
                    "colors",
                    "avg_mv",
                    "unknown",
                ],
                [
                    [
                        row["id"],
                        row["total_cards"],
                        f"{row['counts_per_60']['land']:.1f}",
                        f"{row['counts_per_60']['creature']:.1f}",
                        f"{row['counts_per_60']['damage_spell']:.1f}",
                        f"{row['counts_per_60']['kill_creature']:.1f}",
                        f"{row['counts_per_60']['creature_buff_instant']:.1f}",
                        f"{row['counts_per_60']['counterspell']:.1f}",
                        f"{row['counts_per_60']['artifact_enchantment']:.1f}",
                        f"{row['counts_per_60']['planeswalker']:.1f}",
                        f"{row['counts_per_60']['card_advantage']:.1f}",
                        f"{row['counts_per_60']['mana_ramp_fixing']:.1f}",
                        f"{row['counts_per_60']['other']:.1f}",
                        "".join(COLOR_DISPLAY[color] for color in color_order if row["colors"][color]) or "-",
                        f"{row['average_mana_value']:.2f}",
                        len(row["unknown_cards"]),
                    ]
                    for row in compositions
                ],
            )
        )
        if args.composition:
            for row in compositions:
                assert isinstance(row, dict)
                sections.append(composition_breakdown_text(row))

    print("\n\n".join(sections))


def cmd_mk(args: argparse.Namespace) -> None:
    root = repo_root()
    db_path, deck_count, pair_count = create_database(root, args.name, force=args.force)
    print(f"Created database: {db_path}")
    print(f"Decks: {deck_count}")
    print(f"Matchups tracked: {pair_count}")
    print(f"Initial Elo: {INITIAL_ELO:.1f}")


def print_match_update(message: str) -> None:
    print(message, flush=True)


def cmd_run_next(args: argparse.Namespace) -> None:
    if args.iterations < 1:
        raise ValueError("N must be at least 1")

    root = repo_root()
    db_path = db_path_for(root, args.name)
    results_path = db_dir_for(root, args.name) / "results.jsonl"
    rng = random.Random(args.seed) if args.seed is not None else random.Random()

    with connect_existing(db_path) as conn:
        sync_info = sync_current_decklists(conn, root)
        new_decks = sync_info["new_decks"]
        assert isinstance(new_decks, list)
        print_match_update(f"Database: {db_path}")
        print_match_update(f"Results log: {results_path}")
        print_match_update(f"Decks available: {sync_info['deck_count']}")
        if new_decks:
            names = ", ".join(f"{deck.id} ({deck.rel_path})" for deck in new_decks)
            print_match_update(f"Added new decks at Elo {INITIAL_ELO:.1f}: {names}")
        else:
            print_match_update("No new decks to add.")

        for iteration in range(1, args.iterations + 1):
            deck_a, deck_b, deck_a_total, pair_total_before, deck_b_total = choose_next_pair(conn, rng)
            print_match_update("")
            print_match_update(
                f"[{iteration}/{args.iterations}] Selected "
                f"{deck_a['id']} ({deck_a_total} total games) vs "
                f"{deck_b['id']} ({deck_b_total} total games); "
                f"pair has {pair_total_before} games."
            )

            if args.dry_run:
                print_match_update("Dry run: not launching XMage and not updating the database.")
                continue

            iteration_start = time.perf_counter()
            try:
                payload, elapsed_sec, _runner_output = run_xmage_for_pair(
                    root=root,
                    db_name=args.name,
                    deck_a=deck_a,
                    deck_b=deck_b,
                    args=args,
                    iteration=iteration,
                )
                wins_a, wins_b = extract_wins(payload, str(deck_a["id"]), str(deck_b["id"]))
                summary = record_named_match(
                    conn=conn,
                    deck_a=deck_a,
                    deck_b=deck_b,
                    wins_a=wins_a,
                    wins_b=wins_b,
                    payload=payload,
                    result_ref=str(results_path),
                    debug_ref=str(results_path),
                )
                append_result_log(
                    results_path=results_path,
                    payload=payload,
                    wins_a=wins_a,
                    wins_b=wins_b,
                    summary=summary,
                    elapsed_sec=elapsed_sec,
                )
                winner_id = summary["winner_id"] or "tie"
                print_match_update(
                    f"Result: {deck_a['id']} {wins_a}, {deck_b['id']} {wins_b}; "
                    f"winner: {winner_id}; elapsed: {elapsed_sec:.1f}s"
                )
                print_match_update(
                    f"Elo: {deck_a['id']} {summary['elo_a_before']:.1f} -> {summary['elo_a_after']:.1f}; "
                    f"{deck_b['id']} {summary['elo_b_before']:.1f} -> {summary['elo_b_after']:.1f}"
                )
            except Exception as exc:
                elapsed_sec = time.perf_counter() - iteration_start
                if conn.in_transaction:
                    conn.rollback()
                append_error_log(
                    results_path=results_path,
                    deck_a=deck_a,
                    deck_b=deck_b,
                    iteration=iteration,
                    elapsed_sec=elapsed_sec,
                    exc=exc,
                )
                print_match_update(
                    f"Error: {deck_a['id']} vs {deck_b['id']} failed after {elapsed_sec:.1f}s; "
                    f"continuing. See {results_path}"
                )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create and inspect deck matchup databases.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    mk_parser = subparsers.add_parser("mk", help="Create data/dbs/<name>/matchups.sqlite from data/decklists.")
    mk_parser.add_argument("name")
    mk_parser.add_argument("--force", action="store_true", help="Rebuild an existing database with the current decklists.")
    mk_parser.set_defaults(func=cmd_mk)

    inspect_parser = subparsers.add_parser("inspect", help="Inspect a named database.")
    inspect_parser.add_argument("name")
    inspect_parser.add_argument("--decks", "--list-decks", action="store_true", help="List decks in the database.")
    inspect_parser.add_argument("--elo", "--ratings", action="store_true", help="List Elo ratings.")
    inspect_parser.add_argument(
        "--composition",
        "--comp",
        "--cards",
        nargs="*",
        metavar="DECK",
        help="Show deck composition for all decks, or only matching deck ids/names.",
    )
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
    inspect_parser.add_argument("--xmage-dir", default="xmage", help="XMage install directory for card metadata.")
    inspect_parser.add_argument("--java-bin", default="", help="Java executable for reading the XMage card database.")
    inspect_parser.set_defaults(func=inspect_database)

    run_parser = subparsers.add_parser("run-next", help="Run the next scheduled XMage matchups for a named database.")
    run_parser.add_argument("name")
    run_parser.add_argument("iterations", type=int, metavar="N")
    run_parser.add_argument("-debug", "--debug", action="store_true", help="Stream live XMage batch output")
    run_parser.add_argument("--xmage-dir", default="xmage")
    run_parser.add_argument("--games", type=int, default=1)
    run_parser.add_argument("--wins-needed", type=int, default=1)
    run_parser.add_argument("--timeout-sec", type=int, default=300)
    run_parser.add_argument("--host", default="127.0.0.1")
    run_parser.add_argument("--port", type=int, default=17171)
    run_parser.add_argument("--username", default="botmaster")
    run_parser.add_argument("--password", default="password123")
    run_parser.add_argument("--ai-profile", type=int, default=1)
    run_parser.add_argument("--player-type", default="mad")
    run_parser.add_argument("--java-bin", default="")
    run_parser.add_argument("--javac-bin", default="")
    run_parser.add_argument("--seed", type=int, default=None, help="Seed the matchup scheduler RNG.")
    run_parser.add_argument("--dry-run", action="store_true", help="Select matchups without launching XMage or updating results.")
    run_parser.set_defaults(func=cmd_run_next)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except (FileExistsError, FileNotFoundError, RuntimeError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
