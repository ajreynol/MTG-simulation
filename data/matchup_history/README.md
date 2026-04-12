# Matchup History

This directory is the lightweight persistent history for repo-level one-off XMage runs.

Files created and maintained here:

- `matchups.sqlite`: canonical SQLite database of finished matchup runs
- `matchup_runs.tsv`: flat export of the stored runs
- `current_elo.tsv`: current Elo ladder rebuilt from the stored runs
- `current_elo.json`: machine-readable Elo snapshot

The intended flow is:

1. Run `./run deck1 deck2`
2. Let the script append the result to `matchups.sqlite`
3. Read the refreshed Elo outputs here

This keeps the simple "run one matchup" workflow and still gives the repo a growing ratings history.
