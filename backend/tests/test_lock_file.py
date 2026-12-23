"""requirements-lock.txt: the exact versions the suite passed with, used by every install command and by CI.

pip's ``-c`` constrains only the packages the lock lists, so one that is missing from it is installed at its newest
version and nothing says so. Here: every package of requirements.txt is pinned. What those packages pull in is checked
where a clean install exists: .github/workflows/tests.yml compares ``pip freeze`` with the lock.
"""

from __future__ import annotations

import re

from backend.tests.conftest import ROOT

# The name ends in .txt on purpose: GitHub's dependency graph, which Dependabot's alerts use, skips a pip requirements
# file that ends in .lock.
LOCK = "requirements-lock.txt"
INSTALL_DOCS = (".github/workflows/tests.yml", "README.md", "CLAUDE.md", "docs/DEPLOY.md", LOCK)


def lines_of(name: str) -> list[str]:
    """The lines of a requirements file that name a package."""
    lines = (line.split("#")[0].strip() for line in (ROOT / name).read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def package(line: str) -> str:
    """The package a line names, in pip's one spelling (typing_extensions and typing-extensions are the same)."""
    return re.sub(r"[-_.]+", "-", re.match(r"[A-Za-z0-9._-]+", line).group(0)).lower()


def test_the_lock_pins_every_package_of_requirements_txt_exactly():
    locked = lines_of(LOCK)
    assert all(re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9.!+]+", line) for line in locked), locked
    names = [package(line) for line in locked]
    assert len(names) == len(set(names))
    missing = {package(line) for line in lines_of("requirements.txt")} - set(names)
    assert not missing, f"add these to {LOCK}, with everything they pull in: {sorted(missing)}"


def test_every_install_command_names_the_lock_and_ci_compares_the_install_with_it():
    for name in INSTALL_DOCS:
        text = (ROOT / name).read_text(encoding="utf-8")
        commands = re.findall(r"pip install -r requirements\.txt(?: -c (\S+))?", text)
        assert commands and set(commands) == {LOCK}, (name, commands)
        assert "requirements.lock" not in text, name
    workflow = (ROOT / INSTALL_DOCS[0]).read_text(encoding="utf-8")
    assert re.search(rf"run: diff <\(python -m pip freeze .*{re.escape(LOCK)}", workflow)
