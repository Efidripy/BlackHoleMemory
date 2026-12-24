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
import subprocess, sys
from pathlib import Path

cwd, stdout, stderr, *command = sys.argv[1:]
def log(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size >= 5 * 1024 * 1024:
            path.replace(str(path) + '.1')
    except FileNotFoundError:
        pass  # First start or another launcher already rotated the file.
    except PermissionError as exc:
        if getattr(exc, 'winerror', None) != 32:
            raise
        # A Windows reader can deny rename even when append is allowed.
        # Preserve its log and retry rotation at the next launch.
        print('BHM log rotation deferred (sharing violation)', file=sys.stderr)
    return path.open('ab')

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
