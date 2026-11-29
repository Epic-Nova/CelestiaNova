[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
$context=Get-LocalIntegrationContext
$executable=Join-Path $context.Root 'Binaries\CelestiaNova-Development.exe'
if (!(Test-Path -LiteralPath $executable)) { throw 'Build the native CelestiaNova development target first.' }
if (!(Test-Path -LiteralPath (Join-Path $context.Root 'Content\.runtime\keyforge-v1.dpapi'))) { throw 'Initialize the protected local KeyForge vault first.' }
if (Test-Path -LiteralPath $context.StateFile) {
    $state=Get-Content -LiteralPath $context.StateFile -Raw|ConvertFrom-Json
    $existing=Get-CimInstance Win32_Process -Filter ('ProcessId='+[int]$state.workerPid) -ErrorAction SilentlyContinue
    if ($existing -and $existing.CommandLine -like ('*'+(Join-Path $PSScriptRoot 'Run.ps1')+'*')) { Write-Host 'The local integration is already running.'; return }
}
Remove-Item -LiteralPath $context.StopFile -Force -ErrorAction SilentlyContinue
$shell=(Get-Process -Id $PID).Path
$worker=Start-Process -FilePath $shell -ArgumentList @('-NoProfile','-File',('"'+(Join-Path $PSScriptRoot 'Run.ps1')+'"')) -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $context.Runtime 'worker.stdout.log') -RedirectStandardError (Join-Path $context.Runtime 'worker.stderr.log')
Write-Host ('Local integration worker started (PID '+$worker.Id+').')
