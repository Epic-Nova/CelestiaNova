. (Join-Path $PSScriptRoot '..\Common.ps1')
$originalCulture=[Globalization.CultureInfo]::CurrentCulture
try {
    $expected=[DateTimeOffset]::Parse('2026-11-03T18:30:09Z',[Globalization.CultureInfo]::InvariantCulture)
    foreach($name in @('de-DE','en-US')) {
        [Globalization.CultureInfo]::CurrentCulture=[Globalization.CultureInfo]::GetCultureInfo($name)
        foreach($value in @($expected.UtcDateTime,'2026-11-03T18:30:09Z')) {
            if((ConvertTo-LocalReportTimestamp $value) -ne $expected) { throw 'A typed or ISO timestamp changed with the host culture.' }
        }
    }
    Write-Host 'Timestamp regression passed: typed JSON dates and ISO strings under de-DE and en-US.'
} finally { [Globalization.CultureInfo]::CurrentCulture=$originalCulture }
