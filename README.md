# MTG XMage Sim

Standalone repo for 60-card deck simulations, XMage batch runs, and Elo-style ratings.

This repo intentionally includes only:

- exact-60 decklists
- XMage runner and reporting code
- historical real XMage result JSONs that match the included deck pool
- generated ratings/report artifacts

This repo intentionally does not include:

- local XMage app/runtime files
- bundled Java installs
- server logs or `gamesHistory`
- non-60-card decks
- unrelated MTG collection/pricing files

## Repo Layout

- `data/decklists/robert/`: Robert's included 60-card deck files
- `data/decklists/andrew/`: Andrew's included 60-card deck files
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

## Notes

- Ratings are generated from real XMage result JSONs under `data/xmage_phase1`.
- The current bootstrap history in this repo is a filtered exact-60 subset from April 11, 2026.
- `tools/run_xmage_ai_batch.sh` and `tools/start_xmage_server_with_collectors.sh` are repo-relative now, so the repo can be moved or cloned cleanly.
