Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
function Get-LocalIntegrationContext {
    $root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
    $profile = Get-Content -LiteralPath (Join-Path $root 'Configs\LocalIntegration.json') -Raw | ConvertFrom-Json
    foreach ($address in @($profile.statusUrl,$profile.statusFeedUrl,$profile.gatewayUrl,$profile.authStatusUrl)) {
        $uri=[Uri]$address
        if ($uri.Scheme -ne 'http' -or $uri.Host -ne '127.0.0.1' -or $uri.UserInfo -or $uri.Fragment) { throw 'The local integration only permits explicit loopback HTTP endpoints.' }
    }
    $workspace = [IO.Path]::GetFullPath((Join-Path $root $profile.workspaceRoot))
    $runtime = Join-Path $root 'Content\.runtime\local-integration'
    New-Item -ItemType Directory -Path $runtime -Force | Out-Null
    [pscustomobject]@{ Root=$root; Profile=$profile; Runtime=$runtime; Workspace=$workspace;
        AuthEnv=(Join-Path (Join-Path $workspace $profile.authApiDirectory) '.env');
        SiteEnv=(Join-Path (Join-Path $workspace $profile.novaverseDirectory) '.env');
        StopFile=(Join-Path $runtime 'stop.request'); StateFile=(Join-Path $runtime 'processes.json') }
}
function Read-LocalEnvironmentValue([string]$Path,[string]$Name) {
    foreach ($line in [IO.File]::ReadLines($Path)) {
        if ($line -match ('^\s*'+[regex]::Escape($Name)+'\s*=(.*)$')) {
            $value=$Matches[1].Trim()
            if ($value.Length -ge 2 -and (($value[0] -eq '"' -and $value[-1] -eq '"') -or ($value[0] -eq "'" -and $value[-1] -eq "'"))) { $value=$value.Substring(1,$value.Length-2) }
            return $value
        }
    }
    return ''
}
function Set-LocalIntegrationProcessEnvironment($Context) {
    $env:CELESTIA_LOCAL_TEST_MODE='1'
    $env:CELESTIA_LOCAL_INTEGRATION='1'
    $env:CELESTIA_AUTH_API_BASE_URL='http://127.0.0.1:8000'
    $env:CELESTIA_STATUS_PORT='9080'
    $env:CELESTIA_STATUS_API_ENABLED='1'
    $cache=Join-Path $Context.Root 'Intermediate\Build-Codex\CMakeCache.txt'
    if (Test-Path -LiteralPath $cache) {
        $compiler=(Select-String -LiteralPath $cache -Pattern '^CMAKE_CXX_COMPILER:FILEPATH=').Line
        if ($compiler) { $env:PATH=(Split-Path $compiler.Split('=',2)[1])+';'+$env:PATH }
    }
}

function ConvertTo-LocalReportTimestamp($Value) {
    if ($Value -is [DateTimeOffset]) { return $Value.ToUniversalTime() }
    if ($Value -is [DateTime]) { return [DateTimeOffset]::new($Value.ToUniversalTime()) }
    return [DateTimeOffset]::Parse([string]$Value,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AssumeUniversal).ToUniversalTime()
}
