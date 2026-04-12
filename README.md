# MTG XMage Sim

Standalone repo for 60-card deck simulations, XMage batch runs, and Elo-style ratings.

This repo intentionally includes only:

- shared deck source files used by the XMage export step
- XMage runner and reporting code
- historical real XMage result JSONs that match the included deck pool
- generated ratings/report artifacts

This repo intentionally does not include:

- local XMage app/runtime files
- bundled Java installs
- server logs or `gamesHistory`
- unrelated MTG collection/pricing files

## Repo Layout

- `data/decklists/robert/`: Robert's checked-in deck source files
- `data/decklists/andrew/`: Andrew's checked-in deck source files
- `data/xmage_phase1/cross_owner/`: historical real XMage match JSONs kept for ratings
- `data/xmage_phase1/reports/`: generated TSV/Markdown stats
- `magic-stats/magic-ratings-xmage-only.xlsx`: generated ratings workbook
- `tools/`: XMage server helpers, AI batch runner, cross-owner matrix runner, and reporting code

## Can This Run From Anywhere?

Yes, with one important catch: real XMage simulations still need a machine that has Java 8 and an XMage server available.

That means:

- it does not have to run on this Mac
- it can run on any laptop, desktop, mini PC, or VM with Java 8 + XMage
- it can run well from a self-hosted GitHub Actions runner
- it is not a good fit for normal GitHub-hosted runners as the primary runtime

## Quick Start

1. Install Java 8.
2. Download/extract XMage 1.4.58 somewhere on the machine.
3. Either:
   - symlink or copy XMage to `./xmage` inside the repo, or
   - pass `--xmage-dir /path/to/xmage` when running the matrix tool.
4. Start the server:

```bash
tools/start_xmage_server_with_collectors.sh /path/to/xmage/mage-server
```

5. Build ratings from the saved real-result JSONs:

```bash
python3 tools/xmage_reporting.py
```

6. Run a real Robert-vs-Andrew matrix using the current top Robert decks from the workbook:

```bash
python3 tools/run_cross_owner_xmage_matrix.py \
  --label cross_owner_live \
  --xmage-dir /path/to/xmage \
  --host 127.0.0.1 \
  --andrew-decks Counterspell "Dark Ritual" "Power Surge" Giants Thallid
```

7. Run one real matchup with the simple wrapper Andrew asked for:

```bash
./run infect "Dark Ritual" --xmage-dir /path/to/xmage
```

That command prints a single winner-first CSV line such as `infect,Dark Ritual` or `Dark Ritual,infect`.

8. Turn on live XMage output when you want to inspect a run:

```bash
./run infect "Dark Ritual" --xmage-dir /path/to/xmage -debug
```

## Notes

- Ratings are generated from real XMage result JSONs under `data/xmage_phase1`.
- The current bootstrap history in this repo is a filtered exact-60 subset from April 11, 2026.
- `tools/run_xmage_ai_batch.sh` and `tools/start_xmage_server_with_collectors.sh` are repo-relative now, so the repo can be moved or cloned cleanly.
- `./run` stores each finished matchup in `data/xmage_phase1/single_matchups/`, appends it to `data/matchup_history/matchups.sqlite`, and refreshes the Elo snapshot under `data/matchup_history/`.
- the current pipeline exports deck files through `tools/xmage_phase1.py export-decks --fill-basics --min-size 60`, so the checked-in source files are the editable source-of-truth and the XMage export step is what normalizes them for play

## Friend Notes

Andrew's current infrastructure notes are now part of the repo direction:

- keep a stable `./run deck1 deck2` entrypoint and improve the internals over time
- support a `-debug` flag so a single matchup can be inspected live
- grow a repo-tracked matchup history database plus Elo snapshot from real XMage results

## Single Match Runner

`./run` is a thin wrapper around the existing XMage batch runner.

- positional args: two deck names or deck file paths
- name lookup searches both `data/decklists/robert/` and `data/decklists/andrew/`
- each run exports only those two decks, runs a real XMage match, records the JSON summary, and updates the shared history database
- use `-debug` to stream the underlying XMage runner output live

Examples:

```bash
./run infect Giants --xmage-dir /path/to/xmage
./run "data/decklists/robert/infect.txt" "data/decklists/andrew/Giants.txt" --xmage-dir /path/to/xmage -debug
```

## Growing Ratings

The small-history path is intentionally simple:

- `data/matchup_history/matchups.sqlite`: canonical SQLite store for finished single-match runs
- `data/matchup_history/matchup_runs.tsv`: flat export of the stored matchup history
- `data/matchup_history/current_elo.tsv`: current Elo ladder rebuilt from the stored match history
- `data/matchup_history/current_elo.json`: machine-readable Elo snapshot

You can rebuild those reports manually at any time with:

```bash
python3 tools/matchup_db.py report
```
