"""Exercise the actual Python log opener embedded in the Windows launcher."""

from pathlib import Path
import sys
import pytest


def opener():
    script = (Path(__file__).parents[2] / "scripts/bhm-detached.ps1").read_text("utf8")
    code = (
        "def log(path):"
        + script.split("def log(path):", 1)[1].split("with log(stdout)", 1)[0]
    )
    namespace = {"Path": Path, "sys": sys}
    exec(code, namespace)
    return namespace["log"]


def test_rotate_after_reader_releases_file(tmp_path, monkeypatch, capsys):
    log = opener()
    path = tmp_path / "out.log"
    with log(path) as output:
        output.write(b"a" * (5 * 1024 * 1024))
    with monkeypatch.context() as patch:

        def locked(*args):
            exc = PermissionError()
            exc.winerror = 32
            raise exc

        patch.setattr(Path, "replace", locked)
        with log(path) as output:
            output.write(b"more")
    assert "rotation deferred" in capsys.readouterr().err
    with log(path) as output:
        output.write(b"next")
    assert path.read_bytes() == b"next"
    assert (tmp_path / "out.log.1").read_bytes().endswith(b"more")


def test_permission_denial_is_not_a_rotation_race(tmp_path, monkeypatch):
    path = tmp_path / "out.log"
    path.write_bytes(b"a" * (5 * 1024 * 1024))

    def denied(*args):
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "replace", denied)
    with pytest.raises(PermissionError):
        opener()(path)
