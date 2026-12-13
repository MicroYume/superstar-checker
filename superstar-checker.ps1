# Forward the argument array directly. Windows PowerShell 5.1 may split URLs at & through cmd.exe.
$pythonPath = Join-Path $PSScriptRoot 'runtime\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    $pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    Write-Error 'Missing runtime or .venv. See README.md for installation instructions.'
    exit 1
}
& $pythonPath -B -m superstar_checker.cli @args
exit $LASTEXITCODE
