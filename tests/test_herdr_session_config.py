"""Canonical Herdr session selection and bounded local preferences (issue #38)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from devxkit.herdr.config import (
    MAX_CONFIG_BYTES,
    load_herdr_config,
    parse_herdr_config,
)
from devxkit.herdr.distribution import HerdrDistributionError
from devxkit.herdr.session import (
    AmbiguousSessionError,
    SessionSelection,
    probe_named_sessions,
    require_unambiguous,
    resolve_session,
)
from tests.test_herdr_observe import FakeHerdr


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "herdr.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_precedence_explicit_env_config_default(tmp_path: Path) -> None:
    config = load_herdr_config(_config(tmp_path, 'schema_version = 1\n[herdr]\nsession = "cfg"\n'))
    env = {"DEVXKIT_HERDR_SESSION": "fromenv"}
    assert resolve_session(explicit="cli", env=env, config=config) == SessionSelection(
        "cli", "explicit"
    )
    assert resolve_session(env=env, config=config) == SessionSelection("fromenv", "env")
    assert resolve_session(env={}, config=config) == SessionSelection("cfg", "config")
    assert resolve_session(env={}, config=None) == SessionSelection(None, "default")


def test_default_is_a_valid_explicit_selection_and_never_probed() -> None:
    selection = resolve_session(explicit="default", env={})
    assert selection == SessionSelection(None, "explicit")
    assert selection.as_payload() == {"name": "default", "source": "explicit"}
    fake = FakeHerdr()
    fake.sessions = [{"name": "work", "running": True}]
    assert require_unambiguous(selection, fake.deps()) == (selection, None)
    assert not fake.calls


@pytest.mark.parametrize("bad", ["a b", "x\n", "", "../x", "a" * 65])
def test_invalid_session_names_are_refused(bad: str) -> None:
    with pytest.raises(HerdrDistributionError):
        resolve_session(explicit=bad, env={})
    if bad.strip():
        with pytest.raises(HerdrDistributionError):
            resolve_session(env={"DEVXKIT_HERDR_SESSION": bad.strip() + " x"})


@pytest.mark.parametrize(
    "payload",
    [
        {"sessions": [{"name": "work", "running": True}]},  # actual native top level
        {"result": {"sessions": [{"name": "work", "status": "running"}]}},  # socket envelope
    ],
)
def test_both_known_session_list_shapes_refuse_implicit_default(payload: dict) -> None:
    fake = FakeHerdr()
    fake.session_payload = payload
    assert probe_named_sessions(fake.deps()).names == ("work",)
    with pytest.raises(AmbiguousSessionError, match="work"):
        require_unambiguous(SessionSelection(None, "default"), fake.deps())


def test_no_named_server_keeps_the_unambiguous_default() -> None:
    fake = FakeHerdr()
    fake.sessions = [
        {"name": "default", "running": True},
        {"name": "old", "running": False},
    ]
    selection = SessionSelection(None, "default")
    assert require_unambiguous(selection, fake.deps())[0] == selection


@pytest.mark.parametrize(
    "payload",
    [
        {"unexpected": []},
        {"sessions": "nope"},
        {"sessions": [{"name": "work"}]},  # liveness not recognizable
        {"sessions": [{"running": True}]},
        {"sessions": [{"name": "w", "running": True}, {"name": "w", "running": True}]},
    ],
)
def test_unknown_session_state_fails_closed(payload: dict) -> None:
    fake = FakeHerdr()
    fake.session_payload = payload
    with pytest.raises(AmbiguousSessionError, match="cannot tell"):
        require_unambiguous(SessionSelection(None, "default"), fake.deps())


def test_missing_binary_fails_closed() -> None:
    fake = FakeHerdr()
    fake.session_error = True
    with pytest.raises(AmbiguousSessionError):
        require_unambiguous(SessionSelection(None, "default"), fake.deps())


# ----------------------------------------------------------------- config
def test_absent_default_config_is_empty_but_requested_missing_is_refused(
    tmp_path: Path,
) -> None:
    assert load_herdr_config(env={"XDG_CONFIG_HOME": str(tmp_path)}).aliases == {}
    with pytest.raises(HerdrDistributionError, match="not found"):
        load_herdr_config(tmp_path / "missing.toml")
    with pytest.raises(HerdrDistributionError, match="not found"):
        load_herdr_config(env={"DEVXKIT_HERDR_CONFIG": str(tmp_path / "nope.toml")})


def test_valid_config_binds_alias_to_real_canonical_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    link = tmp_path / "link"
    link.symlink_to(repo)
    config = load_herdr_config(
        _config(tmp_path, f'schema_version = 1\n[[space]]\npath = "{link}"\nlabel = "API"\n')
    )
    assert config.aliases == {os.path.realpath(repo): "API"}
    assert config.session is None


@pytest.mark.parametrize(
    "text",
    [
        "schema_version = true\n",
        "schema_version = 2\n",
        "schema_version = 1\nextra = 1\n",
        'schema_version = 1\n[herdr]\nsession = "a\\n"\n',
        'schema_version = 1\n[[space]]\npath = "rel/path"\nlabel = "A"\n',
        'schema_version = 1\n[[space]]\npath = "/x"\nlabel = "A\\n"\n',
        'schema_version = 1\n[[space]]\npath = "/x"\nlabel = "two words"\n',
        'schema_version = 1\n[[space]]\npath = "/x"\nlabel = "A"\nfoo = 1\n',
        'schema_version = 1\n[[space]]\npath = "/x"\nlabel = "A"\n'
        '[[space]]\npath = "/y"\nlabel = "A"\n',
        'schema_version = 1\n[[space]]\npath = "/x"\nlabel = "A"\n'
        '[[space]]\npath = "/x"\nlabel = "B"\n',
        "not toml [",
    ],
)
def test_invalid_config_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(HerdrDistributionError):
        load_herdr_config(_config(tmp_path, text))


def test_config_must_be_a_small_regular_file(tmp_path: Path) -> None:
    big = _config(tmp_path, "#" * (MAX_CONFIG_BYTES + 1))
    with pytest.raises(HerdrDistributionError, match="exceed"):
        load_herdr_config(big)
    fifo = tmp_path / "fifo.toml"
    os.mkfifo(fifo)
    with pytest.raises(HerdrDistributionError, match="regular file"):
        load_herdr_config(fifo)
    with pytest.raises(HerdrDistributionError, match="regular file"):
        load_herdr_config(tmp_path)


def test_space_limit(tmp_path: Path) -> None:
    spaces = {
        "schema_version": 1,
        "space": [{"path": f"/p{i}", "label": f"L{i}"} for i in range(101)],
    }
    with pytest.raises(HerdrDistributionError, match="at most"):
        parse_herdr_config(spaces, tmp_path / "x.toml")


def _cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake: FakeHerdr) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("DEVXKIT_HERDR_CONFIG", raising=False)
    monkeypatch.delenv("DEVXKIT_HERDR_SESSION", raising=False)
    for module in ("cli", "reconcile", "cleanup", "observe"):
        monkeypatch.setattr(f"devxkit.herdr.{module}.default_herdr_deps", fake.deps, raising=False)


def test_cli_fails_closed_for_unselected_named_server_and_stopped_configured_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    from typer.testing import CliRunner

    from devxkit.herdr.cli import app

    fake = FakeHerdr()
    fake.sessions = [{"name": "work", "running": True}]
    _cli_env(monkeypatch, tmp_path, fake)
    runner = CliRunner()
    for command in ("reconcile", "cleanup", "panes", "observe"):
        result = runner.invoke(app, ["cockpit", command, "--json"])
        assert result.exit_code == 3, command
        assert "work" in result.output
    assert not _mutating(fake)

    # A configured named server that is not running never falls back to default.
    fake.running = False
    config_dir = tmp_path / "devxkit"
    config_dir.mkdir()
    (config_dir / "herdr.toml").write_text(
        'schema_version = 1\n[herdr]\nsession = "eng"\n', encoding="utf-8"
    )
    result = runner.invoke(app, ["cockpit", "reconcile", "--json"])
    assert result.exit_code == 3
    assert json.loads(result.stdout)["session"] == {"name": "eng", "source": "config"}
    assert all(call[1:3] == ["--session", "eng"] for call in fake.calls if "--session" in call)
    assert not _mutating(fake)


def _mutating(fake: FakeHerdr) -> list[list[str]]:
    return [c for c in fake.calls if any(k in c for k in ("close", "create", "rename", "run"))]
