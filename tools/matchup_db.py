#!/usr/bin/env python3
import argparse
import csv
import json
import sqlite3
from collections import defaultdict
from pathlib import Path


INITIAL_ELO = 1500.0
ELO_K = 20.0


SCHEMA = """
CREATE TABLE IF NOT EXISTS matchup_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    label TEXT NOT NULL,
    source TEXT NOT NULL,
    deck_a_owner TEXT,
    deck_a_name TEXT NOT NULL,
    deck_a_id TEXT NOT NULL,
    deck_a_path TEXT NOT NULL,
    deck_b_owner TEXT,
    deck_b_name TEXT NOT NULL,
    deck_b_id TEXT NOT NULL,
    deck_b_path TEXT NOT NULL,
    wins_a INTEGER NOT NULL,
    wins_b INTEGER NOT NULL,
    games_requested INTEGER NOT NULL,
    wins_needed INTEGER NOT NULL,
    winner TEXT,
    loser TEXT,
    result_json TEXT NOT NULL,
    debug_log TEXT
);

CREATE INDEX IF NOT EXISTS idx_matchup_runs_created_at
ON matchup_runs(created_at, id);
"""


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def load_payload(result_json: Path) -> dict:
    payload = json.loads(result_json.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected dict payload in {result_json}")
    return payload


def infer_winner(deck_a_id: str, deck_b_id: str, wins_a: int, wins_b: int) -> tuple[str, str]:
    if wins_a > wins_b:
        return deck_a_id, deck_b_id
    if wins_b > wins_a:
        return deck_b_id, deck_a_id
    return "", ""


def record_payload(
    db_path: Path,
    payload: dict,
    result_json: Path,
    debug_log: Path | None = None,
    source: str = "run_matchup",
) -> int:
    deck_a_id = str(payload.get("deck_a_id") or payload.get("deck_a") or "").strip()
    deck_b_id = str(payload.get("deck_b_id") or payload.get("deck_b") or "").strip()
    if not deck_a_id or not deck_b_id:
        raise ValueError("Payload must include deck_a_id/deck_b_id or deck_a/deck_b")

    wins = payload.get("wins", {})
    if not isinstance(wins, dict):
        raise ValueError("Payload wins field must be a dict")

    wins_a = int(wins.get(deck_a_id, wins.get(payload.get("deck_a"), 0)) or 0)
    wins_b = int(wins.get(deck_b_id, wins.get(payload.get("deck_b"), 0)) or 0)
    winner, loser = infer_winner(deck_a_id, deck_b_id, wins_a, wins_b)

    created_at = str(payload.get("generated_at") or "")
    if not created_at:
        raise ValueError("Payload missing generated_at")

    row = (
        created_at,
        str(payload.get("label") or result_json.stem),
        source,
        str(payload.get("deck_a_owner") or ""),
        str(payload.get("deck_a_display") or payload.get("deck_a") or deck_a_id),
        deck_a_id,
        str(payload.get("deck_a_path") or ""),
        str(payload.get("deck_b_owner") or ""),
        str(payload.get("deck_b_display") or payload.get("deck_b") or deck_b_id),
        deck_b_id,
        str(payload.get("deck_b_path") or ""),
        wins_a,
        wins_b,
        int(payload.get("games_requested", wins_a + wins_b) or 0),
        int(payload.get("wins_needed", 1) or 1),
        winner,
        loser,
        str(result_json),
        str(debug_log) if debug_log else "",
    )

    with connect_db(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO matchup_runs (
                created_at,
                label,
                source,
                deck_a_owner,
                deck_a_name,
                deck_a_id,
                deck_a_path,
                deck_b_owner,
                deck_b_name,
                deck_b_id,
                deck_b_path,
                wins_a,
                wins_b,
                games_requested,
                wins_needed,
                winner,
                loser,
                result_json,
                debug_log
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            row,
        )
        conn.commit()
        return int(cur.lastrowid)


def fetch_rows(db_path: Path) -> list[sqlite3.Row]:
    with connect_db(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT *
            FROM matchup_runs
            ORDER BY created_at, id
            """
        ).fetchall()
    return rows


def compute_elo(rows: list[sqlite3.Row]) -> list[dict[str, object]]:
    ratings: dict[str, float] = defaultdict(lambda: INITIAL_ELO)
    stats: dict[str, dict[str, object]] = {}

    def ensure(deck_id: str, name: str, owner: str) -> dict[str, object]:
        row = stats.get(deck_id)
        if row is None:
            row = {
                "deck_id": deck_id,
                "deck": name,
                "owner": owner,
                "elo": INITIAL_ELO,
                "game_wins": 0,
                "game_losses": 0,
                "matches": 0,
            }
            stats[deck_id] = row
        else:
            if name:
                row["deck"] = name
            if owner:
                row["owner"] = owner
        return row

    for row in rows:
        a = ensure(row["deck_a_id"], row["deck_a_name"], row["deck_a_owner"] or "")
        b = ensure(row["deck_b_id"], row["deck_b_name"], row["deck_b_owner"] or "")
        wins_a = int(row["wins_a"])
        wins_b = int(row["wins_b"])
        a["game_wins"] += wins_a
        a["game_losses"] += wins_b
        b["game_wins"] += wins_b
        b["game_losses"] += wins_a
        a["matches"] += 1
        b["matches"] += 1

        for _ in range(wins_a):
            ra = ratings[row["deck_a_id"]]
            rb = ratings[row["deck_b_id"]]
            expected_a = 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))
            ratings[row["deck_a_id"]] = ra + ELO_K * (1.0 - expected_a)
            ratings[row["deck_b_id"]] = rb - ELO_K * (1.0 - expected_a)

        for _ in range(wins_b):
            ra = ratings[row["deck_b_id"]]
            rb = ratings[row["deck_a_id"]]
            expected_b = 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))
            ratings[row["deck_b_id"]] = ra + ELO_K * (1.0 - expected_b)
            ratings[row["deck_a_id"]] = rb - ELO_K * (1.0 - expected_b)

    output = []
    for deck_id, row in stats.items():
        row["elo"] = ratings[deck_id]
        output.append(row)

    output.sort(
        key=lambda item: (
            float(item["elo"]),
            int(item["game_wins"]) - int(item["game_losses"]),
            int(item["game_wins"]),
        ),
        reverse=True,
    )
    return output


def write_reports(db_path: Path, output_dir: Path) -> tuple[Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = fetch_rows(db_path)
    elo_rows = compute_elo(rows)

    runs_tsv = output_dir / "matchup_runs.tsv"
    with runs_tsv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(
            [
                "id",
                "created_at",
                "label",
                "source",
                "deck_a_owner",
                "deck_a_name",
                "deck_a_id",
                "deck_b_owner",
                "deck_b_name",
                "deck_b_id",
                "wins_a",
                "wins_b",
                "winner",
                "loser",
                "result_json",
                "debug_log",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["id"],
                    row["created_at"],
                    row["label"],
                    row["source"],
                    row["deck_a_owner"],
                    row["deck_a_name"],
                    row["deck_a_id"],
                    row["deck_b_owner"],
                    row["deck_b_name"],
                    row["deck_b_id"],
                    row["wins_a"],
                    row["wins_b"],
                    row["winner"],
                    row["loser"],
                    row["result_json"],
                    row["debug_log"],
                ]
            )

    elo_tsv = output_dir / "current_elo.tsv"
    with elo_tsv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["rank", "owner", "deck", "deck_id", "elo", "game_wins", "game_losses", "matches"])
        for idx, row in enumerate(elo_rows, start=1):
            writer.writerow(
                [
                    idx,
                    row["owner"],
                    row["deck"],
                    row["deck_id"],
                    f"{float(row['elo']):.1f}",
                    row["game_wins"],
                    row["game_losses"],
                    row["matches"],
                ]
            )

    elo_json = output_dir / "current_elo.json"
    elo_json.write_text(json.dumps({"rows": elo_rows}, indent=2) + "\n", encoding="utf-8")
    return runs_tsv, elo_tsv, elo_json


def cmd_record(args: argparse.Namespace) -> None:
    payload = load_payload(Path(args.result_json))
    record_payload(
        db_path=Path(args.db),
        payload=payload,
        result_json=Path(args.result_json),
        debug_log=Path(args.debug_log) if args.debug_log else None,
        source=args.source,
    )
    runs_tsv, elo_tsv, elo_json = write_reports(Path(args.db), Path(args.output_dir))
    print(f"Recorded matchup in {args.db}")
    print(f"- runs: {runs_tsv}")
    print(f"- elo_tsv: {elo_tsv}")
    print(f"- elo_json: {elo_json}")


def cmd_report(args: argparse.Namespace) -> None:
    runs_tsv, elo_tsv, elo_json = write_reports(Path(args.db), Path(args.output_dir))
    print(f"Rebuilt reports from {args.db}")
    print(f"- runs: {runs_tsv}")
    print(f"- elo_tsv: {elo_tsv}")
    print(f"- elo_json: {elo_json}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Store XMage matchup results in SQLite and rebuild Elo reports.")
    subparsers = parser.add_subparsers(dest="command", required=False)

    record_parser = subparsers.add_parser("record", help="Record one result JSON and refresh reports.")
    record_parser.add_argument("--result-json", required=True)
    record_parser.add_argument("--db", default="data/matchup_history/matchups.sqlite")
    record_parser.add_argument("--output-dir", default="data/matchup_history")
    record_parser.add_argument("--debug-log", default="")
    record_parser.add_argument("--source", default="run_matchup")
    record_parser.set_defaults(func=cmd_record)

    report_parser = subparsers.add_parser("report", help="Rebuild reports from the SQLite store.")
    report_parser.add_argument("--db", default="data/matchup_history/matchups.sqlite")
    report_parser.add_argument("--output-dir", default="data/matchup_history")
    report_parser.set_defaults(func=cmd_report)

    args = parser.parse_args()
    if not getattr(args, "command", None):
        args = parser.parse_args(["report"])
    args.func(args)


if __name__ == "__main__":
    main()
