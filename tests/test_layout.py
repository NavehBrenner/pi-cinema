import importlib

MODULES = [
    "pi_cinema",
    "pi_cinema.daemon",
    "pi_cinema.catalog",
    "pi_cinema.player",
    "pi_cinema.projector",
    "pi_cinema.mcp",
    "pi_cinema.state",
    "pi_cinema.protocol",
]


def test_every_module_imports() -> None:
    for name in MODULES:
        importlib.import_module(name)
