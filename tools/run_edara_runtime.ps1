param(
    [ValidateSet('run','resume')][string]$Mode = 'resume',
    [Parameter(Mandatory=$true)][string]$RunDir,
    [string]$Topic,
    [string]$Config,
    [string]$ResourceRoot = 'D:\E-DARA-local\resources'
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $project '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "D-drive project environment not found: $python" }

$preflightArgs = @('-m','edara.agent.cli','preflight','--resource-root',$ResourceRoot)
if ($Config) { $preflightArgs += @('--config',$Config) }
$preflightJson = & $python @preflightArgs
$preflight = $preflightJson | ConvertFrom-Json
$preflightJson
if ($preflight.status -ne 'ready') {
    exit 2
}

$args = @('-m','edara.agent.cli','research',$Mode,'--run-dir',$RunDir)
if ($Mode -eq 'run') {
    if (-not $Topic -or -not $Config) { throw 'run requires -Topic and -Config.' }
    $args += @('--topic',$Topic,'--config',$Config)
}
& $python @args
exit $LASTEXITCODE
