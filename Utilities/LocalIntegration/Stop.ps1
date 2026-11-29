[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
$context=Get-LocalIntegrationContext
[IO.File]::WriteAllText($context.StopFile,'stop')
Write-Host 'Graceful local integration stop requested. Public reports will expire automatically.'
