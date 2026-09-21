param(
    [ValidateSet('run','resume')][string]$Mode = 'resume',
    [Parameter(Mandatory=$true)][string]$RunDir,
    [string]$Topic,
    [string]$Config,
    [string]$ResourceRoot = 'D:\E-DARA-local\resources',
    [string]$StdoutLog,
    [string]$StderrLog,
    [string]$ExitMetadata
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $project '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "D-drive project environment not found: $python" }
$env:PYTHONPATH = Join-Path $project 'src'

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
$started = [DateTime]::UtcNow
$exitCode = 1
try {
    if ($StdoutLog) {
        $parent = Split-Path -Parent $StdoutLog
        if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    }
    if ($StderrLog) {
        $parent = Split-Path -Parent $StderrLog
        if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    }
    if ($StdoutLog -or $StderrLog) {
        $outPath = if ($StdoutLog) { $StdoutLog } else { [IO.Path]::GetTempFileName() }
        $errPath = if ($StderrLog) { $StderrLog } else { [IO.Path]::GetTempFileName() }
        & $python @args 1> $outPath 2> $errPath
        $exitCode = $LASTEXITCODE
        if (-not $StdoutLog) { Remove-Item -LiteralPath $outPath -Force -ErrorAction SilentlyContinue }
        if (-not $StderrLog) { Remove-Item -LiteralPath $errPath -Force -ErrorAction SilentlyContinue }
    } else {
        & $python @args
        $exitCode = $LASTEXITCODE
    }
} finally {
    if ($ExitMetadata) {
        $parent = Split-Path -Parent $ExitMetadata
        if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
        [ordered]@{
            mode = $Mode
            run_dir = $RunDir
            started_at = $started.ToString('o')
            finished_at = [DateTime]::UtcNow.ToString('o')
            exit_code = $exitCode
            python = $python
            source_root = (Join-Path $project 'src')
        } | ConvertTo-Json | Set-Content -LiteralPath $ExitMetadata -Encoding UTF8
    }
}
exit $exitCode
