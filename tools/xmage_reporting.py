#!/usr/bin/env python3
import argparse
import csv
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile


DETAIL_RE = re.compile(r'result="([^"]+)"')
RESULT_PART_RE = re.compile(r"([^,]+?) \[(\d+)-(\d+)\]")
PRIOR_GAMES = 20
ELO_K = 20.0
MANUAL_ALIASES = {
    "dragons": "Rachel dragons",
}


@dataclass
class MatchRecord:
    path: Path
    generated_at: datetime
    deck_a: str
    deck_b: str
    wins_a: int
    wins_b: int
    source_kind: str
    source_label: str
    game_winners: list[str]

    @property
    def games(self) -> int:
        return self.wins_a + self.wins_b


def parse_timestamp(value: str | None) -> datetime:
    if not value:
        return datetime.fromtimestamp(0, tz=UTC)
    value = value.replace("Z", "+00:00")
    return datetime.fromisoformat(value)


def detect_source_kind(path: Path) -> tuple[str, str]:
    parts = path.parts
    if "round_robin" in parts:
        idx = parts.index("round_robin")
        return "round_robin", parts[idx + 1]
    if "brackets" in parts:
        idx = parts.index("brackets")
        return "bracket", parts[idx + 1]
    return "other", path.stem


def name_key(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def build_name_normalizer(root: Path):
    canonical_names = set()
    for path in iter_canonical_deck_paths(root):
        canonical_names.add(path.stem)
    key_to_name: dict[str, str] = {}
    for name in sorted(canonical_names):
        key = name_key(name)
        if key and key not in key_to_name:
            key_to_name[key] = name

    def normalize(value: str) -> str:
        if not value:
            return value
        manual = MANUAL_ALIASES.get(value.strip().lower())
        if manual:
            return manual
        return key_to_name.get(name_key(value), value)

    return normalize


def iter_canonical_deck_paths(root: Path):
    for deck_dir in [root / "data/xmage_phase1/decks", root / "data/decklists"]:
        if not deck_dir.exists():
            continue
        for path in deck_dir.glob("*.txt"):
            yield path
    owner_root = root / "data/decklists"
    if owner_root.exists():
        for owner_dir in sorted(p for p in owner_root.iterdir() if p.is_dir()):
            for path in owner_dir.glob("*.txt"):
                yield path


def iter_match_records(root: Path) -> list[MatchRecord]:
    base = root / "data/xmage_phase1"
    normalize_name = build_name_normalizer(root)
    records: list[MatchRecord] = []
    for path in sorted(base.rglob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        deck_a = normalize_name(payload.get("deck_a"))
        deck_b = normalize_name(payload.get("deck_b"))
        wins = payload.get("wins")
        if not deck_a or not deck_b or not isinstance(wins, dict):
            continue
        wins_a = int(wins.get(deck_a, 0) or 0)
        wins_b = int(wins.get(deck_b, 0) or 0)
        if wins_a + wins_b <= 0:
            continue
        source_kind, source_label = detect_source_kind(path)
        records.append(
            MatchRecord(
                path=path,
                generated_at=parse_timestamp(payload.get("generated_at")),
                deck_a=deck_a,
                deck_b=deck_b,
                wins_a=wins_a,
                wins_b=wins_b,
                source_kind=source_kind,
                source_label=source_label,
                game_winners=parse_game_winners(payload, deck_a, deck_b, wins_a, wins_b),
            )
        )
    records.sort(key=lambda r: (r.generated_at, str(r.path)))
    return records


def parse_game_winners(
    payload: dict, deck_a: str, deck_b: str, wins_a: int, wins_b: int
) -> list[str]:
    winners: list[str] = []
    details = payload.get("details", [])
    if isinstance(details, list):
        for detail in details:
            if not isinstance(detail, str):
                continue
            match = DETAIL_RE.search(detail)
            if not match:
                continue
            result = match.group(1)
            parts = RESULT_PART_RE.findall(result)
            if len(parts) != 2:
                continue
            parsed = []
            for raw_name, left, right in parts:
                name = raw_name.strip()
                if name.endswith("_ai"):
                    name = name[:-3]
                parsed.append((name, int(left), int(right)))
            if len(parsed) != 2:
                continue
            if parsed[0][1] > parsed[0][2]:
                winners.append(parsed[0][0])
            elif parsed[1][1] > parsed[1][2]:
                winners.append(parsed[1][0])
    if len(winners) == wins_a + wins_b:
        return winners
    return [deck_a] * wins_a + [deck_b] * wins_b


def load_cumulative_xmage_records(root: Path) -> dict[str, dict[str, int]]:
    records: dict[str, dict[str, int]] = defaultdict(lambda: {"wins": 0, "losses": 0})
    for match in iter_match_records(root):
        records[match.deck_a]["wins"] += match.wins_a
        records[match.deck_a]["losses"] += match.wins_b
        records[match.deck_b]["wins"] += match.wins_b
        records[match.deck_b]["losses"] += match.wins_a
    return dict(records)


def compute_elo(matches: Iterable[MatchRecord]) -> dict[str, float]:
    ratings: dict[str, float] = defaultdict(lambda: 1500.0)
    for match in matches:
        for winner in match.game_winners:
            loser = match.deck_b if winner == match.deck_a else match.deck_a
            ra = ratings[winner]
            rb = ratings[loser]
            expected_a = 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))
            ratings[winner] = ra + ELO_K * (1.0 - expected_a)
            ratings[loser] = rb + ELO_K * (0.0 - (1.0 - expected_a))
    return dict(ratings)


