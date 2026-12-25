"""Exercise the actual Python log opener embedded in the Windows launcher."""

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts/bhm-detached.ps1"
LIMIT = 5 * 1024 * 1024


def opener():
    script = SCRIPT.read_text("utf8")
    code = (
        "MAX_BYTES ="
        + script.split("MAX_BYTES =", 1)[1].split("with log(stdout)", 1)[0]
    )
    namespace = {"Path": Path, "sys": sys, "os": os, "uuid": uuid}
    exec(code, namespace)
    if os.name != "nt":
        namespace["append_handle"] = lambda path, exclusive=False: path.open(
            "xb" if exclusive else "ab"
        )
    return namespace["log"]


def test_repeated_rotation_preserves_archives_and_appends_below_limit(tmp_path):
    log = opener()
    path = tmp_path / "out.log"
    for marker in (b"a", b"b"):
        with log(path) as output:
            output.write(marker * LIMIT)
    for marker in (b"next", b"-again"):
        with log(path) as output:
            output.write(marker)
    assert path.read_bytes() == b"next-again"
    assert (tmp_path / "out.log.1").read_bytes() == b"a" * LIMIT
    assert sorted(p.read_bytes() for p in tmp_path.glob("out.log.*")) == [
        b"a" * LIMIT,
        b"b" * LIMIT,
    ]


def test_concurrent_rotation_rechecks_the_new_log(tmp_path, monkeypatch):
    path = tmp_path / "out.log"
    path.write_bytes(b"a" * LIMIT)
    rename = Path.rename

    def raced(source, target):
        rename(source, target)
        source.write_bytes(b"fresh")
        raise FileExistsError

    monkeypatch.setattr(Path, "rename", raced)
    with opener()(path) as output:
        output.write(b" tail")
    assert path.read_bytes() == b"fresh tail"
    assert (tmp_path / "out.log.1").stat().st_size == LIMIT


def test_permission_denial_is_not_a_rotation_race(tmp_path, monkeypatch):
    path = tmp_path / "out.log"
    path.write_bytes(b"a" * LIMIT)

    def denied(*args):
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "rename", denied)
    with pytest.raises(PermissionError):
        opener()(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows handle sharing")
def test_double_lock_preserves_both_files(tmp_path):
    path = tmp_path / "out.log"
    fallback = tmp_path / "out.active.log"
    path.write_bytes(b"a" * LIMIT)
    fallback.write_bytes(b"b" * LIMIT)
    with path.open("rb"), fallback.open("ab"), opener()(path) as output:
        output.write(b"next")
    assert path.read_bytes() == b"a" * LIMIT
    assert fallback.read_bytes() == b"b" * LIMIT
    (new,) = set(tmp_path.glob("*.log")) - {path, fallback}
    assert new.read_bytes() == b"next"


@pytest.mark.skipif(os.name != "nt", reason="Windows handle sharing")
def test_inherited_writer_can_finish_in_archive(tmp_path):
    log = opener()
    path = tmp_path / "out.log"
    with log(path) as old:
        old.write(b"a" * LIMIT)
        with log(path) as new:
            new.write(b"new")
        old.write(b"-late")
    assert path.read_bytes() == b"new"
    assert (tmp_path / "out.log.1").read_bytes() == b"a" * LIMIT + b"-late"


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell")
def test_detached_restarts_with_locked_reader_and_legacy_writer(tmp_path):
    runner = tmp_path / "launch.ps1"
    runner.write_text(
        "param($Script, $Root, $Python)\n"
        "$ErrorActionPreference = 'Stop'\n"
        ". $Script\n"
        "foreach ($n in 1,2) {\n"
        "  $childId = Start-BhmDetachedHidden -FilePath $Python -WorkingDirectory $Root "
        "-StdoutPath (Join-Path $PSScriptRoot 'out.log') "
        "-StderrPath (Join-Path $PSScriptRoot 'err.log') "
        "-ArgumentList @('-I','-S',(Join-Path $PSScriptRoot 'child.py'),[string]$n)\n"
        "  Get-Process -Id $childId -ErrorAction SilentlyContinue | Wait-Process -Timeout 10\n"
        "}\n"
    )
    (tmp_path / "child.py").write_text(
        "import sys\n"
        "for stream in (sys.stdout, sys.stderr):\n"
        "    stream.buffer.write(b'x' * 5242880 if sys.argv[1] == '1' else b'new')\n"
    )
    out, err = tmp_path / "out.log", tmp_path / "err.log"
    for path in (out, err):
        path.write_bytes(b"a" * LIMIT)
    with out.open("rb"), err.open("ab") as writer:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                runner,
                SCRIPT,
                ROOT,
                sys.executable,
            ],
            capture_output=True,
            timeout=30,
            text=True,
            errors="replace",
        )
        assert result.returncode == 0, result.stderr
        writer.write(b"-late")
        for path in (out, err):
            assert path.with_suffix(".active.log").read_bytes() == b"new"
            assert path.with_suffix(".active.log.1").read_bytes() == b"x" * LIMIT
    for path in (out, err):
        with opener()(path) as output:
            output.write(b"resumed")
        assert path.read_bytes() == b"resumed"
        tail = b"-late" if path == err else b""
        assert path.with_suffix(".log.1").read_bytes() == b"a" * LIMIT + tail
