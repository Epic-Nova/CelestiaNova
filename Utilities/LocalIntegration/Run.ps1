[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
. (Join-Path $PSScriptRoot 'AuthStatusMapping.ps1')
$context=Get-LocalIntegrationContext
Set-LocalIntegrationProcessEnvironment $context
$daemon=$null
$handler=[System.Net.Http.HttpClientHandler]::new()
$handler.AllowAutoRedirect=$false
$http=[System.Net.Http.HttpClient]::new($handler)
$instanceMutex=[Threading.Mutex]::new($false,'Local\CelestiaNovaLocalIntegration')
$mutexOwned=$false
$http.Timeout=[TimeSpan]::FromSeconds(8)
try {
    try { $mutexOwned=$instanceMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $mutexOwned=$true }
    if (!$mutexOwned) { throw 'A local integration worker already owns the service lease.' }
    @{result='starting';startedAtUtc=[DateTime]::UtcNow.ToString('o')}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $context.Runtime 'publisher-status.json') -Encoding utf8
    # Refuse to attach reports to an unrelated daemon occupying the local port.
    $port=Get-NetTCPConnection -State Listen -LocalPort 9080 -ErrorAction SilentlyContinue
    if ($port) { throw 'Port 9080 is occupied; no daemon was launched and no status was published.' }
    $executable=Join-Path $context.Root 'Binaries\CelestiaNova-Development.exe'
    $arguments=@('--service-mode','--status-file',('"'+(Join-Path $context.Runtime 'service-status.json')+'"'),'--status-interval-seconds','15','--stop-file',('"'+$context.StopFile+'"'))
    $daemon=Start-Process -FilePath $executable -ArgumentList $arguments -WorkingDirectory $context.Root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $context.Runtime 'daemon.stdout.log') -RedirectStandardError (Join-Path $context.Runtime 'daemon.stderr.log')
    @{workerPid=$PID;daemonPid=$daemon.Id;startedAtUtc=[DateTime]::UtcNow.ToString('o')}|ConvertTo-Json|Set-Content -LiteralPath $context.StateFile -Encoding utf8
    $feedSecret=Read-LocalEnvironmentValue $context.SiteEnv 'STATUS_HEALTH_WEBHOOK_SECRET'
    if ([string]::IsNullOrWhiteSpace($feedSecret)) { throw 'The local Novaverse status feed secret is missing.' }
    $http.DefaultRequestHeaders.Add('X-Status-Token',$feedSecret)
    $feedSecret=$null
    $references=@{keyforge='celestia-keyforge';novagatewayservice='celestia-gateway';novafirewallservice='celestia-firewall'}
    $levels=@{healthy='operational';degraded='degraded';unhealthy='outage'}
    $retryDelay=2
    while (!(Test-Path -LiteralPath $context.StopFile)) {
        $delay=[int]$context.Profile.reportIntervalSeconds
        $daemon.Refresh()
        if ($daemon.HasExited) { throw 'The local Celestia daemon exited; reports stopped.' }
        try {
            $listener=Get-NetTCPConnection -State Listen -LocalPort 9080 -ErrorAction SilentlyContinue
            if (!$listener -or @($listener|Where-Object OwningProcess -eq $daemon.Id).Count -eq 0) { throw 'Status listener does not belong to this daemon.' }
            $response=Invoke-RestMethod -Uri $context.Profile.statusUrl -TimeoutSec 5
            $registry=if ($response.extensions -and $response.extensions.PSObject.Properties['extensions']) {$response.extensions} else {$response}
            $timestamp=(ConvertTo-LocalReportTimestamp $registry.generatedAtUtc)
            if (([DateTimeOffset]::UtcNow-$timestamp).TotalSeconds -gt 45 -or ($timestamp-[DateTimeOffset]::UtcNow).TotalSeconds -gt 5) { throw 'Stale local daemon response.' }
            $services=@(foreach($extension in $registry.extensions) {
                if ($references.ContainsKey($extension.id) -and $extension.loaded -and $extension.exposesCapabilityProvider -and $levels.ContainsKey($extension.health.status)) {
                    if ([string]::IsNullOrWhiteSpace($extension.health.updatedAtUtc)) { continue }
                    $measured=(ConvertTo-LocalReportTimestamp $extension.health.updatedAtUtc)
                    $age=([DateTimeOffset]::UtcNow-$measured).TotalSeconds
                    if ($age -lt -5 -or $age -gt [int]$context.Profile.freshnessSeconds) { continue }
                    @{reference=$references[$extension.id];level=$levels[$extension.health.status];last_reported_at=$measured.ToUniversalTime().ToString('o')}
                }
            })
            if ($context.Profile.publishAuthApiStatus) {
            try {
                $authSnapshot=Invoke-RestMethod -Uri $context.Profile.authStatusUrl -TimeoutSec 5
                $authReport=ConvertTo-AuthApiStatusReport $authSnapshot -StaleAfterSeconds ([int]$context.Profile.freshnessSeconds)
                if ($null -ne $authReport) { $services+=$authReport }
            } catch { }
            }
            if ($services.Count -eq 0) { throw 'No measured local services are available.' }
            if ($services.Count -gt 0) {
                $body=@{services=$services}|ConvertTo-Json -Depth 6 -Compress
                $content=[System.Net.Http.StringContent]::new($body,[Text.Encoding]::UTF8,'application/json')
                try {
                    $result=$http.PostAsync($context.Profile.statusFeedUrl,$content).GetAwaiter().GetResult()
                    try { if (!$result.IsSuccessStatusCode -or [int]$result.StatusCode -eq 207) { throw 'Status feed rejected one or more reports.' } } finally {$result.Dispose()}
                } finally {$content.Dispose()}
                $retryDelay=2
                @{lastPublishedAtUtc=[DateTime]::UtcNow.ToString('o');serviceCount=$services.Count;result='accepted'}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $context.Runtime 'publisher-status.json') -Encoding utf8
            }
        } catch {
            $delay=$retryDelay
            $retryDelay=[Math]::Min([int]$context.Profile.reportIntervalSeconds,$retryDelay*2)
            # Deliberately omit transport exception text, headers and bodies.
            @{lastFailureAtUtc=[DateTime]::UtcNow.ToString('o');result='unavailable'}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $context.Runtime 'publisher-status.json') -Encoding utf8
        }
        for ($second=0;$second -lt $delay;$second++) { if (Test-Path -LiteralPath $context.StopFile) {break}; Start-Sleep -Seconds 1 }
    }
} finally {
    try {
        try { $http.Dispose() } catch { }
        if ($mutexOwned) {
            try {
                @{result='stopped';stoppedAtUtc=[DateTime]::UtcNow.ToString('o')}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $context.Runtime 'publisher-status.json') -Encoding utf8
            } catch { }
        }
        if ($daemon) {
            try {
                try { [IO.File]::WriteAllText($context.StopFile,'stop') } catch { }
                $forcedStop=$false
                if (!$daemon.WaitForExit(10000)) { $forcedStop=$true; $daemon.Kill(); $daemon.WaitForExit() }
                try {
                    @{exit_code=$daemon.ExitCode;forced_stop=$forcedStop;stopped_at=[DateTime]::UtcNow.ToString('o')}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $context.Runtime 'daemon-exit.json') -Encoding utf8
                } catch { }
            } finally { $daemon.Dispose() }
        }
    } finally {
        try { if ($mutexOwned) { $instanceMutex.ReleaseMutex() } }
        finally { $instanceMutex.Dispose() }
    }
}
