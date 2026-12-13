param([string]$Output)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'The native price helper requires Windows' }
$native = Join-Path $PSScriptRoot '../src/gccp_foundation/resources/native'
if (-not $Output) { $Output = Join-Path $native 'gccp-price-native-download.exe' }
$outPath = [IO.Path]::GetFullPath($Output)
$framework = Join-Path $env:SystemRoot 'Microsoft.NET/Framework64/v4.0.30319'
$winMetadata = Join-Path $env:SystemRoot 'System32/WinMetadata'
$refs = @(
  foreach ($name in 'System.Runtime','System.Runtime.WindowsRuntime','System.Runtime.InteropServices.WindowsRuntime') {
    $matches = @(Get-ChildItem -Path "$env:SystemRoot/Microsoft.NET/assembly/GAC_MSIL/$name/*/$name.dll")
    if ($matches.Count -ne 1) { throw "Expected one .NET Framework reference assembly: $name" }
    $matches[0].FullName
  }
)
$refs += @('Foundation','Media','Graphics','Globalization','Storage') | ForEach-Object {
  Join-Path $winMetadata "Windows.$_.winmd"
}
& (Join-Path $framework 'csc.exe') /nologo /platform:x64 /r:System.Drawing.dll /r:System.Web.Extensions.dll "/out:$outPath" @($refs | ForEach-Object { "/r:$_" }) (Join-Path $native 'NativePriceDownload.cs')
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $outPath -PathType Leaf)) { throw 'Native price helper compilation failed' }
