# Flan

TUI task and project management, built with Python and
[Textual](https://textual.textualize.io/). Tasks are organized in hierarchies
stored in `flan.toml` files distributed across the filesystem.

See [docs/design.md](docs/design.md) for the design decisions and file model.

## Development

Enter the nix devshell (provides Python 3.14 and uv):

```sh
nix develop
```

Or, if you use [direnv](https://direnv.net/), run `direnv allow` once and the
devshell loads automatically when you enter the directory.

Run the app:

```sh
uv run flan
```

Run the tests:

```sh
uv run pytest
```
