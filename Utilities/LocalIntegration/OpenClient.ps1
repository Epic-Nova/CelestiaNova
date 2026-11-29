[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
$context=Get-LocalIntegrationContext
Set-LocalIntegrationProcessEnvironment $context
$env:CELESTIA_LOCAL_UI_CLIENT='1'
$env:CELESTIA_STATUS_API_ENABLED='0'
if (!$env:CELESTIA_NETWORK_DASHBOARD_ORIGIN) { $env:CELESTIA_NETWORK_DASHBOARD_ORIGIN='http://127.0.0.1:18080' }
if (!$env:CELESTIA_NOVA_ID_PORTAL_ORIGIN) { $env:CELESTIA_NOVA_ID_PORTAL_ORIGIN='http://127.0.0.1:4331' }
$env:CELESTIA_LOCAL_AGENT_ENDPOINTS='http://127.0.0.1:9181,http://127.0.0.1:9182'
$executable=Join-Path $context.Root 'Binaries\CelestiaNova-Development.exe'
if(!(Test-Path -LiteralPath $executable)){throw 'Build the Windows Celestia client first.'}
# This is the interactive management window explicitly requested by the user.
$client=Start-Process -FilePath $executable -WorkingDirectory $context.Root -WindowStyle Normal -PassThru
@{pid=$client.Id;startedAtUtc=[DateTime]::UtcNow.ToString('o')}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $context.Runtime 'ui-client.json') -Encoding utf8
Write-Host 'The Windows Celestia management client is open.'
