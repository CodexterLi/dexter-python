#!/usr/bin/env python3
"""Create a new project from this scaffold.

    make new-project NAME=shop DIR=../shop
    make new-project NAME=acme-shop DIR=~/code/acme-shop TITLE="Acme Shop"
    make check-new-project      # create one in a temporary directory and check it is clean

It copies the scaffold as it is in the working tree (tracked files and new
ones, nothing git ignores: no local configuration, keys or build output) into
DIR, turns it into a project of its own, and starts a fresh git repository
there. The scaffold itself is not touched.

A new project carries no trace of the scaffold or of the family it belongs to:
  - the scaffold's name becomes the project's name in every form it appears in:
    pyproject.toml and uv.lock, configuration, Docker resources, database
    name, the error domain, documentation. The Python package stays `app`;
  - what only the scaffold needs is left out: a line containing the marker
    "scaffold-only", and everything from a line containing
    "scaffold-only:begin" to the one containing "scaffold-only:end";
  - "<!-- project-only: text -->", "# project-only: text" and "// project-only: text"
    become "text": wording a project needs where the scaffold says something else;
  - the scaffold's history stays behind: a project starts with no changelog,
    and the change history of each feature document (section 5) starts empty;
  - a line carrying "scaffold:keep" is copied without renaming, the marker removed.

Before the repository is started the new project is searched for the
scaffold's name, the names of the family, the word scaffold and its Chinese
form; anything found stops the run.

Standard library only, so it runs wherever the scaffold is checked out.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# ---- What this scaffold is called ---- scaffold:keep
OWN_NAME = "dexter-python"  # scaffold:keep
# How the Go module paths of this repository start, or None when it has none,
# and the directories that follow it in a module path.
GO_MODULE = None
GO_MODULE_DIRS: list[str] = []
# The other scaffolds of the family. A new project must not mention them; they
# are protected from renaming only so that a leftover is reported as what it is.
FAMILY = [
    "dexter-go",
    "dexter-full",
    "dexter-vite",
    "dexter-frontend",
]  # scaffold:keep
# Placeholder domains of the scaffold's own deployment, and what they become.
DOMAINS = {
    "api.dexter.my": "api.example.com",
    "dexter.my": "example.com",
}  # scaffold:keep
# The family name that also stands alone (the error domain, the brand).
BRAND = "dexter"  # scaffold:keep
# What to run first in the new project.
FIRST_COMMANDS = "make install && make test"

ROOT = Path(__file__).resolve().parent.parent
KEEP_MARKER = "scaffold:keep"
KEEP_COMMENT = re.compile(r"\s*(?:#|//|<!--)?\s*scaffold:keep\b(?:\s*-->)?")
ONLY_LINE = "scaffold-only"
# A block marker is a comment of its own kind: <!-- … -->, # … or // …, so prose that names it is not one.
ONLY_BEGIN = re.compile(r"(?:<!--|#|//)\s*scaffold-only:begin\b")
ONLY_END = re.compile(r"(?:<!--|#|//)\s*scaffold-only:end\b")
PROJECT_ONLY = re.compile(r"<!--\s*project-only:\s*(.*?)\s*-->|(?:#|//)\s*project-only:\s?(.*)$")
# Not copied (path prefixes): creating projects is the scaffold's job, not a
# project's; so are the documents about it.
SCAFFOLD_ONLY = (
    "scripts/new_project.py",
    "docs/features/脚手架/",
)
# The scaffold's own history; a project starts its changelog empty.
CHANGELOG_MONTH = re.compile(r"^docs/changelog/\d{4}-\d{2}\.md$")
CHANGELOG_INDEX = "docs/changelog/README.md"
CHANGELOG_ENTRY = re.compile(r"^- \[\d{4}-\d{2}\]\(\d{4}-\d{2}\.md\)\s*$")
# A feature document's change history (section 5) is the scaffold's too: the
# rows of its table are left out, the table head stays.
FEATURE_DOC = re.compile(r"^docs/features/.+\.md$")
FEATURE_HISTORY = re.compile(r"^## 5\. ")
TABLE_RULE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")
# Generated protobuf code embeds its options in a length-prefixed descriptor
# that a text replacement would corrupt; only its imports are rewritten. The
# descriptor keeps the old go_package until the code is regenerated (make proto),
# which nothing reads at run time.
GENERATED_PROTO = re.compile(r"\.pb\.go$")
# A line that sets the database name, where the snake form is the one that needs no quoting.
DATABASE_NAME = re.compile(r"\b(?:DB_NAME|POSTGRES_DB)\b")
NAME_FORM = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
ANY_CASE = re.compile(BRAND, re.IGNORECASE)
# What a clean project must not contain.
TRACE = re.compile(rf"{BRAND}|scaffold|脚手架|project-only", re.IGNORECASE)


def fail(message: str) -> None:
    sys.exit(f"new-project: {message}")


class Names:
    """The forms the new project's name takes."""

    def __init__(self, name: str, module: str | None, title: str | None) -> None:
        if not NAME_FORM.match(name):
            fail(f"{name!r} is not a usable name: lower-case words joined by hyphens, e.g. shop or acme-shop")
        if TRACE.search(name):
            fail("the new project needs a name of its own")
        self.kebab = name
        self.snake = name.replace("-", "_")
        self.upper = self.snake.upper()
        self.title = title or " ".join(part.capitalize() for part in name.split("-"))
        self.module = (module or name).rstrip("/")

    def form_of(self, match: re.Match[str]) -> str:
        """The form that replaces one occurrence of the scaffold's name."""
        found, text, end = match.group(0), match.string, match.end()
        if found.isupper():
            return self.upper
        if found[0].isupper():
            return self.title
        if text[end : end + 1] == "_" or DATABASE_NAME.search(text):
            return self.snake  # a database name: no hyphen, so SQL needs no quotes
        return self.kebab


