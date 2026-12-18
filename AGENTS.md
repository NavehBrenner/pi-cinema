# pi-cinema — working rules

[SPEC.md](SPEC.md) is the source of truth. If a decision changes, change the spec in the same
PR instead of letting code and spec drift.

## Work starts with a plan

Unless the request explicitly says otherwise, produce a plan and get it approved before
changing anything. The plan names the files it touches and what it leaves out. If a fact can
only be settled on the hardware (the Pi, the projector), the plan says so and does not assume
the answer.

## `.local/`: machine-local coordinates, never committed

`.local/` is gitignored. It holds coordinates: the Pi's address, SSH alias, paths, which
issue is in flight. Read it at the start of a session. Decisions belong in the spec, an ADR
or an issue, not here.

## No secrets in the repo

Addon URLs often embed API keys, so the whole addon list is a credential (SPEC §6.4). It
lives in `/etc/pi-cinema/addons.toml` on the Pi and never in this repo, in fixtures, logs,
issues or `.local/`. The same goes for the projector's Web Control password. Fixtures use placeholder hosts.

## Environment and the gate

Python 3.11 (the Pi's version), managed with uv. `uv.lock` is committed and CI runs
`--locked`, so a dependency change and `uv lock` go in the same commit.

| Command | Does |
|---|---|
| `uv run poe fmt` | ruff fix + format (mutates) |
| `uv run poe lint` | `ruff check` + `ruff format --check` (never mutates) |
| `uv run poe typecheck` | mypy strict, with hearth's extra flags |
| `uv run poe structure` | qualety structural rules (below) |
| `uv run poe test` | pytest |
| `uv run poe check` | lint → typecheck → structure → test. CI runs the same steps |

`poe check` green is part of "done" for every issue.

**Pins are bounded.** Every dependency has a ceiling at the major it is tested against.
`ruff` and `qualety` are pre-1.0 and gate CI, so their ceiling is the minor. Raising one is a
deliberate change: bump, `uv lock`, run `poe check`.

**CHANGELOG.md** gets an entry in every PR that changes behaviour, including findings from the
hardware.

## Structural rules (qualety)

`poe structure` runs `python -m qualety check` against `qualety.config.json` (SPEC §4.1). It
is the conformance bar for any agent writing code here, and gates every PR.

Deliberate choices, not to be "tidied":

- **The `@qualety/python` recommended set is on in full.** It's a new repo with nothing
  inherited, so it starts strict.
- **`"ruff": false`.** ruff already gates through `poe lint` with this repo's settings. If
  qualety's bundled ruff ran too, there would be two sources of truth (kevin got 120 false
  findings that way).
- **`python/single-source-threshold` is on with `embedNames: false`.** Every number that
  decides an outcome (timeouts, the 1080p cap, size bounds, the choice-id TTL, auto-off
  minutes) lives in exactly one place: the config dataclasses or one constants module. The
  `names` globs extend qualety's keyword list to pi-cinema's `*_TTL*`, `*_MINUTES`, `*_MIN`,
  `MAX_*` and `*_GB`. Embeddings are off, so neither `@qualety/dry` nor a model is needed.
- **Not in v1: `@qualety/dry`.** It needs the `dupehound` binary and MiniLM weights. Revisit
  once duplication is a real risk.

### Rules turned off

A rule may be set to `"off"` only with a row here giving the reason, plus an upstream issue
link if it's a false positive. Re-check this list whenever qualety is bumped, and drop rows
whose upstream fix has shipped.

| rule | why off | upstream |
|---|---|---|
| `python/no-unnecessary-def` | False positive: it doesn't read `[project.scripts]`, so a short console-script `main()` (cinema-mcp's) counts as unused, and inlining isn't possible. Re-enable via the tracking issue once upstream ships | [qualety#152](https://github.com/NavehBrenner/qualety/issues/152) |