def aggregate_stats(matches: list[MatchRecord]) -> tuple[list[dict[str, object]], dict[str, dict[str, int]], dict[str, float]]:
    stats: dict[str, dict[str, object]] = {}
    head_to_head: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    def ensure(deck: str) -> dict[str, object]:
        if deck not in stats:
            stats[deck] = {
                "deck": deck,
                "game_wins": 0,
                "game_losses": 0,
                "match_wins": 0,
                "match_losses": 0,
                "match_draws": 0,
                "rr_game_wins": 0,
                "rr_game_losses": 0,
                "rr_match_wins": 0,
                "rr_match_losses": 0,
                "rr_match_draws": 0,
                "br_game_wins": 0,
                "br_game_losses": 0,
                "br_match_wins": 0,
                "br_match_losses": 0,
                "br_match_draws": 0,
                "other_game_wins": 0,
                "other_game_losses": 0,
                "other_match_wins": 0,
                "other_match_losses": 0,
                "other_match_draws": 0,
                "opponents": defaultdict(int),
                "sources": set(),
            }
        return stats[deck]

    for match in matches:
        a = ensure(match.deck_a)
        b = ensure(match.deck_b)
        a["game_wins"] += match.wins_a
        a["game_losses"] += match.wins_b
        b["game_wins"] += match.wins_b
        b["game_losses"] += match.wins_a
        a["opponents"][match.deck_b] += match.games
        b["opponents"][match.deck_a] += match.games
        a["sources"].add(match.source_label)
        b["sources"].add(match.source_label)
        head_to_head[match.deck_a][match.deck_b] += match.wins_a
        head_to_head[match.deck_b][match.deck_a] += match.wins_b

        prefix = "other_"
        if match.source_kind == "round_robin":
            prefix = "rr_"
        elif match.source_kind == "bracket":
            prefix = "br_"
        a[f"{prefix}game_wins"] += match.wins_a
        a[f"{prefix}game_losses"] += match.wins_b
        b[f"{prefix}game_wins"] += match.wins_b
        b[f"{prefix}game_losses"] += match.wins_a

        if match.wins_a > match.wins_b:
            a["match_wins"] += 1
            b["match_losses"] += 1
            a[f"{prefix}match_wins"] += 1
            b[f"{prefix}match_losses"] += 1
        elif match.wins_b > match.wins_a:
            b["match_wins"] += 1
            a["match_losses"] += 1
            b[f"{prefix}match_wins"] += 1
            a[f"{prefix}match_losses"] += 1
        else:
            a["match_draws"] += 1
            b["match_draws"] += 1
            a[f"{prefix}match_draws"] += 1
            b[f"{prefix}match_draws"] += 1

    elo = compute_elo(matches)
    for deck, row in stats.items():
        games = int(row["game_wins"]) + int(row["game_losses"])
        matches_played = int(row["match_wins"]) + int(row["match_losses"]) + int(row["match_draws"])
        row["games"] = games
        row["matches"] = matches_played
        row["game_win_pct"] = (float(row["game_wins"]) / games) if games else 0.0
        row["adj_game_win_pct"] = ((float(row["game_wins"]) + (PRIOR_GAMES / 2.0)) / (games + PRIOR_GAMES)) if (games + PRIOR_GAMES) else 0.5
        row["match_win_pct"] = ((float(row["match_wins"]) + 0.5 * float(row["match_draws"])) / matches_played) if matches_played else 0.0
        row["elo"] = elo.get(deck, 1500.0)
        row["source_count"] = len(row["sources"])

    for deck, row in stats.items():
        total_weight = 0
        weighted_opp_pct = 0.0
        weighted_opp_adj_pct = 0.0
        for opp, weight in row["opponents"].items():
            opp_row = stats.get(opp)
            if not opp_row:
                continue
            total_weight += weight
            weighted_opp_pct += weight * float(opp_row["game_win_pct"])
            weighted_opp_adj_pct += weight * float(opp_row["adj_game_win_pct"])
        row["opp_game_win_pct"] = (weighted_opp_pct / total_weight) if total_weight else 0.0
        row["opp_adj_win_pct"] = (weighted_opp_adj_pct / total_weight) if total_weight else 0.0
        row["sos"] = row["opp_adj_win_pct"]

    ranked = sorted(
        stats.values(),
        key=lambda row: (
            row["adj_game_win_pct"],
            row["elo"],
            row["game_win_pct"],
            row["games"],
            row["deck"].lower(),
        ),
        reverse=True,
    )
    for idx, row in enumerate(ranked, start=1):
        row["rank"] = idx

    compact_head = {deck: dict(opp_map) for deck, opp_map in head_to_head.items()}
    return ranked, compact_head, elo


