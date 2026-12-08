"""Guard against shipping an incomplete tree.

An unanchored "storage/" line in .gitignore once swallowed the app/storage
package: the working tree built fine, the deployed checkout crashed with
ModuleNotFoundError. These checks make that failure show up here instead.
"""

from __future__ import annotations

import importlib
import pkgutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tracked_files() -> set[Path] | None:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "app"],
            cwd=ROOT,
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None  # no git available (e.g. inside the runtime image)
    return {ROOT / part for part in out.split("\0") if part}


def test_every_source_file_is_committed():
    tracked = _tracked_files()
    if tracked is None:
        pytest.skip("git is not available here")

    on_disk = {
        path
        for path in (ROOT / "app").rglob("*.py")
        if "__pycache__" not in path.parts
    }
    missing = sorted(str(p.relative_to(ROOT)) for p in on_disk - tracked)
    assert not missing, (
        "these files exist but git does not track them, so a fresh clone or a "
        "Docker build from the repository would be broken: " + ", ".join(missing)
    )


def test_every_subpackage_imports():
    """Catches a package that lost its __init__.py or a broken import chain."""
    import app

    failures = []
    for module in pkgutil.walk_packages(app.__path__, prefix="app."):
        try:
            importlib.import_module(module.name)
        except Exception as exc:  # noqa: BLE001 - report all of them at once
            failures.append(f"{module.name}: {type(exc).__name__}: {exc}")
    assert not failures, "; ".join(failures)
