# Decklists

These deck files are the checked-in source lists used by the XMage export step.

- Robert: 17 decks in `data/decklists/robert/`
- Andrew: 51 decks in `data/decklists/andrew/`

These folders are the source-of-truth deck pool for the shared simulation repo.

The current simulation pipeline normalizes these source files during export with `--fill-basics --min-size 60`, so the repo keeps the editable source lists and the XMage export step handles final playable deck size.

Naming note:

- the current Infect list lives at `data/decklists/robert/infect.txt`
- owner folders are the canonical lookup roots used by `./run deck1 deck2`