def canonical_deck_names(root: Path) -> list[str]:
    names = set()
    for path in iter_canonical_deck_paths(root):
        names.add(path.stem)
    return sorted(names)


def owner_by_deck(root: Path) -> dict[str, str]:
    owners: dict[str, str] = {}
    owner_root = root / "data/decklists"
    if not owner_root.exists():
        return owners
    for owner_dir in sorted(p for p in owner_root.iterdir() if p.is_dir()):
        owner = owner_dir.name.title()
        for path in owner_dir.glob("*.txt"):
            owners.setdefault(path.stem, owner)
    return owners


def add_missing_decks(root: Path, rows: list[dict[str, object]]) -> list[dict[str, object]]:
    owners = owner_by_deck(root)
    by_name = {row["deck"]: row for row in rows}
    for deck in canonical_deck_names(root):
        if deck in by_name:
            continue
        by_name[deck] = {
            "owner": owners.get(deck, ""),
            "deck": deck,
            "game_wins": 0,
            "game_losses": 0,
            "games": 0,
            "game_win_pct": 0.0,
            "adj_game_win_pct": 0.5,
            "match_wins": 0,
            "match_losses": 0,
            "match_draws": 0,
            "matches": 0,
            "match_win_pct": 0.0,
            "rr_game_wins": 0,
            "rr_game_losses": 0,
            "br_game_wins": 0,
            "br_game_losses": 0,
            "sos": 0.0,
            "elo": 1500.0,
            "latest_seed": "",
            "latest_finish": "",
            "championships": 0,
            "finals": 0,
            "semifinals": 0,
            "source_count": 0,
        }
    combined = list(by_name.values())
    combined.sort(
        key=lambda row: (
            row["games"] > 0,
            row["adj_game_win_pct"],
            row["elo"],
            row["game_win_pct"],
            row["games"],
            row["deck"].lower(),
        ),
        reverse=True,
    )
    for idx, row in enumerate(combined, start=1):
        row["rank"] = idx
    return combined