def scaffold_files() -> list[Path]:
    """Everything of the scaffold that belongs in a new project, relative to ROOT."""
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.decode()
    return [
        Path(path)
        for path in listed.split("\0")
        if path and not path.startswith(SCAFFOLD_ONLY) and not CHANGELOG_MONTH.match(path) and (ROOT / path).is_file()
    ]


def drop_feature_history(lines: list[str]) -> list[str]:
    """Leave out the rows of a feature document's change history table."""
    result, in_history, past_rule = [], False, False
    for line in lines:
        if line.startswith("## "):
            in_history, past_rule = bool(FEATURE_HISTORY.match(line)), False
        elif in_history and line.startswith("|"):
            if past_rule:
                continue
            past_rule = bool(TABLE_RULE.match(line.rstrip("\r\n")))
        result.append(line)
    return result


def strip_scaffold_only(text: str, path: Path) -> str:
    """Leave out what only the scaffold needs, and put in what only a project needs."""
    result, skipping = [], False
    for line in text.splitlines(keepends=True):
        if ONLY_BEGIN.search(line):
            if skipping:
                fail(f"{path}: scaffold-only:begin inside another one")
            skipping = True
        elif ONLY_END.search(line):
            if not skipping:
                fail(f"{path}: scaffold-only:end without scaffold-only:begin")
            skipping = False
        elif not skipping and ONLY_LINE not in line:
            result.append(
                PROJECT_ONLY.sub(lambda match: match.group(1) if match.group(1) is not None else match.group(2), line)
            )
    if skipping:
        fail(f"{path}: scaffold-only:begin is never closed")
    if path.as_posix() == CHANGELOG_INDEX:
        result = [line for line in result if not CHANGELOG_ENTRY.match(line)]
    if FEATURE_DOC.match(path.as_posix()):
        result = drop_feature_history(result)
    return "".join(result)


def rename_module(text: str, names: Names) -> str:
    """Rewrite the Go module paths: the scaffold's prefix at the start of a path."""
    if GO_MODULE is None:
        return text
    prefix, dirs = re.escape(GO_MODULE), "|".join(GO_MODULE_DIRS)
    # "<prefix>/pkg/..." in an import, a go.mod line, a proto option, a script.
    text = re.sub(rf"(?<![A-Za-z0-9_./-]){prefix}/(?=(?:{dirs})\b)", names.module + "/", text)
    # A module that is the prefix itself: `module <prefix>`.
    return re.sub(rf"(?m)^module {prefix}$", f"module {names.module}", text)


def rename_imports(text: str, names: Names) -> str:
    """Rewrite the module paths in the import declarations of a Go file and nowhere else."""
    result, in_block = [], False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped == "import (":
            in_block = True
        elif in_block and stripped == ")":
            in_block = False
        elif in_block or stripped.startswith('import "'):
            line = rename_module(line, names)
        result.append(line)
    return "".join(result)


def own_forms(names: Names) -> list[tuple[str, str]]:
    """The scaffold's own name in each form it is written in, and what each becomes."""
    words = OWN_NAME.split("-")
    return [
        (OWN_NAME, names.kebab),
        ("_".join(words), names.snake),
        ("_".join(words).upper(), names.upper),
        (" ".join(word.capitalize() for word in words), names.title),
    ]


