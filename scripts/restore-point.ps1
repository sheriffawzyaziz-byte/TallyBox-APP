param(
    [Parameter(Position = 0)]
    [ValidateSet('create', 'list', 'restore', 'help')]
    [string] $Action,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $RunnerArguments
)

$ErrorActionPreference = 'Stop'
$runner = '/home/sherif/store-system-clean/scripts/restore-point.sh'
$wsl = Join-Path $env:WINDIR 'System32\wsl.exe'

if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) {
    throw 'wsl.exe was not found. Run this entry point from Windows with WSL installed.'
}

function ConvertTo-BashLiteral([string] $Value) {
    return "'" + $Value.Replace("'", "'\''") + "'"
}

$command = 'exec bash ' + (ConvertTo-BashLiteral $runner)
if ($Action) {
    $command += ' ' + (ConvertTo-BashLiteral $Action.ToLowerInvariant())
}
foreach ($argument in $RunnerArguments) {
    $command += ' ' + (ConvertTo-BashLiteral $argument)
}

& $wsl --exec bash -lc $command
exit $LASTEXITCODE
