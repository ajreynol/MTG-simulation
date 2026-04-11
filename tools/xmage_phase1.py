#!/usr/bin/env python3
import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

PHASE1_DIR = Path("data/xmage_phase1")
DEFAULT_EXPORT_DIR = PHASE1_DIR / "decks"
DEFAULT_MANIFEST = PHASE1_DIR / "run_manifest.json"
BASIC_LANDS = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes"}
QTY_PREFIX = re.compile(r"^\s*(\d+)\s*x?\s+(.+?)\s*$", re.IGNORECASE)
QTY_SUFFIX = re.compile(r"^\s*(.+?)\s+x(\d+)\s*$", re.IGNORECASE)
PRINTING_SUFFIX = re.compile(r"^\s*(.+?)\s+\([A-Za-z0-9]+\)\s+[A-Za-z0-9]+\s*$")
TRAILING_MARKER = re.compile(r"\s+\*[A-Za-z]+\*\s*$")
WINNER_PATTERNS = [
    re.compile(r"(?i)\bwinner\s*[:=]\s*(?P<winner>[^,;]+)"),
    re.compile(r"(?i)^(?P<winner>.+?)\s+has won the game"),
    re.compile(r"(?i)^(?P<winner>.+?)\s+wins the game"),
    re.compile(r"(?i)game\s+\d+.*\bwon by\b\s*(?P<winner>[^,;]+)"),
]
COLOR_HINTS = {
    "forest": "Green",
    "mountain": "Red",
    "plains": "White",
    "swamp": "Black",
    "island": "Blue",
    "goblin": "Red",
    "dragon": "Red",
    "shock": "Red",
    "lightning": "Red",
    "elf": "Green",
    "growth": "Green",
    "vines": "Green",
    "conclave": "White",
    "spectral": "White",
    "healer": "White",
}
BASIC_BY_COLOR = {
    "Green": "Forest",
    "Red": "Mountain",
    "White": "Plains",
    "Black": "Swamp",
    "Blue": "Island",
}


def normalize_card_name(name: str) -> str:
    cleaned = TRAILING_MARKER.sub("", name.strip())
    matched = PRINTING_SUFFIX.match(cleaned)
    if matched:
        return matched.group(1).strip()
    return cleaned


def parse_deck_line(line: str):
    line = line.strip()
    if not line or line.startswith("#"):
        return None

    matched = QTY_PREFIX.match(line)
    if matched:
        return normalize_card_name(matched.group(2)), int(matched.group(1))

    matched = QTY_SUFFIX.match(line)
    if matched:
        return normalize_card_name(matched.group(1)), int(matched.group(2))

    return normalize_card_name(line), 1


def load_deck(path: Path) -> dict[str, int]:
    totals: dict[str, int] = {}
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parsed = parse_deck_line(raw)
        if not parsed:
            continue
        name, qty = parsed
        totals[name] = totals.get(name, 0) + qty
    return totals


def infer_fill_basic(cards: dict[str, int]) -> str:
    # Prefer existing basics if present; otherwise infer from color hints in card names.
    for basic in ("Forest", "Mountain", "Plains", "Swamp", "Island", "Wastes"):
        if cards.get(basic, 0) > 0:
            return basic

    color_scores = defaultdict(int)
    for card, qty in cards.items():
        lowered = card.lower()
        for token, color in COLOR_HINTS.items():
            if token in lowered:
                color_scores[color] += qty
    if not color_scores:
        return "Forest"

    dominant = max(color_scores.items(), key=lambda item: item[1])[0]
    return BASIC_BY_COLOR.get(dominant, "Forest")


