param(
    [Parameter(Mandatory)][string] $SkillRoot,
    [string] $Source,
    [string] $Gccp,
    [switch] $RemoveLegacySkill,
    [switch] $KeepLocalInstallation,
    [switch] $CheckOnly
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($SkillRoot)
$legacyName = 'gccp7-quota-reuse'
$legacyPath = Join-Path $root $legacyName
$target = Join-Path $root 'gccp7-native-cli'
$legacy = Get-Item -LiteralPath $legacyPath -Force -ErrorAction SilentlyContinue
if ($legacy) {
    if (!$RemoveLegacySkill) {
        throw "Legacy skill is still active at $legacyPath. Rerun with -RemoveLegacySkill to remove it, or manually move it outside all skill search paths."
    }
    if (!$legacy.PSIsContainer -or ($legacy.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Legacy path is not an ordinary skill directory: $legacyPath. Inspect it manually."
    }
    if ($legacy.FullName -ne $legacyPath -or $legacy.Parent.FullName -ne $root.TrimEnd('\','/')) {
        throw "Legacy directory is outside the exact skill root: $legacyPath"
    }
    $pending = New-Object 'System.Collections.Generic.Queue[string]'
    $pending.Enqueue($legacy.FullName)
    while ($pending.Count) {
        foreach ($child in Get-ChildItem -LiteralPath ($pending.Dequeue()) -Force -ErrorAction Stop) {
            if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Legacy skill contains a link; inspect manually: $($child.FullName)"
            }
            if ($child.PSIsContainer) { $pending.Enqueue($child.FullName) }
        }
    }
    $entry = Join-Path $legacy.FullName 'SKILL.md'
    if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw "Missing legacy skill entry: $entry" }
    $parts = (Get-Content -LiteralPath $entry -Raw -Encoding UTF8) -split '(?m)^---[ \t]*\r?$', 3
    if ($parts.Count -ne 3 -or $parts[0].Trim() -or $parts[1] -notmatch '(?m)^name:[ \t]*gccp7-quota-reuse[ \t]*\r?$') {
        throw "Legacy directory identity could not be verified: $legacyPath. Inspect it manually."
    }
}
if ($CheckOnly) { return }
if (!$Source -or !$Gccp) { throw 'Specify the packaged skill and actual CLI path.' }
$required = @('SKILL.md', 'references/docs/agent-commands.md', 'references/docs/quantity-input.md',
    'references/docs/quota-reuse.md', 'references/docs/skill-knowledge.md')
foreach ($file in $required) {
    if (!(Test-Path -LiteralPath (Join-Path $Source $file) -PathType Leaf)) { throw "Incomplete main skill: $file" }
}
$main = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
if ($main -and (!$main.PSIsContainer -or ($main.Attributes -band [IO.FileAttributes]::ReparsePoint))) {
    throw "Main skill destination is not an ordinary directory: $target"
}
New-Item -ItemType Directory -Path $target -Force | Out-Null
Copy-Item -Path (Join-Path $Source '*') -Destination $target -Recurse -Force
$guide = Join-Path $target 'references/local-installation.md'
if (!$KeepLocalInstallation -or !(Test-Path -LiteralPath $guide -PathType Leaf)) {
    ('PowerShell: $gccp = ''{0}''. Run & $gccp doctor after opening a new terminal.' -f $Gccp.Replace("'","''")) |
        Set-Content -LiteralPath $guide -Encoding utf8
}
foreach ($file in $required) {
    $from = Join-Path $Source $file
    $to = Join-Path $target $file
    if ((Get-FileHash -LiteralPath $from).Hash -ne (Get-FileHash -LiteralPath $to).Hash) {
        throw "Installed skill verification failed: $file"
    }
}
if ($legacy) {
    # Recheck the exact directory after the main entry is installed and verified.
    $current = Get-Item -LiteralPath $legacyPath -Force
    if ($current.FullName -ne $legacyPath -or !$current.PSIsContainer -or
        ($current.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Legacy directory changed during installation: $legacyPath"
    }
    Remove-Item -LiteralPath $current.FullName -Recurse -Force -ErrorAction Stop
    if (Test-Path -LiteralPath $legacyPath) { throw "Removal could not be verified: $legacyPath" }
    Write-Output "Legacy skill removed: $legacyPath"
}
