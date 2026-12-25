from pathlib import Path

import pytest

from blackholememory.code_graph import extract_code_graph, parser_capability_matrix
from blackholememory.repository_index_discovery import (
    _path_filter_reason,
    _read_candidate,
)
from blackholememory.repository_index_types import RepositoryCandidate

HOOK = "scripts/git-hooks/pre-commit"
SPEC = "a = Analysis([])\np = PYZ(a.pure)\napp = EXE(p)\n"


def _read(root: Path, relative: str, data: bytes):
    assert _path_filter_reason(relative) is None
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    stat = target.stat()
    return _read_candidate(
        root,
        RepositoryCandidate(relative, stat.st_size, stat.st_mtime_ns, "tracked"),
    )


def test_static_format_selection_and_registry(tmp_path):
    samples = {
        "bundle.spec": (SPEC + "raise RuntimeError('must never execute')", "python"),
        HOOK: ("#!/bin/sh\ncheck() { return 0; }\n", "shell"),
        "tools/start.CMD": ("@echo off\n", "text"),
        ".dockerignore": ("build/\n", "text"),
    }
    files = []
    for path, (body, language) in samples.items():
        file, skipped = _read(tmp_path, path, body.encode())
        assert skipped is None and file["language"] == language
        assert "content" not in file
        files.append(file)
    assert files[-1]["file_kind"] == "configuration"
    graph = extract_code_graph(
        {
            "root_id": "demo",
            "project": "demo",
            "root_path": str(tmp_path),
            "snapshot_id": "fixtures",
            "files": files,
        }
    )
    matrix = {row["language"]: row for row in parser_capability_matrix()["languages"]}
    assert len(graph["parse_results"]) == len(files)
    for row in graph["parse_results"]:
        path = row["path"]
        language = samples[path][1]
        extension = Path(path).suffix.casefold() or path
        assert extension in matrix[language]["extensions"]
        assert row["language"] == language
        assert row["status"] == matrix[language]["status"]
        assert row["status"] == ("metadata-only" if language == "text" else "parsed")


@pytest.mark.parametrize(
    "relative,data",
    [
        ("app.spec", "Name: package\nVersion: 1.0\n%build"),
        ("app.spec", "# Analysis() PYZ() EXE()"),
        ("app.spec", "a = Analysis([])\nb = PYZ(a.pure)"),
        ("app.spec", SPEC + "bad syntax!"),
        pytest.param("app.spec", SPEC + "#" * 131_073, id="oversized-recipe"),
        (HOOK, "echo missing header"),
        (HOOK, "#!/bin/shadow\n"),
        (HOOK, "#!/usr/bin/env python\n"),
    ],
)
def test_ambiguous_format_is_not_admitted(tmp_path, relative, data):
    file, skipped = _read(tmp_path, relative, data.encode())
    assert not file and skipped.reason == "unsupported-type"


@pytest.mark.parametrize(
    "relative", ["pre-commit", "nested/" + HOOK, ".dockerignore.local"]
)
def test_no_blanket_admission_of_extensionless_files(relative):
    assert _path_filter_reason(relative) == "unsupported-type"


@pytest.mark.parametrize("relative", ["app.spec", HOOK, ".dockerignore", "open.cmd"])
def test_new_formats_keep_path_and_content_checks(tmp_path, relative):
    assert _path_filter_reason("secrets/" + relative) == "secret-path"
    assert _path_filter_reason("build/" + relative) == "blocked-directory"
    for payload, reason in [
        (b"\x00", "binary"),
        (b"\xff", "non-utf8"),
        (b"token=" + b"fixture" * 6, "secret-content"),
    ]:
        file, skipped = _read(tmp_path, relative, payload)
        assert not file and skipped.reason == reason
