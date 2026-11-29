# Consume the daemon's sanitized Auth API health snapshot. Never forward arbitrary
# upstream text, metadata, identifiers, or credential-bearing fields to the site.
function ConvertTo-AuthApiStatusReport($Snapshot, [DateTimeOffset]$Now=[DateTimeOffset]::UtcNow, [int]$StaleAfterSeconds=90) {
    try {
        if ($Snapshot.service -ne 'auth-api' -or !$Snapshot.reporter.enabled) { return $null }
        $map=@{healthy='operational';degraded='degraded';unhealthy='outage';unknown='unknown'}
        $keys=@('runtime','auth_database','restrictions_database','application_database','redis','signing','password_provider','mail_transport','mail_queue','mail_worker','supervisor')
        $fetched=ConvertTo-LocalReportTimestamp $Snapshot.reporter.measured_at
        $fetchAge=($Now-$fetched).TotalSeconds
        if ($fetchAge -lt -5 -or $fetchAge -gt $StaleAfterSeconds) { return $null }
        $fetchSucceeded=$Snapshot.reporter.fetch_succeeded -eq $true
        $parentTime=if($fetchSucceeded){ConvertTo-LocalReportTimestamp $Snapshot.measured_at}else{$fetched}
        $parentAge=($Now-$parentTime).TotalSeconds
        if($parentAge -lt -5 -or $parentAge -gt $StaleAfterSeconds){return $null}
        $parentLevel=if($fetchSucceeded -and $map.ContainsKey([string]$Snapshot.status)){$map[[string]$Snapshot.status]}else{'degraded'}
        $children=@(foreach($key in $keys){
            $level='unknown';$measured=$parentTime;$duration=$null
            $property=$Snapshot.components.PSObject.Properties[$key]
            if($fetchSucceeded -and $null -ne $property){
                $component=$property.Value
                if($map.ContainsKey([string]$component.status)){
                    try{
                        $candidate=ConvertTo-LocalReportTimestamp $component.measured_at
                        $age=($Now-$candidate).TotalSeconds
                        if($age -ge -5 -and $age -le $StaleAfterSeconds){
                            $level=$map[[string]$component.status];$measured=$candidate
                            if($level -ne 'unknown' -and $null -ne $component.duration_ms){
                                $number=[double]$component.duration_ms
                                if([double]::IsFinite($number) -and $number -ge 0 -and $number -le 300000){$duration=[int][Math]::Ceiling($number)}
                            }
                        }
                    }catch{ }
                }
            }
            $report=@{reference=('auth-api-'+$key.Replace('_','-'));level=$level;last_reported_at=$measured.ToString('o')}
            if($null -ne $duration){$report.avg_response_ms=$duration}
            $report
        })
        $parent=@{reference='auth-api';level=$parentLevel;last_reported_at=$parentTime.ToString('o');sub_services=$children}
        if($fetchSucceeded -and $null -ne $Snapshot.duration_ms){
            $duration=[double]$Snapshot.duration_ms
            if([double]::IsFinite($duration) -and $duration -ge 0 -and $duration -le 300000){$parent.avg_response_ms=[int][Math]::Ceiling($duration)}
        }
        return $parent
    }catch{return $null}
}
