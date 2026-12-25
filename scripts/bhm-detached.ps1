# Keep caller pipes out of long-lived Windows processes, including when a
# GUI captures the parent shell. Python passes only the three selected handles.
function Start-BhmDetachedHidden {
  param(
    [Parameter(Mandatory)][string]$FilePath,
    [Parameter(Mandatory)][string[]]$ArgumentList,
    [Parameter(Mandatory)][string]$WorkingDirectory,
    [Parameter(Mandatory)][string]$StdoutPath,
    [Parameter(Mandatory)][string]$StderrPath
  )
  $python = Join-Path $WorkingDirectory '.venv\Scripts\python.exe'
  if (-not (Test-Path -LiteralPath $python)) { $python = (Get-Command python -ErrorAction Stop).Source }
  $executable = (Get-Command $FilePath -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
  $spawn = @'
import os, subprocess, sys, uuid
from pathlib import Path

cwd, stdout, stderr, *command = sys.argv[1:]
MAX_BYTES = 5 * 1024 * 1024

def append_handle(path, *, exclusive=False):
    # Descendants may retain stdout/stderr after the service exits. Allow
    # renaming their file and make each WriteFile append at the actual EOF.
    import _winapi, msvcrt
    FILE_APPEND_DATA = 4
    SHARE_READ_WRITE_DELETE = 7
    CREATE_NEW, OPEN_ALWAYS = 1, 4
    handle = _winapi.CreateFile(str(path), FILE_APPEND_DATA, SHARE_READ_WRITE_DELETE,
                                0, CREATE_NEW if exclusive else OPEN_ALWAYS, 0, 0)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(fd, 'wb', buffering=0)

def rotate(path):
    try:
        # Another launcher may claim .1 and create a fresh log between
        # stat and rename. Recheck the active file before each attempt.
        for attempt in range(3):
            if path.stat().st_size < MAX_BYTES:
                return
            suffix = '1' if attempt == 0 else uuid.uuid4().hex
            try:
                archive = Path(str(path) + '.' + suffix)
                if archive.exists():
                    raise FileExistsError
                path.rename(archive)
                return
            except FileExistsError:
                if attempt == 2:
                    raise
    except FileNotFoundError:
        pass  # First start or another launcher already rotated the file.

def log(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for candidate in (path, path.with_suffix('.active.log')):
        try:
            rotate(candidate)
            stream = append_handle(candidate)
        except PermissionError as exc:
            if getattr(exc, 'winerror', None) != 32:
                raise
            # A reader or a legacy inherited writer denied rename/open.
            continue
        if candidate != path:
            print('BHM log redirected (sharing violation):', candidate.name, file=sys.stderr)
        return stream
    candidate = path.with_suffix('.' + uuid.uuid4().hex + '.log')
    stream = append_handle(candidate, exclusive=True)
    print('BHM log redirected (sharing violation):', candidate.name, file=sys.stderr)
    return stream

with log(stdout) as out, log(stderr) as err:
    child = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                             stdout=out, stderr=err, close_fds=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    print(child.pid)
'@
  $childId = & $python -I -S -c $spawn $WorkingDirectory $StdoutPath $StderrPath $executable @ArgumentList
  if ($LASTEXITCODE -ne 0 -or $childId -notmatch '^[1-9][0-9]*$') { throw 'BHM detached process failed to start.' }
  return [int]$childId
}