def rename_line(line: str, names: Names) -> str:
    """Rename the project in one line."""
    if KEEP_MARKER in line:
        body = line.rstrip("\r\n")
        return KEEP_COMMENT.sub("", body) + line[len(body) :]
    for old, new in DOMAINS.items():
        line = line.replace(old, new)

    # The other scaffolds keep their names, so that a mention left behind is
    # reported as one instead of turning into a name that does not exist.
    shelved: list[str] = []

    def shelve(match: re.Match[str]) -> str:
        shelved.append(match.group(0))
        return f"\0{len(shelved) - 1}\0"

    line = re.sub("|".join(re.escape(name) for name in sorted(FAMILY, key=len, reverse=True)), shelve, line)
    for form, new in own_forms(names):
        line = line.replace(form, new)
    line = ANY_CASE.sub(names.form_of, line)
    return re.sub(r"\0(\d+)\0", lambda match: shelved[int(match.group(1))], line)


def rewrite(path: Path, text: str, names: Names) -> str:
    if GENERATED_PROTO.search(path.name):
        return rename_imports(text, names)
    text = strip_scaffold_only(text, path)
    return "".join(rename_line(line, names) for line in rename_module(text, names).splitlines(keepends=True))


def create(target: Path, names: Names) -> int:
    rewritten = 0
    for relative in scaffold_files():
        source, destination = ROOT / relative, target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            text = source.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            shutil.copy2(source, destination)  # binary: copied as it is
            continue
        result = rewrite(relative, text, names)
        destination.write_text(result, encoding="utf-8")
        shutil.copymode(source, destination)
        rewritten += result != text
    return rewritten


def finish(target: Path) -> None:
    """Sort the imports the new module path moved, and start the repository."""
    if GO_MODULE is not None and shutil.which("gofmt"):
        subprocess.run(["gofmt", "-w", "."], cwd=target, check=True)
    subprocess.run(["git", "init", "--quiet"], cwd=target, check=True)


def leftovers(target: Path) -> list[str]:
    """Every line of the new project that still speaks of the scaffold or its family."""
    found = []
    for path in sorted(target.rglob("*")):
        relative = path.relative_to(target)
        if not path.is_file() or ".git" in relative.parts or GENERATED_PROTO.search(path.name):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(lines, 1):
            if TRACE.search(line):
                found.append(f"  {relative}:{number}: {line.strip()[:120]}")
    return found


def check() -> None:
    """Create a project in a temporary directory and fail if anything of the scaffold is left in it."""
    with tempfile.TemporaryDirectory() as parent:
        target = Path(parent) / "acme-shop"
        create(target, Names("acme-shop", None, None))
        remaining = leftovers(target)
    if remaining:
        print("check-new-project: a new project would still contain:\n" + "\n".join(remaining), file=sys.stderr)
        sys.exit(1)
    print("check-new-project: a new project is clean")


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a new project from this scaffold.")
    parser.add_argument(
        "--check", action="store_true", help="create one in a temporary directory and check it is clean"
    )
    parser.add_argument("--name", help="project name: lower-case words joined by hyphens")
    parser.add_argument("--dir", help="where to create it; must not exist yet, or be empty")
    parser.add_argument("--module", help="Go module path prefix (default: the name)")
    parser.add_argument("--title", help="the name as people read it (default: the name, capitalized)")
    args = parser.parse_args()

    if args.check:
        check()
        return
    if not args.name or not args.dir:
        parser.error("--name and --dir are required")

    names = Names(args.name, args.module or None, args.title or None)
    target = Path(args.dir).expanduser().resolve()
    if target == ROOT or ROOT in target.parents:
        fail("create the project outside the scaffold")
    if target.exists() and any(target.iterdir()):
        fail(f"{target} exists and is not empty")

    rewritten = create(target, names)
    remaining = leftovers(target)
    if remaining:
        fail(
            f"stopped before git init: {target} still contains the scaffold's traces. "
            "Mark these lines scaffold-only in the scaffold (or reword them), delete the directory and run again:\n"
            + "\n".join(remaining)
        )
    finish(target)

    print(f"{names.title} is in {target}  ({rewritten} files renamed)")
    if GO_MODULE is not None:
        print(f"  Go modules: {names.module}/...")
    print(f"""
Before the first commit, look at:
  - the configuration and deploy/ : domains (example.com), database name, CORS origins, image registry
  - README.md, AGENTS.md and docs/product/ : say what {names.title} is for (CLAUDE.md only imports AGENTS.md)
Then: {FIRST_COMMANDS}""")


if __name__ == "__main__":
    main()
