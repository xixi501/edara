param(
    [Parameter(Mandatory=$true)][string]$RunDir,
    [Parameter(Mandatory=$true)][string]$Topic,
    [Parameter(Mandatory=$true)][string]$Config,
    [string]$TaskName,
    [string]$ResourceRoot = 'D:\E-DARA-local\resources',
    [string]$LogDirectory
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $TaskName) { $TaskName = 'E-DARA-' + (Split-Path -Leaf $RunDir) }
$supervisor = Join-Path $project 'tools\run_edara_supervisor.ps1'
$powershell = (Get-Command powershell.exe).Source
$argumentText = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Mode run -RunDir "{1}" -Topic "{2}" -Config "{3}" -ResourceRoot "{4}"' -f `
    $supervisor, $RunDir, $Topic, $Config, $ResourceRoot
if ($LogDirectory) { $argumentText += ' -LogDirectory "' + $LogDirectory + '"' }

$action = New-ScheduledTaskAction -Execute $powershell -Argument $argumentText
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1)
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Output (@{task_name=$TaskName; supervisor=$supervisor; run_dir=$RunDir; started_at=[DateTime]::UtcNow.ToString('o')} | ConvertTo-Json)
