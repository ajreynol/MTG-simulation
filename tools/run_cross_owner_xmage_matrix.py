#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_ANDREW_DECKS = ["Counterspell", "Dark Ritual", "Power Surge", "Giants", "Thallid"]
NS = {"a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def bash_path(path: Path | str) -> str:
    value = str(path)
    if os.name != "nt":
        return value
    resolved = Path(value)
    try:
        value = str(resolved.resolve())
    except OSError:
        value = str(resolved)
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", value)
    if match:
        drive = match.group(1).lower()
        rest = match.group(2).replace("\\", "/")
        return f"/{drive}/{rest}"
    return value.replace("\\", "/")


def find_bash() -> str:
    bash = shutil.which("bash")
    if bash:
        return bash
    for candidate in (
        Path("C:/Program Files/Git/bin/bash.exe"),
        Path("C:/Program Files/Git/usr/bin/bash.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError("bash not found. Install Git Bash or run ./install_deps.sh from a shell that provides bash.")


def shell_script_cmd(script: Path, args: list[str]) -> list[str]:
    if os.name != "nt":
        return [str(script), *args]
    return [find_bash(), bash_path(script), *args]


def normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "deck"


def make_deck_id(owner: str, deck: str) -> str:
    return deck


def parse_rating_workbook(path: Path) -> list[dict[str, object]]:
    with zipfile.ZipFile(path) as book:
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))

    rows = []
    sheet_data = sheet.find("a:sheetData", NS)
    if sheet_data is None:
        return rows

    header_map: dict[str, str] = {}
    for row in sheet_data.findall("a:row", NS):
        values = {}
        for cell in row.findall("a:c", NS):
            ref = cell.attrib.get("r", "")
            col = re.match(r"[A-Z]+", ref)
            if not col:
                continue
            key = col.group(0)
            if cell.attrib.get("t") == "inlineStr":
                text_node = cell.find(".//a:t", NS)
                values[key] = "" if text_node is None or text_node.text is None else text_node.text
            else:
                value_node = cell.find("a:v", NS)
                values[key] = "" if value_node is None or value_node.text is None else value_node.text
        if not values:
            continue
        if values.get("A") == "Rank":
            header_map = {col: str(value).strip() for col, value in values.items() if str(value).strip()}
            continue
        by_header = {header_map.get(col, col): value for col, value in values.items()}
        rows.append(
            {
                "rank": int(by_header.get("Rank", values.get("A", "0")) or 0),
                "owner": str(by_header.get("Owner", "") or ""),
                "deck": str(by_header.get("Deck", by_header.get("B", "")) or ""),
                "elo": float(by_header.get("Elo", values.get("C", "0")) or 0),
                "game_win_pct": float(by_header.get("Game %", values.get("F", "0")) or 0),
                "adj_game_win_pct": float(by_header.get("Adj %", values.get("G", "0")) or 0),
            }
        )
    return rows


def find_deck_file(deck_name: str, source_dir: Path) -> Path:
    exact = source_dir / f"{deck_name}.txt"
    if exact.exists():
        return exact

    wanted = normalize_name(deck_name)
    matches = [path for path in source_dir.glob("*.txt") if normalize_name(path.stem) == wanted]
    if not matches:
        raise FileNotFoundError(f"Could not find deck '{deck_name}' in {source_dir}")
    if len(matches) > 1:
        joined = ", ".join(path.name for path in matches)
        raise ValueError(f"Multiple decks matched '{deck_name}' in {source_dir}: {joined}")
    return matches[0]


def parse_deck_line(line: str):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    prefix = re.match(r"^\s*(\d+)\s*x?\s+(.+?)\s*$", line, flags=re.IGNORECASE)
    if prefix:
        return prefix.group(2).strip(), int(prefix.group(1))
    suffix = re.match(r"^\s*(.+?)\s+x(\d+)\s*$", line, flags=re.IGNORECASE)
    if suffix:
        return suffix.group(1).strip(), int(suffix.group(2))
    return line, 1


def deck_size(path: Path) -> int:
    total = 0
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parsed = parse_deck_line(raw)
        if not parsed:
            continue
        _, qty = parsed
        total += qty
    return total


def stage_decks(
    run_dir: Path,
    my_source_dir: Path,
    andrew_source_dir: Path,
    my_rank_rows: list[dict[str, object]],
    andrew_decks: list[str],
    my_count: int,
    my_owner: str,
    andrew_owner: str,
    my_decks: list[str] | None,
) -> tuple[list[dict[str, object]], list[dict[str, object]], Path]:
    source_dir = run_dir / "source_decks"
    source_dir.mkdir(parents=True, exist_ok=True)

    my_selected = []
    if my_decks:
        row_by_key = {
            normalize_name(str(row["deck"])): row
            for row in my_rank_rows
            if not row.get("owner") or row.get("owner") == my_owner
        }
        chosen_rows = []
        for deck_name in my_decks:
            row = row_by_key.get(normalize_name(deck_name), {})
            chosen_rows.append(
                {
                    "rank": int(row.get("rank", 0) or 0),
                    "deck": deck_name,
                    "elo": float(row.get("elo", 1500.0) or 1500.0),
                    "adj_game_win_pct": float(row.get("adj_game_win_pct", 0.5) or 0.5),
                }
            )
    else:
        eligible_rows = [row for row in my_rank_rows if not row.get("owner") or row.get("owner") == my_owner]
        chosen_rows = eligible_rows[:my_count]

    for row in chosen_rows:
        source_path = find_deck_file(str(row["deck"]), my_source_dir)
        staged_name = f"robert__{source_path.stem}.txt"
        staged_path = source_dir / staged_name
        shutil.copy2(source_path, staged_path)
        my_selected.append(
            {
                "owner": my_owner,
                "deck": source_path.stem,
                "deck_id": make_deck_id(my_owner, source_path.stem),
                "rank": int(row.get("rank", 0) or 0),
                "elo": float(row.get("elo", 1500.0) or 1500.0),
                "adj_game_win_pct": float(row.get("adj_game_win_pct", 0.5) or 0.5),
                "source_path": str(source_path),
                "staged_path": str(staged_path),
                "deck_size": deck_size(source_path),
            }
        )

    andrew_selected = []
    for deck_name in andrew_decks:
        source_path = find_deck_file(deck_name, andrew_source_dir)
        staged_name = f"andrew__{source_path.stem}.txt"
        staged_path = source_dir / staged_name
        shutil.copy2(source_path, staged_path)
        andrew_selected.append(
            {
                "owner": andrew_owner,
                "deck": source_path.stem,
                "deck_id": make_deck_id(andrew_owner, source_path.stem),
                "source_path": str(source_path),
                "staged_path": str(staged_path),
                "deck_size": deck_size(source_path),
            }
        )

    return my_selected, andrew_selected, source_dir


def export_decks(root: Path, source_dir: Path, export_dir: Path, min_size: int) -> None:
    cmd = [
        sys.executable,
        str(root / "tools/xmage_phase1.py"),
        "export-decks",
        "--source-dir",
        str(source_dir),
        "--out-dir",
        str(export_dir),
        "--fill-basics",
        "--min-size",
        str(min_size),
    ]
    subprocess.run(cmd, cwd=str(root), check=True)


def compute_sos(deck_ids, wins, losses, head):
    pct = {}
    totals = {}
    for deck in deck_ids:
        total = wins[deck] + losses[deck]
        totals[deck] = total
        pct[deck] = (wins[deck] / total) if total > 0 else 0.0

    sos = {}
    for deck in deck_ids:
        total = totals[deck]
        if total == 0:
            sos[deck] = 0.0
            continue
        weighted = 0.0
        for opp, wl in head[deck].items():
            games = wl[0] + wl[1]
            weighted += pct[opp] * games
        sos[deck] = weighted / total
    return pct, sos


def write_reports(run_dir: Path, deck_rows, wins, losses, head, pair_rows):
    deck_ids = list(deck_rows)
    pct, sos = compute_sos(deck_ids, wins, losses, head)
    standings = sorted(deck_ids, key=lambda deck_id: (pct[deck_id], wins[deck_id]), reverse=True)

    standings_path = run_dir / "standings.tsv"
    with standings_path.open("w", encoding="utf-8") as handle:
        handle.write("owner\tdeck\tdeck_id\twins\tlosses\twin_pct\tsos\n")
        for deck_id in standings:
            row = deck_rows[deck_id]
            handle.write(
                f"{row['owner']}\t{row['deck']}\t{deck_id}\t{wins[deck_id]}\t{losses[deck_id]}"
                f"\t{pct[deck_id] * 100:.4f}\t{sos[deck_id]:.6f}\n"
            )

    head_path = run_dir / "head_to_head.tsv"
    with head_path.open("w", encoding="utf-8") as handle:
        handle.write(
            "my_owner\tmy_deck\tmy_deck_id\tandrew_owner\tandrew_deck\tandrew_deck_id\tmy_wins\tandrew_wins\tresult_json\n"
        )
        for row in pair_rows:
            handle.write(
                f"{row['my_owner']}\t{row['my_deck']}\t{row['my_deck_id']}\t"
                f"{row['andrew_owner']}\t{row['andrew_deck']}\t{row['andrew_deck_id']}\t"
                f"{row['my_wins']}\t{row['andrew_wins']}\t{row['result_json']}\n"
            )

    return standings_path, head_path


def run_matrix(
    root: Path,
    run_dir: Path,
    export_dir: Path,
    my_selected: list[dict[str, object]],
    andrew_selected: list[dict[str, object]],
    args,
):
    xmage_dir = Path(args.xmage_dir)
    if not xmage_dir.is_absolute():
        xmage_dir = root / xmage_dir
    root_value = bash_path(root) if os.name == "nt" else str(root)
    xmage_value = bash_path(xmage_dir) if os.name == "nt" else str(xmage_dir)
    env = {
        **dict(os.environ),
        "ROOT_DIR": root_value,
        "XMAGE_DIR": xmage_value,
        "XMAGE_SERVER_DIR": f"{xmage_value}/mage-server",
        "MAGE_CLIENT_LIB": f"{xmage_value}/mage-client/lib",
    }
    if args.java_bin:
        env["JAVA_BIN"] = args.java_bin
    if args.javac_bin:
        env["JAVAC_BIN"] = args.javac_bin

    match_dir = run_dir / "matchups"
    match_dir.mkdir(parents=True, exist_ok=True)
    wins = defaultdict(int)
    losses = defaultdict(int)
    head = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    failures = []
    pair_rows = []
    deck_rows = {row["deck_id"]: row for row in [*my_selected, *andrew_selected]}

    for my_row in my_selected:
        my_export = export_dir / Path(my_row["staged_path"]).name
        for andrew_row in andrew_selected:
            andrew_export = export_dir / Path(andrew_row["staged_path"]).name
            out_json = match_dir / f"{safe_name(my_row['deck'])}__vs__{safe_name(andrew_row['deck'])}.json"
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
                str(my_export),
                "--deck-b",
                str(andrew_export),
                "--deck-a-name",
                my_row["deck_id"],
                "--deck-b-name",
                andrew_row["deck_id"],
                "--player-type",
                args.player_type,
                "--ai-profile",
                str(args.ai_profile),
                "--games",
                str(args.games_per_pair),
                "--wins-needed",
                str(args.wins_needed),
                "--timeout-sec",
                str(args.timeout_sec),
                "--out-json",
                str(out_json),
            ]
            cmd = shell_script_cmd(root / "tools/run_xmage_ai_batch.sh", batch_args)
            try:
                subprocess.run(cmd, cwd=str(root), check=True, env=env)
                payload = json.loads(out_json.read_text(encoding="utf-8"))
                payload["deck_a_id"] = my_row["deck_id"]
                payload["deck_b_id"] = andrew_row["deck_id"]
                payload["deck_a_owner"] = my_row["owner"]
                payload["deck_b_owner"] = andrew_row["owner"]
                payload["deck_a_display"] = my_row["deck"]
                payload["deck_b_display"] = andrew_row["deck"]
                out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

                my_wins = int(payload.get("wins", {}).get(my_row["deck_id"], 0))
                andrew_wins = int(payload.get("wins", {}).get(andrew_row["deck_id"], 0))
                wins[my_row["deck_id"]] += my_wins
                losses[my_row["deck_id"]] += andrew_wins
                wins[andrew_row["deck_id"]] += andrew_wins
                losses[andrew_row["deck_id"]] += my_wins
                head[my_row["deck_id"]][andrew_row["deck_id"]][0] += my_wins
                head[my_row["deck_id"]][andrew_row["deck_id"]][1] += andrew_wins
                head[andrew_row["deck_id"]][my_row["deck_id"]][0] += andrew_wins
                head[andrew_row["deck_id"]][my_row["deck_id"]][1] += my_wins
                pair_rows.append(
                    {
                        "my_owner": my_row["owner"],
                        "my_deck": my_row["deck"],
                        "my_deck_id": my_row["deck_id"],
                        "andrew_owner": andrew_row["owner"],
                        "andrew_deck": andrew_row["deck"],
                        "andrew_deck_id": andrew_row["deck_id"],
                        "my_wins": my_wins,
                        "andrew_wins": andrew_wins,
                        "result_json": str(out_json),
                    }
                )
            except subprocess.CalledProcessError as exc:
                failures.append(
                    {
                        "my_deck": my_row["deck"],
                        "andrew_deck": andrew_row["deck"],
                        "error": str(exc),
                        "result_json": str(out_json),
                    }
                )

    return wins, losses, head, pair_rows, failures, deck_rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a cross-owner real XMage matrix using Robert top decks and Andrew decks.")
    parser.add_argument("--label", default="", help="Output label")
    parser.add_argument("--ratings-workbook", default="magic-stats/magic-ratings-xmage-only.xlsx")
    parser.add_argument("--my-source-dir", default="data/decklists/robert")
    parser.add_argument("--andrew-source-dir", default="data/decklists/andrew")
    parser.add_argument("--my-count", type=int, default=5)
    parser.add_argument("--my-decks", nargs="+", default=[])
    parser.add_argument("--my-owner", default="Robert")
    parser.add_argument("--andrew-owner", default="Andrew")
    parser.add_argument("--andrew-decks", nargs="+", default=DEFAULT_ANDREW_DECKS)
    parser.add_argument("--output-root", default="data/xmage_phase1/cross_owner")
    parser.add_argument("--xmage-dir", default="xmage")
    parser.add_argument("--games-per-pair", type=int, default=10)
    parser.add_argument("--wins-needed", type=int, default=1)
    parser.add_argument("--timeout-sec", type=int, default=300)
    parser.add_argument("--min-size", type=int, default=60)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=17171)
    parser.add_argument("--username", default="botmaster")
    parser.add_argument("--password", default="password123")
    parser.add_argument("--ai-profile", type=int, default=1)
    parser.add_argument("--player-type", default="mad")
    parser.add_argument("--java-bin", default="")
    parser.add_argument("--javac-bin", default="")
    args = parser.parse_args()

    root = Path.cwd()
    label = args.label or datetime.now(UTC).strftime("cross_owner_xmage_%Y%m%d_%H%M%S")
    run_dir = root / args.output_root / label
    run_dir.mkdir(parents=True, exist_ok=False)
    export_dir = run_dir / "exported_decks"

    ratings = parse_rating_workbook(root / args.ratings_workbook)
    my_selected, andrew_selected, source_dir = stage_decks(
        run_dir=run_dir,
        my_source_dir=root / args.my_source_dir,
        andrew_source_dir=root / args.andrew_source_dir,
        my_rank_rows=ratings,
        andrew_decks=args.andrew_decks,
        my_count=args.my_count,
        my_owner=args.my_owner,
        andrew_owner=args.andrew_owner,
        my_decks=args.my_decks or None,
    )
    export_decks(root=root, source_dir=source_dir, export_dir=export_dir, min_size=args.min_size)

    manifest = {
        "label": label,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "ratings_workbook": str(root / args.ratings_workbook),
        "my_selected": my_selected,
        "andrew_selected": andrew_selected,
        "source_dir": str(source_dir),
        "export_dir": str(export_dir),
        "xmage_dir": str(Path(args.xmage_dir).resolve()),
        "games_per_pair": args.games_per_pair,
    }
    manifest_path = run_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    wins, losses, head, pair_rows, failures, deck_rows = run_matrix(
        root=root,
        run_dir=run_dir,
        export_dir=export_dir,
        my_selected=my_selected,
        andrew_selected=andrew_selected,
        args=args,
    )
    standings_path, head_path = write_reports(run_dir, deck_rows, wins, losses, head, pair_rows)

    summary = {
        "label": label,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "manifest": str(manifest_path),
        "standings_tsv": str(standings_path),
        "head_to_head_tsv": str(head_path),
        "pair_results": pair_rows,
        "failures": failures,
    }
    summary_path = run_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print(f"Cross-owner XMage matrix run dir: {run_dir}")
    print(f"- manifest: {manifest_path}")
    print(f"- standings: {standings_path}")
    print(f"- head-to-head: {head_path}")
    print(f"- failures: {len(failures)}")
    print(f"- summary: {summary_path}")


if __name__ == "__main__":
    main()
