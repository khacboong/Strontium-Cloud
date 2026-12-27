"""Choosing between the Python that is there and a new environment."""

import importlib.util
import json
import subprocess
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
    monkeypatch.setattr(start, "LOG", tmp_path / "logs" / "strontium.log")
    start.platform.platform()  # runs a program once and remembers the answer
    start.real_run, start.real_popen = start.run, start.subprocess.Popen
    monkeypatch.setattr(start, "is_locked", lambda: False)
    start.really_has, start.missing = start.has, set()
    monkeypatch.setattr(start, "has", lambda python, module: module not in start.missing)
    monkeypatch.setattr(sys, "stdin", type("Terminal", (), {"isatty": lambda self: True})())
    start.ran = []

    def call(command, **_):
        start.ran.append(command)
        if "venv" in command:
            start.python_in(Path(command[-1])).parent.mkdir(parents=True)
            start.python_in(Path(command[-1])).touch()
        return 0

    monkeypatch.setattr(start, "run", call)
    monkeypatch.setattr(start.subprocess, "Popen", lambda command, **_: start.ran.append(command))
    start.answers = []
    monkeypatch.setattr("builtins.input", lambda _: start.answers.pop(0))
    return start


def picked(start):
    return Path(json.loads(start.CHOICE.read_text())["python"])


def test_yes_creates_a_new_one_and_is_remembered(start, tmp_path):
    start.answers = ["what?", "yes"]
    start.main([])
    assert picked(start) == start.python_in(tmp_path / ".venv")
    assert "venv" in start.ran[0] and "pip" in start.ran[1] and start.ran[1][-1].endswith("[desktop,build]")
    start.ran.clear()
    start.main([])  # doesn't ask or install again
    assert len(start.ran) == 1 and "strontium" in start.ran[0]
    (tmp_path / "pyproject.toml").write_text("two")
    start.main([])  # an update installs again, still without asking
    assert "pip" in start.ran[1]


def test_packages_that_are_gone_come_back(start):
    start.answers = ["yes"]
    start.main(["build"])
    start.missing = {"PyInstaller"}
    start.ran.clear()
    start.main(["build"])
    assert "pip" in start.ran[0] and start.ran[0][-1].endswith("[desktop,build]") and start.ran[1][-1] == "build_client.py"


def test_an_older_installation_gets_the_build_tool(start, monkeypatch):
    start.answers = ["yes"]
    start.main([])
    start.missing = {"PyInstaller"}
    start.ran.clear()
    start.main([])
    assert "pip" in start.ran[0] and "strontium" in start.ran[1]
    # Without internet, the cloud still starts.
    ran = start.run
    monkeypatch.setattr(start, "run", lambda command, **env: ran(command, **env) or int("pip" in command))
    start.ran.clear()
    start.main([])
    assert "pip" in start.ran[0] and "strontium" in start.ran[1]
    with pytest.raises(SystemExit):
        start.main(["build"])


def test_packages_are_looked_for(start, monkeypatch):
    monkeypatch.setattr(start.subprocess, "Popen", start.real_popen)
    assert start.really_has(Path(sys.executable), "pytest") and not start.really_has(Path(sys.executable), "no_such_package")


def test_the_build_started_directly_installs_first(tmp_path):
    """As from the Run button of an editor, with a Python that has nothing."""
    (tmp_path / "start.py").write_text("import sys; print('start', *sys.argv[1:])")
    (tmp_path / "build_client.py").write_bytes((ROOT / "build_client.py").read_bytes())
    said = subprocess.run([sys.executable, "-S", tmp_path / "build_client.py", "--yes"], capture_output=True, text=True, timeout=60)
    assert said.stdout.splitlines()[-1] == "start build --yes", said.stderr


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


def test_the_log_has_everything_but_secrets(start, monkeypatch, capfd):
    monkeypatch.setattr(start.subprocess, "Popen", start.real_popen)
    code = """import sys
print("Setup code for the first account: HHNP-6NKG-7DTD")
print("https://192.168.1.2:8765/#join=AB2C-DEFG and https://a.example/s/TN4NKH9NeLsPVtjcqCj-wqn_", file=sys.stderr)
print("authtoken=2abcSECRET password: hunter22 naïve")
sys.exit(3)"""
    assert start.real_run([sys.executable, "-c", code]) == 3
    shown, log = capfd.readouterr().out, start.LOG.read_text("utf-8")
    assert "HHNP-6NKG-7DTD" in shown and "naïve" in shown
    for secret in ("HHNP", "DEFG", "wqn_", "SECRET", "hunter22"):
        assert secret not in log
    assert "Setup code for the first account" in log and "https://192.168.1.2:8765/" in log and "naïve" in log


def test_a_large_log_starts_again(start, monkeypatch):
    monkeypatch.setattr(start, "LOG_LIMIT", 10)
    start.save("the first long line")
    start.open_log([])
    assert "first" in start.LOG.with_name("strontium.old.log").read_text() and "first" not in start.LOG.read_text()


@pytest.mark.parametrize("mode, package, ends", [("client", "[desktop]", ["strontium", "--client"]), ("build", "[desktop,build]", ["build_client.py"])])
def test_client_and_build(start, mode, package, ends):
    start.answers = ["yes"]
    start.main([mode])
    assert start.ran[1][-1].endswith(package) and start.ran[-1][-len(ends) :] == ends
