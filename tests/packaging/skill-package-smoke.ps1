param(
    [Parameter(Mandatory)][string] $Package,
    [Parameter(Mandatory)][string] $Scratch
)
$ErrorActionPreference = 'Stop'
$Package = [IO.Path]::GetFullPath($Package)
$Scratch = [IO.Path]::GetFullPath($Scratch)
if (Test-Path -LiteralPath $Scratch) { throw 'Choose a new test directory.' }
New-Item -ItemType Directory -Path $Scratch | Out-Null
Expand-Archive -LiteralPath $Package -DestinationPath $Scratch
foreach ($file in @('setup-windows.ps1','install-skill.ps1')) {
    $errors = $null
    $tokens = $null
    $null = [Management.Automation.Language.Parser]::ParseFile((Join-Path $Scratch $file), [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw ($errors -join "; ") }
}
$packaged = Join-Path $Scratch 'skills'
$names = @(Get-ChildItem -LiteralPath $packaged -Directory | Select-Object -ExpandProperty Name)
if ($names.Count -ne 1 -or $names[0] -ne 'gccp7-native-cli') { throw "Unexpected skill set: $names" }
$src = Join-Path $packaged $names[0]
$installer = Join-Path $Scratch 'install-skill.ps1'
$gccp = Join-Path $Scratch 'fake-cli/gccp.exe'
$clean = Join-Path $Scratch 'clean/skills'
& $installer -SkillRoot $clean -Source $src -Gccp $gccp
if (!(Test-Path -LiteralPath (Join-Path $clean 'gccp7-native-cli/references/local-installation.md'))) { throw 'Clean install failed.' }
$fixture = Join-Path $Scratch 'upgrade/skills'
$legacy = Join-Path $fixture 'gccp7-quota-reuse'
$unrelated = Join-Path $fixture 'other-skill'
New-Item -ItemType Directory -Path $legacy,$unrelated | Out-Null
$entry = Join-Path $legacy 'SKILL.md'
Set-Content -LiteralPath $entry -Encoding UTF8 -Value @('---','name: other-name','---','name: gccp7-quota-reuse')
$rejected = $false
try { & $installer -SkillRoot $fixture -RemoveLegacySkill -CheckOnly } catch {
    if ($_.Exception.Message -notlike '*identity*') { throw }
    $rejected = $true
}
if (!$rejected) { throw 'Unexpected identity was not rejected.' }
Set-Content -LiteralPath $entry -Encoding UTF8 -Value @('---','name: gccp7-quota-reuse','---','# Local customization')
$hash = (Get-FileHash -LiteralPath $entry).Hash
$rejected = $false
try { & $installer -SkillRoot $fixture -CheckOnly } catch {
    if ($_.Exception.Message -notlike '*still active*') { throw }
    $rejected = $true
}
if (!$rejected -or !(Test-Path -LiteralPath $entry) -or (Get-FileHash -LiteralPath $entry).Hash -ne $hash) { throw 'Legacy was not protected.' }
& $installer -SkillRoot $fixture -Source $src -Gccp $gccp -RemoveLegacySkill
if (Test-Path -LiteralPath (Join-Path $Scratch 'upgrade/gccp7-skill-archive')) { throw 'Retired skill must not be archived.' }
if ((Test-Path -LiteralPath $legacy) -or !(Test-Path -LiteralPath $unrelated) -or !(Test-Path -LiteralPath (Join-Path $fixture 'gccp7-native-cli/SKILL.md'))) { throw 'Upgrade layout differs.' }
& $installer -SkillRoot $fixture -Source $src -Gccp $gccp
Write-Output 'Skill package passed: clean install, legacy stop, mismatched identity, explicit removal and repeat install.'
