# Contributing

Issues and pull requests are welcome, in English or Portuguese.

- DeskDot loads `plugins/homelab.py`; the screens are in `plugins/homelab_screens/`, and its `__init__.py` says what each
  file has. DeskDot's own docs explain apps, settings and providers.
- To try a change without a panel, start DeskDot with `uv run deskdot serve --sim` and copy both into its `plugins/` folder.
- To run the tests you need Python 3.12 or 3.13 and the DeskDot version they were drawn with:

  ```sh
  pip install "deskdot @ git+https://github.com/shivpatel2468/idotmatrix@v3.10.3"
  python -m unittest discover tests
  ```

- `tests/screens.png` has every screen in every state. If you change a screen or add one, add its scenes to
  `tests/scenes.py`, run `python tests/scenes.py`, look at the new picture and commit it. It also redraws the pictures
  in `docs/`.
- The scripts are plain `sh`, checked with [ShellCheck](https://www.shellcheck.net/) and tested on a made-up machine in
  `tests/test_scripts.py`.
- Texts are in the `TEXT`, `DAYS` and `CONDITIONS_PT` tables of `texts.py`. A new language needs an entry in `TEXT` and `DAYS`
  and an option in `LANGUAGE` in `base.py`. The font has no accents.
- When reporting a bug, include the DeskDot version and its log. Remove addresses, keys and names first.

Ideas that would help: more languages, other download clients or media servers, temperature on more machines
(`scripts/host-metrics.sh` only knows Intel and AMD sensors; others show `--`).

The `homelab.zip` of a release is made with `git archive --format=zip -o homelab.zip HEAD:plugins`.
