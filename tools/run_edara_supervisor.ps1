param(
    [ValidateSet('run','resume')][string]$Mode = 'run',
    [Parameter(Mandatory=$true)][string]$RunDir,
    [string]$Topic,
    [string]$Config,
    [string]$ResourceRoot = 'D:\E-DARA-local\resources',
    [string]$LogDirectory,
    [string]$ExitMetadata
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $project '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "D-drive project environment not found: $python" }
if ($Mode -eq 'run' -and (-not $Topic -or -not $Config)) {
    throw 'run requires -Topic and -Config.'
}
$env:PYTHONPATH = Join-Path $project 'src'

if (-not $LogDirectory) { $LogDirectory = Join-Path $project 'runtime-logs' }
New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
$runName = Split-Path -Leaf $RunDir
$stdout = Join-Path $LogDirectory "$runName.stdout.log"
$stderr = Join-Path $LogDirectory "$runName.stderr.log"
if (-not $ExitMetadata) { $ExitMetadata = Join-Path $LogDirectory "$runName.exit.json" }

$arguments = @('-m','edara.agent.cli','research',$Mode,'--run-dir',$RunDir)
if ($Mode -eq 'run') {
    $arguments += @('--topic',$Topic,'--config',$Config)
}

$started = [DateTime]::UtcNow
$process = $null
$exitCode = 1
$launchError = $null
try {
    $process = Start-Process -FilePath $python -WorkingDirectory $project `
        -ArgumentList $arguments -RedirectStandardOutput $stdout `
        -RedirectStandardError $stderr -WindowStyle Hidden -PassThru
    $process.WaitForExit()
    $exitCode = $process.ExitCode
} catch {
    $launchError = $_.Exception.Message
} finally {
    $metadata = [ordered]@{
        schema_version = 'edara.edara-supervisor-exit/v1'
        mode = $Mode
        run_dir = $RunDir
        started_at = $started.ToString('o')
        finished_at = [DateTime]::UtcNow.ToString('o')
        pid = if ($process) { $process.Id } else { $null }
        exit_code = $exitCode
        launch_error = $launchError
        stdout = $stdout
        stderr = $stderr
        python = $python
        source_root = (Join-Path $project 'src')
        action = if ($launchError -or $exitCode -ne 0) {
            'inspect_state_and_start_a_new_run_only_after_diagnosis'
        } else {
            'inspect_authoritative_run_state'
        }
    }
    $parent = Split-Path -Parent $ExitMetadata
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $metadata | ConvertTo-Json | Set-Content -LiteralPath $ExitMetadata -Encoding UTF8
}
exit $exitCode
