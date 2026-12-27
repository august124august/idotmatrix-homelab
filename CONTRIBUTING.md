# Contributing

Issues and pull requests are welcome, in English or Portuguese.

- All the screens live in `plugins/homelab.py`. DeskDot's own docs explain apps, settings and providers.
- To try a change without a panel, start DeskDot with `uv run deskdot serve --sim` and copy the file into its `plugins/` folder.
- Run the tests from this folder with the Python where DeskDot is installed: `python -m unittest discover tests`
- Texts are in the `TEXT`, `DAYS` and `CONDITIONS_PT` tables. A new language needs an entry in `TEXT` and `DAYS`
  and an option in each `lang` setting. The font has no accents.
- When reporting a bug, include the DeskDot version and its log. Remove addresses, keys and names first.

Ideas that would help: more languages, other download clients or media servers, temperature on more machines
(`scripts/host-metrics.sh` only knows Intel and AMD sensors; others show `--`).
