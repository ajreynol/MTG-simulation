#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import matchup_db


OWNER_DIRS = {
    "robert": "data/decklists/robert",
    "andrew": "data/decklists/andrew",
}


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


def make_deck_id(owner_key: str, deck_name: str) -> str:
    return f"{owner_key}_{safe_name(deck_name)}"


def owner_label(owner_key: str) -> str:
    return owner_key.capitalize()


def parse_owner_hint(raw: str) -> tuple[str | None, str]:
    for sep in (":", "/"):
        if sep in raw:
            prefix, rest = raw.split(sep, 1)
            key = normalize_name(prefix)
            if key in OWNER_DIRS:
                return key, rest.strip()
    return None, raw.strip()


def resolve_deck(value: str, root: Path) -> dict[str, str]:
    candidate = Path(value).expanduser()
    if candidate.exists():
        path = candidate.resolve()
        owner_key = normalize_name(path.parent.name)
        owner_key = owner_key if owner_key in OWNER_DIRS else "unknown"
        return {
            "owner_key": owner_key,
            "owner": owner_label(owner_key) if owner_key in OWNER_DIRS else owner_key,
            "deck": path.stem,
            "path": str(path),
        }

    owner_hint, wanted = parse_owner_hint(value)
    wanted_key = normalize_name(wanted)
    matches: list[tuple[str, Path]] = []
    for owner_key, rel_dir in OWNER_DIRS.items():
        if owner_hint and owner_key != owner_hint:
            continue
        source_dir = root / rel_dir
        exact = source_dir / f"{wanted}.txt"
        if exact.exists():
            matches.append((owner_key, exact))
            continue
        for path in source_dir.glob("*.txt"):
            if normalize_name(path.stem) == wanted_key:
                matches.append((owner_key, path))

    if not matches:
        raise FileNotFoundError(f"Could not resolve deck '{value}' from owner deck folders")
    unique = {(owner, str(path.resolve())) for owner, path in matches}
    if len(unique) > 1:
        choices = ", ".join(f"{owner}:{Path(path).stem}" for owner, path in sorted(unique))
        raise ValueError(f"Deck name '{value}' matched multiple decks: {choices}")

    owner_key, path_str = next(iter(unique))
    path = Path(path_str)
    return {
        "owner_key": owner_key,
        "owner": owner_label(owner_key),
        "deck": path.stem,
        "path": str(path),
    }


def stage_source_decks(run_dir: Path, deck_a: dict[str, str], deck_b: dict[str, str]) -> tuple[Path, Path]:
    source_dir = run_dir / "source_decks"
    source_dir.mkdir(parents=True, exist_ok=True)
    staged_a = source_dir / f"{deck_a['owner_key']}__{deck_a['deck']}.txt"
    staged_b = source_dir / f"{deck_b['owner_key']}__{deck_b['deck']}.txt"
    shutil.copy2(deck_a["path"], staged_a)
    shutil.copy2(deck_b["path"], staged_b)
    return staged_a, staged_b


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


def build_env(root: Path, xmage_dir: Path, java_bin: str, javac_bin: str) -> dict[str, str]:
    root_value = bash_path(root) if os.name == "nt" else str(root)
    xmage_value = bash_path(xmage_dir) if os.name == "nt" else str(xmage_dir)
    env = {
        **dict(os.environ),
        "ROOT_DIR": root_value,
        "XMAGE_DIR": xmage_value,
        "XMAGE_SERVER_DIR": f"{xmage_value}/mage-server",
        "MAGE_CLIENT_LIB": f"{xmage_value}/mage-client/lib",
    }
    if java_bin:
        env["JAVA_BIN"] = java_bin
    if javac_bin:
        env["JAVAC_BIN"] = javac_bin
    return env


