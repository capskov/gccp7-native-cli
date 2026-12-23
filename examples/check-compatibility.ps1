[CmdletBinding()]
param([string] $GccpRoot, [string] $Python)
$ErrorActionPreference = 'Stop'
$wheel = @(Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter 'gccp7_native_cli-*.whl')
if ($wheel.Count -ne 1) { throw 'Run from the unpacked Windows Build ZIP next to the CLI wheel.' }
if ($Python) { $pythonArgs = @() } else { $Python = 'py'; $pythonArgs = @('-3.12') }
$code = @'
import json
import sys
sys.path.insert(0, sys.argv[1])
from gccp_foundation import __version__
from gccp_foundation.application.native_compatibility import compatibility_report
root = sys.argv[2] if len(sys.argv) > 2 else None
print(json.dumps({"status": "ok", "data": compatibility_report(root, cli_version=__version__)}))
'@
$argsForReport = @($wheel[0].FullName)
if ($GccpRoot) { $argsForReport += $GccpRoot }
& $Python @pythonArgs -I -B -c $code @argsForReport
if ($LASTEXITCODE -ne 0) { throw 'Compatibility check failed. Use Windows x64 Python 3.12 (or pass -Python).' }
