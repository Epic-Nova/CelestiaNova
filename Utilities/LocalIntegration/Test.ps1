[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
$context=Get-LocalIntegrationContext
$checks=[Collections.Generic.List[object]]::new()
function Test-Check([string]$Name,[scriptblock]$Check) {
    try { & $Check; $checks.Add(@{check=$Name;passed=$true}) }
    catch { $checks.Add(@{check=$Name;passed=$false}) }
}
Test-Check 'daemon status and required providers' {
    $status=Invoke-RestMethod -Uri $context.Profile.statusUrl -TimeoutSec 8
    $registry=if($status.extensions.PSObject.Properties['extensions']){$status.extensions}else{$status}
    foreach($id in @('keyforge','novaapiservice','novagatewayservice','novafirewallservice','meshcore')) {
        $provider=@($registry.extensions|Where-Object id -eq $id)
        if($provider.Count -ne 1 -or !$provider[0].loaded -or $provider[0].health.status -ne 'healthy') { throw 'Provider not ready.' }
    }
}
Test-Check 'gateway actual upstream readiness' {
    $health=Invoke-RestMethod -Uri ($context.Profile.gatewayUrl+'/_celestia/health') -TimeoutSec 8
    if($health.status -ne 'healthy' -or !$health.auth_upstream -or !$health.site_upstream -or !$health.ingress_policy) { throw 'Gateway not ready.' }
}
Test-Check 'gateway website response' {
    $response=Invoke-WebRequest -Uri ($context.Profile.gatewayUrl+'/') -TimeoutSec 15 -SkipHttpErrorCheck
    if([int]$response.StatusCode -ne 200 -or $response.Content -notmatch '(?i)<!doctype html') { throw 'Website not served.' }
}
Test-Check 'gateway preserves protected API rejection' {
    $response=Invoke-WebRequest -Uri ($context.Profile.gatewayUrl+'/api/v1/celestia-instances') -Headers @{Accept='application/json'} -TimeoutSec 8 -SkipHttpErrorCheck
    if([int]$response.StatusCode -notin @(401,403)) { throw 'Protected API access was not rejected.' }
}
Test-Check 'public status receives current measured reports' {
    $response=Invoke-RestMethod -Uri 'http://127.0.0.1/api/status/services' -TimeoutSec 8
    $services=if($response.PSObject.Properties['data']){$response.data}else{$response}
    foreach($reference in @('celestia-keyforge','celestia-gateway','celestia-firewall')) {
        $service=@($services|Where-Object reference -eq $reference)
        if($service.Count -ne 1 -or $service[0].level -ne 'operational') { throw 'Measured service report is not operational.' }
    }
}
Test-Check 'container management endpoints require authentication' {
    foreach($port in @(9181,9182)) {
        $response=Invoke-WebRequest -Uri ('http://127.0.0.1:'+ $port +'/api/v1/status') -TimeoutSec 8 -SkipHttpErrorCheck
        if([int]$response.StatusCode -notin @(401,403)) { throw 'Container management status is not protected.' }
    }
}
Test-Check 'Auth API observations are fresh with container-owned publication' {
    if($context.Profile.publishAuthApiStatus) { throw 'Windows must not duplicate container-owned publication.' }
    $snapshot=(Invoke-RestMethod -Uri 'http://127.0.0.1/api/status/services/auth-api' -TimeoutSec 8).data
    if($snapshot.health.status -ne 'fresh' -or $snapshot.health.reporter -ne 'Celestia Nova') { throw 'Container observations are unavailable.' }
    foreach($component in $snapshot.subServices) {
        $age=([DateTimeOffset]::UtcNow-(ConvertTo-LocalReportTimestamp $component.health.last_reported_at)).TotalSeconds
        if($component.health.status -ne 'fresh' -or $age -gt 90 -or $age -lt -5) { throw 'A container observation is stale.' }
    }
}
Test-Check 'public Auth API entry and eleven components' {
    $response=Invoke-RestMethod -Uri 'http://127.0.0.1/api/status/services/auth-api' -TimeoutSec 8
    $service=if($response.PSObject.Properties['data']){$response.data}else{$response}
    if($service.reference -ne 'auth-api' -or @($service.subServices).Count -ne 11) { throw 'The public Auth API hierarchy is incomplete.' }
    if($service.health.status -ne 'fresh') { throw 'The public report is not fresh.' }
    foreach($component in $service.subServices) {
        if($component.level -notin @('operational','monitoring','degraded','outage','maintenance','unknown')) { throw 'A component has no valid public status.' }
    }
}
Test-Check 'detailed Auth API probes require authentication' {
    $response=Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/v1/service-health' -Headers @{Accept='application/json'} -TimeoutSec 8 -SkipHttpErrorCheck
    if([int]$response.StatusCode -notin @(401,403)) { throw 'Detailed health probes are not protected.' }
}
$checks|ConvertTo-Json -Depth 4
if(@($checks|Where-Object {!$_.passed}).Count -gt 0) { exit 1 }
