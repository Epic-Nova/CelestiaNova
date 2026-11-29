. (Join-Path $PSScriptRoot '..\Common.ps1')
. (Join-Path $PSScriptRoot '..\AuthStatusMapping.ps1')
$now=[DateTimeOffset]::Parse('2026-11-03T20:00:00Z',[Globalization.CultureInfo]::InvariantCulture)
function New-Fixture {
    $components=@{}
    foreach($key in @('runtime','auth_database','restrictions_database','application_database','redis','signing','password_provider','mail_transport','mail_queue','mail_worker','supervisor')) {
        $components[$key]=@{status='healthy';measured_at=$now.ToString('o');duration_ms=4;observation='verified'}
    }
    return (@{service='auth-api';status='healthy';measured_at=$now.ToString('o');duration_ms=40;components=$components;reporter=@{enabled=$true;fetch_succeeded=$true;measured_at=$now.ToString('o')}}|ConvertTo-Json -Depth 8|ConvertFrom-Json)
}
$checks=0
function Assert-Check([bool]$Condition,[string]$Message) {if(!$Condition){throw $Message};$script:checks++}
$fixture=New-Fixture
$report=ConvertTo-AuthApiStatusReport $fixture -Now $now
Assert-Check ($null -ne $report -and $report.level -eq 'operational' -and $report.sub_services.Count -eq 11) 'Valid report hierarchy failed.'
Assert-Check ($report.avg_response_ms -eq 40 -and $report.sub_services[0].avg_response_ms -eq 4) 'Actual durations were lost.'
$fixture.components|Add-Member -NotePropertyName malicious_unknown -NotePropertyValue @{password='not-public'}
$fixture|Add-Member -NotePropertyName private_material -NotePropertyValue 'not-public'
$report=ConvertTo-AuthApiStatusReport $fixture -Now $now
Assert-Check (($report|ConvertTo-Json -Depth 8) -notmatch 'not-public|malicious_unknown|private_material') 'Unexpected fields crossed the public mapping.'
$fixture.components.mail_transport.measured_at=$now.AddSeconds(-91).ToString('o')
$report=ConvertTo-AuthApiStatusReport $fixture -Now $now
$child=@($report.sub_services|Where-Object reference -eq 'auth-api-mail-transport')[0]
Assert-Check ($child.level -eq 'unknown' -and !$child.ContainsKey('avg_response_ms')) 'Stale component was freshened or retained current latency.'
$fixture=New-Fixture
$fixture.components.redis.measured_at=$now.AddMinutes(1).ToString('o')
$report=ConvertTo-AuthApiStatusReport $fixture -Now $now
Assert-Check (@($report.sub_services|Where-Object reference -eq 'auth-api-redis')[0].level -eq 'unknown') 'Future component was trusted.'
$fixture=New-Fixture
$fixture.reporter.fetch_succeeded=$false
$fixture.measured_at=$now.AddMinutes(-3).ToString('o')
$report=ConvertTo-AuthApiStatusReport $fixture -Now $now
Assert-Check ($report.level -eq 'degraded' -and (ConvertTo-LocalReportTimestamp $report.last_reported_at) -eq $now) 'Failed fetch did not publish a fresh failure observation.'
Assert-Check (@($report.sub_services|Where-Object level -ne 'unknown').Count -eq 0) 'Failed collection retained healthy children.'
Assert-Check (!$report.ContainsKey('avg_response_ms') -and @($report.sub_services|Where-Object {$_.ContainsKey('avg_response_ms')}).Count -eq 0) 'Failure reused previous durations.'
$fixture=New-Fixture
$fixture.reporter.measured_at=$now.AddSeconds(-91).ToString('o')
Assert-Check ($null -eq (ConvertTo-AuthApiStatusReport $fixture -Now $now)) 'Stopped reporter emitted a fresh report.'
$fixture=New-Fixture
$fixture.reporter.enabled=$false
Assert-Check ($null -eq (ConvertTo-AuthApiStatusReport $fixture -Now $now)) 'Disabled reporter emitted a report.'
$fixture=New-Fixture
$fixture.service='other-service'
Assert-Check ($null -eq (ConvertTo-AuthApiStatusReport $fixture -Now $now)) 'Foreign service was accepted.'
Write-Host ('Auth status mapping regression passed: '+$checks+' checks.')