def run_doctor(args) -> int:
    print("XMage Phase 1 Doctor")
    ok = True

    try:
        completed = subprocess.run(
            ["java", "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            text=True,
        )
        version_line = (completed.stderr or completed.stdout).splitlines()[0]
        print(f"- Java: OK ({version_line})")
    except Exception as exc:
        print(f"- Java: MISSING ({exc})")
        ok = False

    source_dir = Path(args.source_dir)
    if source_dir.exists():
        deck_files = sorted(source_dir.glob("*.txt"))
        print(f"- Deck source: OK ({len(deck_files)} deck file(s) at {source_dir})")
    else:
        print(f"- Deck source: MISSING ({source_dir})")
        ok = False

    if args.xmage_jar:
        jar = Path(args.xmage_jar)
        if jar.exists():
            print(f"- XMage jar: OK ({jar})")
        else:
            print(f"- XMage jar: NOT FOUND ({jar})")
            ok = False
    else:
        print("- XMage jar: not provided (use --xmage-jar)")

    if args.server_log:
        server_log = Path(args.server_log)
        if server_log.exists():
            log_text = server_log.read_text(encoding="utf-8", errors="ignore")
            lines = log_text.splitlines()
            latest_start = -1
            for idx, line in enumerate(lines):
                if "Starting MAGE SERVER version" in line:
                    latest_start = idx
            active_lines = lines[latest_start:] if latest_start >= 0 else lines
            active_text = "\n".join(active_lines)

            pgl_status = ""
            sgh_status = ""
            for line in active_lines:
                if "Data collectors: printGameLogs -" in line:
                    pgl_status = line.split("Data collectors: printGameLogs -", 1)[1].strip().lower()
                if "Data collectors: saveGameHistory -" in line:
                    sgh_status = line.split("Data collectors: saveGameHistory -", 1)[1].strip().lower()

            pgl_enabled = pgl_status.startswith("enabled")
            sgh_enabled = sgh_status.startswith("enabled")
            print(
                "- Data collectors: "
                f"printGameLogs={'enabled' if pgl_enabled else 'disabled'}, "
                f"saveGameHistory={'enabled' if sgh_enabled else 'disabled'}"
            )
            if not (pgl_enabled or sgh_enabled):
                ok = False

            if "No native library found for os.name=Mac, os.arch=aarch64" in active_text:
                print("- XMage startup: FAILED (SQLite native library error; use bundled Java 8)")
                ok = False
        else:
            print(f"- Server log: NOT FOUND ({server_log})")
            ok = False

    phase1_dir = Path(args.phase1_dir)
    phase1_dir.mkdir(parents=True, exist_ok=True)
    print(f"- Phase1 dir: OK ({phase1_dir})")

    if ok:
        print("Doctor status: PASS")
        return 0
    print("Doctor status: FAIL")
    return 1


def run_export_decks(args) -> int:
    source_dir = Path(args.source_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    deck_files = sorted(source_dir.glob("*.txt"))
    if not deck_files:
        print(f"No deck files found in {source_dir}")
        return 1

    for deck_file in deck_files:
        cards = load_deck(deck_file)
        total = sum(cards.values())
        fill_added = 0
        if args.fill_basics and total < args.min_size:
            fill_added = args.min_size - total
            fill_basic = infer_fill_basic(cards)
            cards[fill_basic] = cards.get(fill_basic, 0) + fill_added
            total = sum(cards.values())

        out_path = out_dir / deck_file.name
        lines = [f"{qty} {name}" for name, qty in sorted(cards.items(), key=lambda item: item[0].lower())]
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(
            f"- {deck_file.stem}: wrote {out_path} "
            f"(cards={total}, unique={len(cards)}, basics_added={fill_added})"
        )

    return 0


def run_build_manifest(args) -> int:
    phase1_dir = Path(args.phase1_dir)
    phase1_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest)

    run = {
        "phase": "phase1",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "xmage": {
            "server_jar": args.xmage_jar or "",
            "notes": "Phase 1 single matchup validation run",
        },
        "match": {
            "deck_a": args.deck_a,
            "deck_b": args.deck_b,
            "games": args.games,
            "seed": args.seed,
            "best_of": args.best_of,
        },
        "aliases": {
            "player1": args.deck_a,
            "player2": args.deck_b,
            args.deck_a: args.deck_a,
            args.deck_b: args.deck_b,
        },
    }
    manifest_path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote manifest: {manifest_path}")
    return 0


def normalize_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def map_winner(raw_winner: str, aliases: dict[str, str], deck_a: str, deck_b: str) -> str:
    cleaned = raw_winner.strip().strip(".:;")
    alias_map = {normalize_key(k): v for k, v in aliases.items()}
    key = normalize_key(cleaned)
    if key in alias_map:
        return alias_map[key]

    if normalize_key(deck_a) in key:
        return deck_a
    if normalize_key(deck_b) in key:
        return deck_b
    return cleaned


def run_parse_log(args) -> int:
    log_path = Path(args.log_file)
    if not log_path.exists():
        print(f"Log file not found: {log_path}")
        return 1

    deck_a = args.deck_a
    deck_b = args.deck_b
    aliases: dict[str, str] = {}
    if args.manifest:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        deck_a = deck_a or manifest["match"]["deck_a"]
        deck_b = deck_b or manifest["match"]["deck_b"]
        aliases.update(manifest.get("aliases", {}))

    if not deck_a or not deck_b:
        print("Need deck names via --deck-a/--deck-b or --manifest")
        return 1

    wins = defaultdict(int)
    parsed_games = []
    for line_no, line in enumerate(log_path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
        for pattern in WINNER_PATTERNS:
            matched = pattern.search(line)
            if not matched:
                continue
            raw = matched.group("winner")
            winner = map_winner(raw, aliases, deck_a, deck_b)
            wins[winner] += 1
            parsed_games.append({"line": line_no, "winner": winner, "raw": raw})
            break

    total = sum(wins.values())
    print("Phase1 Parsed Match Summary")
    print(f"- log_file: {log_path}")
    print(f"- parsed_games: {total}")
    print(f"- {deck_a}: {wins[deck_a]} win(s)")
    print(f"- {deck_b}: {wins[deck_b]} win(s)")

    if args.out_json:
        out_path = Path(args.out_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "deck_a": deck_a,
            "deck_b": deck_b,
            "wins": dict(wins),
            "games_parsed": total,
            "entries": parsed_games,
        }
        out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"- wrote_summary: {out_path}")

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="XMage Phase 1 helper (setup, deck prep, log parsing)")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="Check local prerequisites for phase 1")
    doctor.add_argument("--source-dir", default="data/decklists", help="Raw decklist directory")
    doctor.add_argument("--phase1-dir", default=str(PHASE1_DIR), help="Phase 1 working directory")
    doctor.add_argument("--xmage-jar", default="", help="Path to XMage server jar (optional)")
    doctor.add_argument("--server-log", default="", help="Optional mageserver.log path to verify collectors")

    export = sub.add_parser("export-decks", help="Normalize/export decklists for XMage runs")
    export.add_argument("--source-dir", default="data/decklists", help="Raw decklist directory")
    export.add_argument("--out-dir", default=str(DEFAULT_EXPORT_DIR), help="Output deck directory")
    export.add_argument("--min-size", type=int, default=60, help="Target minimum deck size")
    export.add_argument("--fill-basics", action="store_true", help="Auto-fill basics up to --min-size")

    manifest = sub.add_parser("build-manifest", help="Create phase1 run manifest")
    manifest.add_argument("--phase1-dir", default=str(PHASE1_DIR), help="Phase 1 working directory")
    manifest.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="Manifest output file")
    manifest.add_argument("--deck-a", required=True, help="Deck A name")
    manifest.add_argument("--deck-b", required=True, help="Deck B name")
    manifest.add_argument("--games", type=int, default=20, help="Number of games to run")
    manifest.add_argument("--best-of", type=int, default=1, help="Best-of setting (1 or 3)")
    manifest.add_argument("--seed", type=int, default=42, help="Deterministic seed")
    manifest.add_argument("--xmage-jar", default="", help="XMage server jar path")

    parse = sub.add_parser("parse-log", help="Parse XMage match log into win/loss summary")
    parse.add_argument("--log-file", required=True, help="Path to XMage log file")
    parse.add_argument("--manifest", default="", help="Optional manifest for deck names/aliases")
    parse.add_argument("--deck-a", default="", help="Deck A (if manifest not provided)")
    parse.add_argument("--deck-b", default="", help="Deck B (if manifest not provided)")
    parse.add_argument("--out-json", default="", help="Optional JSON summary output path")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "doctor":
        raise SystemExit(run_doctor(args))
    if args.command == "export-decks":
        raise SystemExit(run_export_decks(args))
    if args.command == "build-manifest":
        raise SystemExit(run_build_manifest(args))
    if args.command == "parse-log":
        raise SystemExit(run_parse_log(args))

    parser.error(f"Unsupported command: {args.command}")


if __name__ == "__main__":
    main()
