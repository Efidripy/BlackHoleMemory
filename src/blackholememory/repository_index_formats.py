"""Static format recognition after the repository's normal content checks."""

from __future__ import annotations

import ast

PRE_COMMIT_PATH = "scripts/git-hooks/pre-commit"

# The inventory and discovery must agree about the parser used for each name.
SPECIAL_LANGUAGES = {
    "dockerfile": "dockerfile",
    "makefile": "makefile",
    "cmakelists.txt": "cmake",
    "procfile": "text",
    "justfile": "justfile",
    "rakefile": "text",
    "meson.build": "meson",
    "go.mod": "gomod",
    "go.sum": "gomod",
    "kconfig": "kconfig",
    "kconfigfile": "kconfig",
    "docker-bake.hcl": "hcl",
    "build": "starlark",
    "build.bazel": "starlark",
    "workspace": "starlark",
    "license": "markdown",
    "license.txt": "markdown",
    ".dockerignore": "text",
    PRE_COMMIT_PATH: "shell",
}


def matches_format(relative: str, content: str) -> bool:
    """Reject ambiguous files without invoking build tools or executing hooks."""
    if relative == PRE_COMMIT_PATH:
        return content.partition("\n")[0].rstrip("\r") in {
            "#!/bin/sh",
            "#!/bin/bash",
            "#!/usr/bin/env sh",
            "#!/usr/bin/env bash",
        }
    if not relative.casefold().endswith(".spec"):
        return True
    # RPM package specs share this extension. Only a bounded, syntactically
    # valid PyInstaller build recipe may enter the existing Python extractor.
    if len(content) > 131_072:
        return False
    try:
        module = ast.parse(content)
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return False
    calls = {
        stmt.value.func.id
        for stmt in module.body
        if isinstance(stmt, ast.Assign)
        and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Name)
    }
    return {"Analysis", "PYZ", "EXE"} <= calls