def run_batch(cmd: list[str], root: Path, env: dict[str, str], log_path: Path, debug: bool) -> None:
    if debug:
        with log_path.open("w", encoding="utf-8") as handle:
            process = subprocess.Popen(
                cmd,
                cwd=str(root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert process.stdout is not None
            for line in process.stdout:
                sys.stdout.write(line)
                handle.write(line)
            code = process.wait()
            if code != 0:
                raise subprocess.CalledProcessError(code, cmd)
        return

    completed = subprocess.run(
        cmd,
        cwd=str(root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    log_path.write_text(completed.stdout, encoding="utf-8")
    if completed.returncode != 0:
        tail = "\n".join(completed.stdout.splitlines()[-20:])
        if tail:
            print(tail, file=sys.stderr)
        raise subprocess.CalledProcessError(completed.returncode, cmd, output=completed.stdout)


def enrich_payload(payload: dict, deck_a: dict[str, str], deck_b: dict[str, str], label: str) -> dict:
    payload["label"] = label
    payload["deck_a_id"] = make_deck_id(deck_a["owner_key"], deck_a["deck"])
    payload["deck_b_id"] = make_deck_id(deck_b["owner_key"], deck_b["deck"])
    payload["deck_a_owner"] = deck_a["owner"]
    payload["deck_b_owner"] = deck_b["owner"]
    payload["deck_a_display"] = deck_a["deck"]
    payload["deck_b_display"] = deck_b["deck"]
    payload["deck_a_path"] = deck_a["path"]
    payload["deck_b_path"] = deck_b["path"]
    return payload


def decide_winner(payload: dict) -> tuple[str, str]:
    wins = payload.get("wins", {})
    deck_a_id = str(payload["deck_a_id"])
    deck_b_id = str(payload["deck_b_id"])
    wins_a = int(wins.get(deck_a_id, 0) or 0)
    wins_b = int(wins.get(deck_b_id, 0) or 0)
    if wins_a > wins_b:
        return str(payload["deck_a_display"]), str(payload["deck_b_display"])
    if wins_b > wins_a:
        return str(payload["deck_b_display"]), str(payload["deck_a_display"])
    return "tie", f"{payload['deck_a_display']}__vs__{payload['deck_b_display']}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one real XMage matchup and record it into the repo history.")
    parser.add_argument("deck_a")
    parser.add_argument("deck_b")
    parser.add_argument("-debug", "--debug", action="store_true", help="Stream live XMage batch output")
    parser.add_argument("--label", default="")
    parser.add_argument("--xmage-dir", default="xmage")
    parser.add_argument("--games", type=int, default=1)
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
    parser.add_argument("--output-root", default="data/xmage_phase1/single_matchups")
    parser.add_argument("--db", default="data/matchup_history/matchups.sqlite")
    parser.add_argument("--report-dir", default="data/matchup_history")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    deck_a = resolve_deck(args.deck_a, root)
    deck_b = resolve_deck(args.deck_b, root)
    xmage_dir = Path(args.xmage_dir)
    if not xmage_dir.is_absolute():
        xmage_dir = root / xmage_dir

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = args.label or f"single_{safe_name(deck_a['deck'])}__vs__{safe_name(deck_b['deck'])}_{timestamp}"
    run_dir = root / args.output_root / label
    run_dir.mkdir(parents=True, exist_ok=False)

    staged_a, staged_b = stage_source_decks(run_dir, deck_a, deck_b)
    export_dir = run_dir / "exported_decks"
    export_decks(root=root, source_dir=run_dir / "source_decks", export_dir=export_dir, min_size=args.min_size)

    exported_a = export_dir / staged_a.name
    exported_b = export_dir / staged_b.name
    out_json = run_dir / "result.json"
    log_path = run_dir / "runner.log"
    env = build_env(root, xmage_dir, args.java_bin, args.javac_bin)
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
        str(exported_a),
        "--deck-b",
        str(exported_b),
        "--deck-a-name",
        make_deck_id(deck_a["owner_key"], deck_a["deck"]),
        "--deck-b-name",
        make_deck_id(deck_b["owner_key"], deck_b["deck"]),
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
        str(out_json),
    ]
    cmd = shell_script_cmd(root / "tools/run_xmage_ai_batch.sh", batch_args)

    run_batch(cmd=cmd, root=root, env=env, log_path=log_path, debug=args.debug)

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    payload = enrich_payload(payload, deck_a=deck_a, deck_b=deck_b, label=label)
    out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    matchup_db.record_payload(
        db_path=root / args.db,
        payload=payload,
        result_json=out_json,
        debug_log=log_path,
    )
    runs_tsv, elo_tsv, elo_json = matchup_db.write_reports(root / args.db, root / args.report_dir)

    print(f"Updated DB: {root / args.db}", file=sys.stderr)
    print(f"Updated runs: {runs_tsv}", file=sys.stderr)
    print(f"Updated Elo: {elo_tsv}", file=sys.stderr)
    print(f"Updated Elo JSON: {elo_json}", file=sys.stderr)

    winner, loser = decide_winner(payload)
    print(f"{winner},{loser}")


if __name__ == "__main__":
    main()
