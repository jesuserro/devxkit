from collections.abc import Sequence

from typer.main import get_command


def _command_options(command: object) -> set[str]:
    options: set[str] = set()
    for parameter in getattr(command, "params", ()):
        options.update(getattr(parameter, "opts", ()))
        options.update(getattr(parameter, "secondary_opts", ()))
    return options


def _resolve_command(app: object, path: Sequence[str]) -> object:
    command: object = get_command(app)
    for name in path:
        commands = getattr(command, "commands", None)
        if not isinstance(commands, dict):
            raise AssertionError(f"{' '.join(path)} descends through non-group command")
        if name not in commands:
            available = ", ".join(sorted(commands))
            raise AssertionError(f"Missing command {name!r}; available commands: {available}")
        command = commands[name]
    return command


def assert_command_options(
    app: object,
    path: Sequence[str],
    *,
    includes: Sequence[str] = (),
    excludes: Sequence[str] = (),
) -> None:
    options = _command_options(_resolve_command(app, path))

    missing = sorted(set(includes) - options)
    unexpected = sorted(set(excludes) & options)

    assert missing == []
    assert unexpected == []
