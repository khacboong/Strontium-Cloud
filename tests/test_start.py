"""Choosing between the Python that is there and a new environment."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.fixture
def start(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("start_script", ROOT / "start.py")
    start = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(start)
    (tmp_path / "pyproject.toml").write_text("one")
    monkeypatch.setattr(start, "HERE", tmp_path)
    monkeypatch.setattr(start, "CHOICE", tmp_path / ".python-choice.json")
    monkeypatch.setattr(start, "is_locked", lambda: False)
    monkeypatch.setattr(sys, "stdin", type("Terminal", (), {"isatty": lambda self: True})())
    start.ran = []

    def call(command, **_):
        start.ran.append(command)
        if "venv" in command:
            start.python_in(Path(command[-1])).parent.mkdir(parents=True)
            start.python_in(Path(command[-1])).touch()
        return 0

    monkeypatch.setattr(start.subprocess, "call", call)
    monkeypatch.setattr(start.subprocess, "Popen", lambda command, **_: start.ran.append(command))
    monkeypatch.setattr(start.os, "execv", lambda _, command: start.ran.append(command))
    start.answers = []
    monkeypatch.setattr("builtins.input", lambda _: start.answers.pop(0))
    return start


def picked(start):
    return Path(json.loads(start.CHOICE.read_text())["python"])


def test_yes_creates_a_new_one_and_is_remembered(start, tmp_path):
    start.answers = ["what?", "yes"]
    start.main([])
    assert picked(start) == start.python_in(tmp_path / ".venv")
    assert "venv" in start.ran[0] and "pip" in start.ran[1] and start.ran[1][-1].endswith("[desktop]")
    start.ran.clear()
    start.main([])  # doesn't ask or install again
    assert len(start.ran) == 1 and "strontium" in start.ran[0]
    (tmp_path / "pyproject.toml").write_text("two")
    start.main([])  # an update installs again, still without asking
    assert "pip" in start.ran[1]


def test_no_uses_the_old_one(start, tmp_path):
    start.answers = ["n"]
    start.main(["server", "--port", "9000"])
    assert picked(start) == Path(sys.executable)
    assert not (tmp_path / ".venv").exists()
    assert start.ran[-1][-3:] == ["strontium.server", "--port", "9000"]


def test_an_existing_environment_is_never_replaced(start, tmp_path):
    (tmp_path / ".venv").mkdir()
    start.answers = ["y"]
    start.main([])
    assert picked(start) == start.python_in(tmp_path / ".venv-2")
    start.answers = ["n"]
    start.main(["--choose-python"])
    assert picked(start) == Path(sys.executable)


def test_a_locked_python_only_offers_a_new_one(start, monkeypatch):
    monkeypatch.setattr(start, "is_locked", lambda: True)
    start.answers = ["no"]
    with pytest.raises(SystemExit):
        start.main([])
    assert start.ran == [] and not start.CHOICE.exists()


def test_nobody_to_ask(start, monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    start.main(["server"])
    assert "venv" in start.ran[0]
