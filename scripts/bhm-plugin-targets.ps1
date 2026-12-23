# Shared by generation, drift checks and opt-in version validation.
function Resolve-BhmPluginTarget {
    param(
        [Parameter(Mandatory)]$Config,
        [Parameter(Mandatory)][string]$Id,
        [Parameter(Mandatory)][string]$Version,
        [Parameter(Mandatory)][string]$WorkspaceRoot,
        [string]$UserProfileRoot
    )
    $definitions = @($Config.generated_targets | Where-Object { $_.id -eq $Id })
    if ($definitions.Count -ne 1) { throw "Expected exactly one plugin target '$Id'." }
    $entry = $definitions[0]
    $base = if ($Id -eq 'workspace-marketplace') { $WorkspaceRoot } else { $UserProfileRoot }
    if ([string]::IsNullOrWhiteSpace($base)) { throw "Missing base directory for $Id." }
    $base = [IO.Path]::GetFullPath($base).TrimEnd('\', '/')
    function Resolve-ChildPath([string]$Parent, [string]$Template, [bool]$AllowRoot) {
        if ([string]::IsNullOrWhiteSpace($Template)) { throw "Empty path in $Id." }
        $value = $Template.Replace('<workspace-root>', $WorkspaceRoot).Replace('<user-profile>', $UserProfileRoot).Replace('<version>', $Version)
        if ($value -match '[<>]' -or ($value -split '[\\/]' -contains '..')) { throw "Invalid target template in $Id." }
        if (-not [IO.Path]::IsPathRooted($value)) { $value = Join-Path $Parent $value }
        $path = [IO.Path]::GetFullPath($value).TrimEnd('\', '/')
        if ($AllowRoot -and $path -eq $Parent) { return $path }
        $prefix = $Parent + [IO.Path]::DirectorySeparatorChar
        if (-not $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw "Target outside base directory for $Id." }
        for ($cursor = $path; $cursor -ne $Parent; $cursor = Split-Path -Parent $cursor) {
            if ((Test-Path -LiteralPath $cursor) -and ((Get-Item -Force -LiteralPath $cursor).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Reparse point in target for $Id."
            }
        }
        return $path
    }
    $root = Resolve-ChildPath $base $entry.root $false
    $plugin = Resolve-ChildPath $root $entry.plugin_path ($Id -eq 'codex-cache')
    if ($plugin -eq $root -and (Split-Path -Leaf $root) -ne $Version) { throw 'Cache root must be version-specific.' }
    $marketplace = if ($Id -eq 'workspace-marketplace') { Resolve-ChildPath $root $entry.marketplace_path $false }
    return [pscustomobject]@{ id = $Id; root = $root; plugin_path = $plugin; marketplace_path = $marketplace }
}
