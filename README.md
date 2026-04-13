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

1. Run the dependency installer:

```bash
./install_deps.sh
```

This downloads repo-local Python, Java 8, and XMage dependencies into ignored local runtime folders when needed.

2. Start the server:

```bash
tools/start_xmage_server_with_collectors.sh
```

3. Build ratings from the saved real-result JSONs:

```bash
source .deps/env.sh
"$PYTHON_BIN" tools/xmage_reporting.py
```

If you already have Python 3.11+ installed globally, `python3 tools/xmage_reporting.py` is fine too.

4. Run a real Robert-vs-Andrew matrix using the current top Robert decks from the workbook:

```bash
"$PYTHON_BIN" tools/run_cross_owner_xmage_matrix.py \
  --label cross_owner_live \
  --host 127.0.0.1 \
  --andrew-decks Counterspell "Dark Ritual" "Power Surge" Giants Thallid
```

5. Run one real matchup with the simple wrapper Andrew asked for:

```bash
./run infect "Dark Ritual"
```

That command prints a single winner-first CSV line such as `infect,Dark Ritual` or `Dark Ritual,infect`.

6. Turn on live XMage output when you want to inspect a run:

```bash
./run infect "Dark Ritual" -debug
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
source .deps/env.sh
"$PYTHON_BIN" tools/matchup_db.py report
```

## Named Databases

Create a fresh deck matchup database from the current `data/decklists/**/*.txt` files:

```bash
./db_mk sandbox
```

That creates `data/dbs/sandbox/matchups.sqlite`, stores every deck with an initial Elo of `1000.0`, and initializes the all-pairs win matrix to zero without running any matchups.

Inspect it with:

```bash
./db_inspect sandbox
./db_inspect sandbox --decks
./db_inspect sandbox --elo
./db_inspect sandbox --composition
./db_inspect sandbox --composition robert_Chandra
./db_inspect sandbox --matchup infect "Dark Ritual"
```

Use `owner:deck` or a listed deck id if a plain deck name is ambiguous, for example `robert:infect` or `andrew_Dark_Ritual`.
The composition view reads the local XMage card database and reports per-60 counts for lands, creatures, damage spells, creature removal, creature-buff instants, counterspells, artifacts/enchantments, planeswalkers, card advantage, mana/ramp/fixing, and other cards. Instants and sorceries that create creature tokens count as creatures if they do not match a more specific category. It also reports detected deck colors, nonland average mana value, and any card names missing from XMage metadata. When you inspect named decks, it also prints the cards assigned to each category.

Run the next scheduled real XMage matchups:

```bash
./db_run_next sandbox 5
```

Before each run, the script syncs in new deck files at Elo `1000.0` and stops with an error if a deck already in the database has disappeared from `data/decklists`. Matchups are chosen to balance total games per deck first, then games for that specific pair. Each completed match updates the pair win totals and both Elo ratings, then appends one compact result record to `data/dbs/sandbox/results.jsonl`. Failed matchups append an `error` record to the same file and the script continues with the next iteration. `db_run_next` reads deck files directly from `data/decklists` and does not create per-match files under `runs/`.

## XMage Deck Verification

Check one deck file or a whole deck directory against the local XMage card database:

```bash
./verify_xmage data/decklists
./verify_xmage "data/decklists/andrew/Dark Ritual.txt"
```

The verifier uses `xmage/mage-server/db/cards.h2` through XMage's H2 driver, applies the same basic deck-line normalization used by the export path, and reports any card names XMage cannot resolve.