def apply_owner_fields(root: Path, rows: list[dict[str, object]]) -> None:
    owners = owner_by_deck(root)
    for row in rows:
        row["owner"] = owners.get(str(row["deck"]), row.get("owner", ""))


def read_seed_file(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    out: dict[str, int] = {}
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            try:
                out[row["deck"]] = int(row["seed"])
            except (KeyError, TypeError, ValueError):
                continue
    return out


def finish_label(last_round: int, round_count: int, champion: bool) -> str:
    if champion:
        return "Champion"
    if last_round == round_count:
        return "Finalist"
    if last_round == round_count - 1:
        return "Semifinalist"
    if last_round == round_count - 2:
        return "Quarterfinalist"
    return f"Round {last_round}"


def collect_bracket_metadata(root: Path) -> tuple[dict[str, dict[str, object]], list[dict[str, object]], dict[str, object] | None]:
    per_deck: dict[str, dict[str, object]] = defaultdict(
        lambda: {
            "brackets_entered": 0,
            "championships": 0,
            "finals": 0,
            "semifinals": 0,
            "latest_seed": None,
            "latest_finish": "",
        }
    )
    upset_rows: list[dict[str, object]] = []
    latest_bracket: dict[str, object] | None = None
    latest_ts = datetime.fromtimestamp(0, tz=UTC)

    for summary_path in sorted((root / "data/xmage_phase1/brackets").glob("*/summary.json")):
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if summary.get("status") != "complete":
            continue
        rounds = summary.get("rounds")
        if not isinstance(rounds, list) or not rounds:
            continue

        created_at = parse_timestamp(summary.get("created_at"))
        if created_at >= latest_ts:
            latest_ts = created_at
            latest_bracket = {
                "summary_path": summary_path,
                "summary": summary,
            }

        seeds_file = Path(summary.get("seeds_file") or "")
        if not seeds_file.is_absolute():
            seeds_file = summary_path.parent / "seeds.tsv"
        seeds = read_seed_file(seeds_file)
        round_count = int(summary.get("round_count") or len(rounds))
        appearances: dict[str, int] = defaultdict(int)
        for round_index, matches in enumerate(rounds, start=1):
            if not isinstance(matches, list):
                continue
            for match in matches:
                if not isinstance(match, dict):
                    continue
                if match.get("type") == "played":
                    deck_a = match.get("deck_a")
                    deck_b = match.get("deck_b")
                    winner = match.get("winner")
                    seed_a = int(match.get("seed_a") or 0)
                    seed_b = int(match.get("seed_b") or 0)
                    if deck_a:
                        appearances[deck_a] = max(appearances[deck_a], round_index)
                    if deck_b:
                        appearances[deck_b] = max(appearances[deck_b], round_index)
                    if winner == deck_a and seed_a > 0 and seed_b > 0 and seed_a > seed_b:
                        upset_rows.append(
                            {
                                "bracket": summary_path.parent.name,
                                "round": round_index,
                                "winner": deck_a,
                                "winner_seed": seed_a,
                                "loser": deck_b,
                                "loser_seed": seed_b,
                                "upset_delta": seed_a - seed_b,
                            }
                        )
                    if winner == deck_b and seed_a > 0 and seed_b > 0 and seed_b > seed_a:
                        upset_rows.append(
                            {
                                "bracket": summary_path.parent.name,
                                "round": round_index,
                                "winner": deck_b,
                                "winner_seed": seed_b,
                                "loser": deck_a,
                                "loser_seed": seed_a,
                                "upset_delta": seed_b - seed_a,
                            }
                        )
                elif match.get("type") == "bye":
                    winner = match.get("winner")
                    if winner:
                        appearances[winner] = max(appearances[winner], round_index)

        champion = summary.get("champion")
        finalists: set[str] = set()
        if isinstance(rounds[-1], list):
            for match in rounds[-1]:
                if isinstance(match, dict) and match.get("type") == "played":
                    finalists.add(match.get("deck_a", ""))
                    finalists.add(match.get("deck_b", ""))

        for deck, seed in seeds.items():
            row = per_deck[deck]
            row["brackets_entered"] += 1
            last_round = appearances.get(deck, 0)
            if deck == champion:
                row["championships"] += 1
                row["finals"] += 1
                row["semifinals"] += 1
            elif deck in finalists:
                row["finals"] += 1
                row["semifinals"] += 1
            elif last_round >= max(1, round_count - 1):
                row["semifinals"] += 1
            if created_at == latest_ts:
                row["latest_seed"] = seed
                row["latest_finish"] = finish_label(last_round, round_count, deck == champion)

    upset_rows.sort(key=lambda row: (row["upset_delta"], row["round"]), reverse=True)
    return dict(per_deck), upset_rows, latest_bracket


def add_bracket_fields(rows: list[dict[str, object]], bracket_meta: dict[str, dict[str, object]]) -> None:
    for row in rows:
        meta = bracket_meta.get(row["deck"], {})
        row["brackets_entered"] = int(meta.get("brackets_entered", 0) or 0)
        row["championships"] = int(meta.get("championships", 0) or 0)
        row["finals"] = int(meta.get("finals", 0) or 0)
        row["semifinals"] = int(meta.get("semifinals", 0) or 0)
        row["latest_seed"] = meta.get("latest_seed", "")
        row["latest_finish"] = meta.get("latest_finish", "")


def tsv_escape(value: object) -> str:
    if value is None:
        return ""
    return str(value)


def write_tsv(path: Path, headers: list[str], rows: Iterable[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers, delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: tsv_escape(row.get(k, "")) for k in headers})


def pct_text(value: float) -> str:
    return f"{value * 100.0:.2f}%"


def write_clean_report(
    out_path: Path,
    rows: list[dict[str, object]],
    matches: list[MatchRecord],
    upsets: list[dict[str, object]],
    latest_bracket: dict[str, object] | None,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_games = sum(match.games for match in matches)
    total_matchups = len(matches)
    rr_games = sum(match.games for match in matches if match.source_kind == "round_robin")
    br_games = sum(match.games for match in matches if match.source_kind == "bracket")
    other_games = total_games - rr_games - br_games
    lines = [
        "# XMage Deck Report",
        "",
        f"- Generated: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"- XMage match summary files: {total_matchups}",
        f"- Total XMage games: {total_games}",
        f"- Round-robin games: {rr_games}",
        f"- Bracket games: {br_games}",
        f"- Other XMage games: {other_games}",
        "",
        "## Current Top 10",
        "",
        "| Rank | Deck | Elo | Game W-L | Game % | Adj % | Latest Bracket |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in rows[:10]:
        lines.append(
            f"| {row['rank']} | {row['deck']} | {row['elo']:.1f} | "
            f"{row['game_wins']}-{row['game_losses']} | {pct_text(float(row['game_win_pct']))} | "
            f"{pct_text(float(row['adj_game_win_pct']))} | {row.get('latest_finish', '') or '-'} |"
        )

    if latest_bracket:
        summary = latest_bracket["summary"]
        rounds = summary.get("rounds", [])
        champion = summary.get("champion", "")
        final_match = None
        if rounds and isinstance(rounds[-1], list) and rounds[-1]:
            for item in rounds[-1]:
                if isinstance(item, dict) and item.get("type") == "played":
                    final_match = item
                    break
        lines.extend(
            [
                "",
                f"## Latest Bracket: {Path(latest_bracket['summary_path']).parent.name}",
                "",
                f"- Champion: {champion}",
            ]
        )
        if final_match:
            lines.append(
                f"- Final: {final_match['winner']} def. "
                f"{final_match['deck_b'] if final_match['winner'] == final_match['deck_a'] else final_match['deck_a']} "
                f"{final_match['wins_a']}-{final_match['wins_b']}"
            )
        if upsets:
            lines.extend(["", "### Biggest Upsets", ""])
            for upset in upsets[:8]:
                lines.append(
                    f"- Round {upset['round']}: #{upset['winner_seed']} {upset['winner']} over "
                    f"#{upset['loser_seed']} {upset['loser']} (delta {upset['upset_delta']})"
                )

    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def col_letter(index: int) -> str:
    chars = []
    while index > 0:
        index, rem = divmod(index - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def cell_xml(ref: str, value: object, style: int = 0, percent: bool = False) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    if value is None:
        return f'<c r="{ref}" s="{style}"/>'
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'


def build_sheet_xml(title: str, headers: list[str], rows: list[list[object]], widths: list[int]) -> str:
    last_col = col_letter(len(headers))
    last_row = len(rows) + 1
    cols_xml = []
    for idx, width in enumerate(widths, start=1):
        cols_xml.append(f'<col min="{idx}" max="{idx}" width="{width}" customWidth="1"/>')
    row_xml = []
    header_cells = []
    for idx, value in enumerate(headers, start=1):
        header_cells.append(cell_xml(f"{col_letter(idx)}1", value, style=1))
    row_xml.append(f'<row r="1">{"".join(header_cells)}</row>')
    percent_cols = {i for i, h in enumerate(headers, start=1) if "%" in h or h.endswith("Pct")}
    for row_index, values in enumerate(rows, start=2):
        cells = []
        for col_index, value in enumerate(values, start=1):
            style = 2 if col_index in percent_cols and isinstance(value, (int, float)) else 0
            cells.append(cell_xml(f"{col_letter(col_index)}{row_index}", value, style=style))
        row_xml.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_col}{last_row}"/>'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="15"/>'
        f'<cols>{"".join(cols_xml)}</cols>'
        f'<sheetData>{"".join(row_xml)}</sheetData>'
        f'<autoFilter ref="A1:{last_col}{last_row}"/>'
        '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
        '</worksheet>'
    )


def workbook_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        '<sheet name="Rating" sheetId="1" r:id="rId1"/>'
        '<sheet name="AllTime" sheetId="2" r:id="rId2"/>'
        '</sheets>'
        '</workbook>'
    )


def workbook_rels_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )


