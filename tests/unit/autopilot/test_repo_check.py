"""Check repo reads the test command from a repository's own CI and project
files through the GitHub API."""

import base64
import json
from typing import Any

from duckterm.autopilot import repo_check


def _github(files: dict[str, str]) -> Any:
    def get(path: str) -> Any:
        rel = path.removeprefix("/repos/o/r/contents/")
        if rel == ".github/workflows":
            return [{"name": n.rsplit("/", 1)[1]} for n in files if n.startswith(".github/")]
        if rel in files:
            return {"content": base64.b64encode(files[rel].encode()).decode()}
        return None

    return get


CI = """jobs:
  test:
    steps:
      - run: pip install -e .[dev]
      - run: .venv/bin/python -m pytest tests/unit -q  # the gate
      - name: web
        run: npm run test --prefix web
      - run: |
          pytest -q
      - run: python -m unittest discover -s tests -t . -v
"""


def test_ci_test_steps_come_first_then_project_files_without_repeats() -> None:
    files = {
        ".github/workflows/ci.yml": CI,
        "package.json": json.dumps({"scripts": {"test": "vitest run"}}),
        "pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n",
        "Makefile": "build:\n\tcc x.c\ntest:\n\t./run-tests\n",
    }
    found = repo_check.check(_github(files), "o/r")
    assert found == [
        {
            "command": ".venv/bin/python -m pytest tests/unit -q",
            "source": ".github/workflows/ci.yml",
        },
        {"command": "npm run test --prefix web", "source": ".github/workflows/ci.yml"},
        {
            "command": "python -m unittest discover -s tests -t . -v",
            "source": ".github/workflows/ci.yml",
        },
        {"command": "npm test", "source": "package.json"},
        {"command": "python -m pytest -q", "source": "pyproject.toml"},
        {"command": "make test", "source": "Makefile"},
    ]


def test_a_repository_with_no_tests_found_says_none() -> None:
    files = {"README.md": "hi", "package.json": json.dumps({"scripts": {"build": "tsc"}})}
    assert repo_check.check(_github(files), "o/r") == []
    assert repo_check.check(_github({"package.json": "{not json"}), "o/r") == []
