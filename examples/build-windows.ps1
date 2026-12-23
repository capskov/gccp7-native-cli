param([string] $Python = 'python', [string] $Output, [string] $WheelPython)

$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '..')
try {
    $version = (& $Python -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])").Trim()
    if ($LASTEXITCODE -ne 0 -or $version -cnotmatch '^\d+\.\d+\.\d+(?:\.dev\d+|rc\d+)?$') { throw 'Cannot read build version' }
    $moduleVersion = (& $Python -c "import sys; sys.path.insert(0,'src'); import gccp_foundation; print(gccp_foundation.__version__)").Trim()
    if ($LASTEXITCODE -ne 0 -or $moduleVersion -cne $version) { throw 'CLI and package versions differ' }
    if (-not $Output) { $Output = Join-Path $PWD "dist/build-$version" }
    $Output = [IO.Path]::GetFullPath($Output)
    if (Test-Path -LiteralPath $Output) { throw 'Choose a new build directory' }
    $bundle = Join-Path $Output 'package'
    New-Item -ItemType Directory -Path $bundle | Out-Null
    if (-not $WheelPython) { $WheelPython = $Python }
    & (Join-Path $PSScriptRoot "build-native-price-helper.ps1")
    & $WheelPython -m pip wheel --no-deps --no-build-isolation --wheel-dir $bundle .
    if ($LASTEXITCODE -ne 0) { throw 'CLI wheel build failed' }
    & $Python -m PyInstaller --noconfirm --onedir --windowed --name GCCP7-Price-Assistant --paths src --distpath $bundle --workpath (Join-Path $Output 'pyinstaller') --specpath $Output src/gccp_material_price_assistant/material_prices.py
    if ($LASTEXITCODE -ne 0) { throw 'Assistant build failed' }
    Rename-Item -LiteralPath (Join-Path $bundle 'GCCP7-Price-Assistant') -NewName 'price-assistant'
    Copy-Item -LiteralPath README.md, LICENSE, THIRD-PARTY-NOTICES.md, CHANGELOG.md, llms.txt -Destination $bundle
    Copy-Item -LiteralPath examples/setup-windows.ps1, examples/install-skill.ps1, examples/check-compatibility.ps1 -Destination $bundle
    Copy-Item -LiteralPath docs -Destination $bundle -Recurse
    $skills = Join-Path $bundle 'skills'
    New-Item -ItemType Directory -Path $skills | Out-Null
    Copy-Item -LiteralPath .agents/skills/gccp7-native-cli -Destination $skills -Recurse
    $references = Join-Path $skills 'gccp7-native-cli/references'
    New-Item -ItemType Directory -Path $references -Force | Out-Null
    Copy-Item -LiteralPath README.md, LICENSE, THIRD-PARTY-NOTICES.md, CHANGELOG.md, llms.txt -Destination $references
    foreach ($dest in @($bundle, $references)) {
        $skillLink = if ($dest -eq $bundle) { 'skills/gccp7-native-cli/SKILL.md' } else { '../SKILL.md' }
        foreach ($navigation in @('README.md', 'llms.txt')) {
            $page = Join-Path $dest $navigation
            $contents = Get-Content -LiteralPath $page -Raw -Encoding UTF8
            $contents.Replace('.agents/skills/gccp7-native-cli/SKILL.md', $skillLink) |
                Set-Content -LiteralPath $page -Encoding UTF8 -NoNewline
        }
    }
    Copy-Item -LiteralPath docs -Destination $references -Recurse
    $zip = Join-Path $Output "Gccp7NativeCli-v$version-Windows-Build.zip"
    Compress-Archive -Path (Join-Path $bundle '*') -DestinationPath $zip
    $hash = (Get-FileHash -LiteralPath $zip).Hash.ToLower()
    "$hash  $([IO.Path]::GetFileName($zip))" | Set-Content (Join-Path $Output 'SHA256SUMS.txt')
    Get-Item -LiteralPath $zip
} finally {
    Pop-Location
}