def root_rels_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '</Relationships>'
    )


def content_types_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        '</Types>'
    )


def styles_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFD9E2F3"/><bgColor indexed="64"/></patternFill></fill>'
        '</fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        '<xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )


def core_xml() -> str:
    created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<dc:title>XMage Ratings</dc:title>'
        '<dc:creator>Codex</dc:creator>'
        '<cp:lastModifiedBy>Codex</cp:lastModifiedBy>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{created}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{created}</dcterms:modified>'
        '</cp:coreProperties>'
    )


def app_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<Application>Codex</Application>'
        '</Properties>'
    )


def write_xlsx(path: Path, rating_rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    rating_headers = [
        "Rank",
        "Owner",
        "Deck",
        "Elo",
        "Game W",
        "Game L",
        "Game %",
        "Adj %",
        "Match W",
        "Match L",
        "Match D",
        "RR Game W",
        "RR Game L",
        "Bracket Game W",
        "Bracket Game L",
        "SOS",
        "Seed",
        "Bracket Finish",
        "Titles",
    ]
    rating_data = [
        [
            row["rank"],
            row.get("owner", ""),
            row["deck"],
            round(float(row["elo"]), 1),
            row["game_wins"],
            row["game_losses"],
            float(row["game_win_pct"]),
            float(row["adj_game_win_pct"]),
            row["match_wins"],
            row["match_losses"],
            row["match_draws"],
            row["rr_game_wins"],
            row["rr_game_losses"],
            row["br_game_wins"],
            row["br_game_losses"],
            float(row["sos"]),
            row.get("latest_seed", ""),
            row.get("latest_finish", ""),
            row.get("championships", 0),
        ]
        for row in rating_rows
    ]

    alltime_headers = ["Rank", "Owner", "Deck", "Game W", "Game L", "Game %", "Games", "Elo", "Bracket Finish"]
    alltime_data = [
        [
            row["rank"],
            row.get("owner", ""),
            row["deck"],
            row["game_wins"],
            row["game_losses"],
            float(row["game_win_pct"]),
            row["games"],
            round(float(row["elo"]), 1),
            row.get("latest_finish", ""),
        ]
        for row in rating_rows
    ]

    sheet1 = build_sheet_xml("Rating", rating_headers, rating_data, [6, 12, 24, 10, 8, 8, 10, 10, 8, 8, 8, 10, 10, 12, 12, 10, 8, 18, 8])
    sheet2 = build_sheet_xml("AllTime", alltime_headers, alltime_data, [6, 12, 24, 8, 8, 10, 8, 10, 18])

    with ZipFile(path, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml())
        zf.writestr("_rels/.rels", root_rels_xml())
        zf.writestr("docProps/core.xml", core_xml())
        zf.writestr("docProps/app.xml", app_xml())
        zf.writestr("xl/workbook.xml", workbook_xml())
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml())
        zf.writestr("xl/styles.xml", styles_xml())
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate cumulative XMage-only reports and ratings workbook.")
    parser.add_argument("--reports-dir", default="data/xmage_phase1/reports")
    parser.add_argument("--workbook", default="magic-stats/magic-ratings-xmage-only.xlsx")
    args = parser.parse_args()

    root = Path.cwd()
    reports_dir = root / args.reports_dir
    matches = iter_match_records(root)
    if not matches:
        raise SystemExit("No XMage match result JSON files found.")

    rows, _, _ = aggregate_stats(matches)
    bracket_meta, upsets, latest_bracket = collect_bracket_metadata(root)
    add_bracket_fields(rows, bracket_meta)
    rows = add_missing_decks(root, rows)
    apply_owner_fields(root, rows)

    ranking_headers = [
        "rank",
        "owner",
        "deck",
        "elo",
        "games",
        "game_wins",
        "game_losses",
        "game_win_pct",
        "adj_game_win_pct",
        "matches",
        "match_wins",
        "match_losses",
        "match_draws",
        "match_win_pct",
        "rr_game_wins",
        "rr_game_losses",
        "br_game_wins",
        "br_game_losses",
        "sos",
        "latest_seed",
        "latest_finish",
        "championships",
        "finals",
        "semifinals",
        "source_count",
    ]
    write_tsv(reports_dir / "current_xmage_rankings.tsv", ranking_headers, rows)

    alltime_headers = ["rank", "owner", "deck", "game_wins", "game_losses", "game_win_pct", "games", "elo", "latest_finish"]
    write_tsv(reports_dir / "xmage_alltime.tsv", alltime_headers, rows)
    write_clean_report(reports_dir / "xmage_report.md", rows, matches, upsets, latest_bracket)
    write_xlsx(root / args.workbook, rows)

    summary = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "match_files": len(matches),
        "total_games": sum(m.games for m in matches),
        "round_robin_files": sum(1 for m in matches if m.source_kind == "round_robin"),
        "bracket_files": sum(1 for m in matches if m.source_kind == "bracket"),
        "other_files": sum(1 for m in matches if m.source_kind == "other"),
        "report_md": str(reports_dir / "xmage_report.md"),
        "rankings_tsv": str(reports_dir / "current_xmage_rankings.tsv"),
        "alltime_tsv": str(reports_dir / "xmage_alltime.tsv"),
        "workbook": str(root / args.workbook),
    }
    (reports_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
