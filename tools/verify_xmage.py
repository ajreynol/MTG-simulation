#!/usr/bin/env python3
import argparse
import csv
import difflib
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import xmage_phase1


COMMENT_PREFIXES = ("#", "//")
SECTION_NAMES = {
    "lands",
    "creatures",
    "planeswalkers",
    "other spells",
    "sideboard cards",
    "instant",
    "land",
    "enchantment",
    "artifact",
    "sorcery",
    "planeswalker",
    "creature",
}


@dataclass(frozen=True)
class CardLine:
    path: Path
    line_no: int
    raw: str
    name: str
    qty: int


@dataclass(frozen=True)
class VerifyError:
    path: Path
    line_no: int
    raw: str
    name: str
    suggestion: str


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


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


def resolve_inputs(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            raise FileNotFoundError(f"Path not found: {path}")
        if path.is_dir():
            files.extend(sorted(path.rglob("*.txt"), key=lambda item: item.as_posix().lower()))
        else:
            files.append(path)
    unique: dict[str, Path] = {}
    for path in files:
        unique[str(path.resolve())] = path
    return list(unique.values())


def parse_card_lines(path: Path) -> list[CardLine]:
    output: list[CardLine] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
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
        output.append(CardLine(path=path, line_no=line_no, raw=raw, name=name, qty=qty))
    return output


def sql_quote(value: str) -> str:
    return value.replace("'", "''")


def load_xmage_names(root: Path, xmage_dir: Path, java_bin: str) -> set[str]:
    server_dir = xmage_dir / "mage-server"
    h2_jar = server_dir / "lib" / "h2-1.4.197.jar"
    db_file = server_dir / "db" / "cards.h2.mv.db"
    if not h2_jar.exists():
        raise FileNotFoundError(f"H2 jar not found: {h2_jar}")
    if not db_file.exists():
        raise FileNotFoundError(f"XMage cards database not found: {db_file}")

    scratch = root / ".deps" / "xmage_verify"
    scratch.mkdir(parents=True, exist_ok=True)
    names_csv = scratch / f"card_names_{os.getpid()}.csv"
    if names_csv.exists():
        names_csv.unlink()

    sql = (
        f"CALL CSVWRITE('{sql_quote(str(names_csv.resolve()))}', "
        "'SELECT DISTINCT NAME FROM CARD ORDER BY NAME')"
    )
    cmd = [
        java_bin,
        "-cp",
        str(h2_jar),
        "org.h2.tools.Shell",
        "-url",
        "jdbc:h2:file:./db/cards.h2;AUTO_SERVER=TRUE;IGNORECASE=TRUE",
        "-sql",
        sql,
    ]
    completed = subprocess.run(
        cmd,
        cwd=str(server_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(f"Could not read XMage card database: {details}")
    if not names_csv.exists():
        raise RuntimeError("XMage card database query did not produce a card-name export")

    names: set[str] = set()
    with names_csv.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            name = str(row.get("NAME") or "").strip()
            if name:
                names.add(name)
    try:
        names_csv.unlink(missing_ok=True)
    except PermissionError:
        pass
    if not names:
        raise RuntimeError("XMage card-name export was empty")
    return names


def canonical_key(name: str) -> str:
    return name.casefold().strip()


def suggestion_for(name: str, names_by_key: dict[str, str]) -> str:
    key = canonical_key(name)
    close = difflib.get_close_matches(key, list(names_by_key.keys()), n=1, cutoff=0.82)
    if close:
        return names_by_key[close[0]]
    compact = re.sub(r"[^a-z0-9]+", "", key)
    compact_map = {re.sub(r"[^a-z0-9]+", "", item_key): value for item_key, value in names_by_key.items()}
    if compact in compact_map:
        return compact_map[compact]
    close_compact = difflib.get_close_matches(compact, list(compact_map.keys()), n=1, cutoff=0.86)
    if close_compact:
        return compact_map[close_compact[0]]
    return ""


def verify_files(files: list[Path], xmage_names: set[str]) -> tuple[int, int, list[VerifyError]]:
    names_by_key = {canonical_key(name): name for name in xmage_names}
    total_lines = 0
    total_cards = 0
    errors: list[VerifyError] = []
    for path in files:
        for line in parse_card_lines(path):
            total_lines += 1
            total_cards += line.qty
            if canonical_key(line.name) in names_by_key:
                continue
            errors.append(
                VerifyError(
                    path=line.path,
                    line_no=line.line_no,
                    raw=line.raw,
                    name=line.name,
                    suggestion=suggestion_for(line.name, names_by_key),
                )
            )
    return total_lines, total_cards, errors


def print_report(files: list[Path], total_lines: int, total_cards: int, errors: list[VerifyError]) -> None:
    print("XMage decklist verification")
    print(f"- files checked: {len(files)}")
    print(f"- card lines checked: {total_lines}")
    print(f"- card copies represented: {total_cards}")
    if not errors:
        print("- status: PASS")
        return

    print(f"- status: FAIL ({len(errors)} unresolved card line(s))")
    by_path: dict[Path, list[VerifyError]] = {}
    for error in errors:
        by_path.setdefault(error.path, []).append(error)
    for path in sorted(by_path, key=lambda item: item.as_posix().lower()):
        print(f"\n{path}:")
        for error in by_path[path]:
            suffix = f" -> did you mean '{error.suggestion}'?" if error.suggestion else ""
            print(f"  line {error.line_no}: {error.name!r} from {error.raw!r}{suffix}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify decklist card names against the local XMage card database.")
    parser.add_argument("paths", nargs="+", help="Decklist .txt file(s) or directory/directories to verify.")
    parser.add_argument("--xmage-dir", default="xmage", help="XMage root directory.")
    parser.add_argument("--java-bin", default="", help="Java executable to use.")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    root = repo_root()
    xmage_dir = Path(args.xmage_dir)
    if not xmage_dir.is_absolute():
        xmage_dir = root / xmage_dir

    try:
        files = resolve_inputs(args.paths)
        if not files:
            raise FileNotFoundError("No .txt decklist files found")
        java_bin = find_java(root, args.java_bin)
        xmage_names = load_xmage_names(root, xmage_dir, java_bin)
        total_lines, total_cards, errors = verify_files(files, xmage_names)
    except (FileNotFoundError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print_report(files, total_lines, total_cards, errors)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
