[CmdletBinding()]
param([switch]$BuildOnly)
. (Join-Path $PSScriptRoot 'Common.ps1')
$context=Get-LocalIntegrationContext
function Invoke-LocalWsl([string[]]$Arguments) {
    & wsl.exe -d Ubuntu-24.04 --exec @Arguments
    if($LASTEXITCODE -ne 0){throw 'A local Linux build or deployment command failed.'}
}
function Test-PrivateWindowsAcl([string]$Path) {
    $existing=Get-Acl -LiteralPath $Path
    if(!$existing.AreAccessRulesProtected){return $false}
    $permitted=@([Security.Principal.WindowsIdentity]::GetCurrent().User.Value,'S-1-5-18')
    foreach($rule in $existing.Access){
        try{$identity=$rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value}catch{return $false}
        if($identity -notin $permitted){return $false}
    }
    foreach($identity in $permitted){
        $found=@($existing.Access|Where-Object{$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -eq $identity -and $_.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and ($_.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl})
        if($found.Count -eq 0){return $false}
    }
    return $true
}
function Set-ProjectValue([string]$Path,[string]$Name,[string]$Value) {
    if($Value -match '[\r\n]'){throw 'Invalid local configuration value.'}
    $text=[IO.File]::ReadAllText($Path)
    $line=$Name+'='+$Value
    if($text -match ('(?m)^'+[regex]::Escape($Name)+'=')){$text=[regex]::Replace($text,'(?m)^'+[regex]::Escape($Name)+'=.*$',[Text.RegularExpressions.MatchEvaluator]{param($match) $line})}
    else{$text=$text.TrimEnd()+"`n"+$line+"`n"}
    [IO.File]::WriteAllText($Path,$text,[Text.UTF8Encoding]::new($false))
}
$linuxRoot=(& wsl.exe -d Ubuntu-24.04 --exec wslpath -u ($context.Root.Replace('\','/'))).Trim()
if($LASTEXITCODE -ne0 -or !$linuxRoot.StartsWith('/mnt/')){throw 'The local source path could not be resolved.'}
Invoke-LocalWsl -Arguments @('cmake','-S',($linuxRoot+'/Tools/CelestiaAgent'),'-B','/tmp/celestia-agent-build','-DCMAKE_BUILD_TYPE=Release')
Invoke-LocalWsl -Arguments @('cmake','--build','/tmp/celestia-agent-build','--parallel','4')
Invoke-LocalWsl -Arguments @('ctest','--test-dir','/tmp/celestia-agent-build','--output-on-failure')
$binaryDigest=((& wsl.exe -d Ubuntu-24.04 --exec sha256sum /tmp/celestia-agent-build/celestia-agent) -split '\s+')[0]
if($LASTEXITCODE -ne0 -or $binaryDigest -notmatch '^[a-f0-9]{64}$'){throw 'Could not identify the built artifact.'}
$artifactDirectory=Join-Path $context.Root ('Content\.runtime\container-agent\'+$binaryDigest)
New-Item -ItemType Directory -Force -Path $artifactDirectory|Out-Null
$artifactPath=Join-Path $artifactDirectory 'celestia-agent'
if(!(Test-Path -LiteralPath $artifactPath)){
    Invoke-LocalWsl -Arguments @('install','-m','0755','/tmp/celestia-agent-build/celestia-agent',($linuxRoot+'/Content/.runtime/container-agent/'+$binaryDigest+'/celestia-agent'))
}
if((Get-FileHash -LiteralPath $artifactPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $binaryDigest){throw 'The staged artifact failed verification.'}
if($BuildOnly){Write-Host 'Verified immutable Linux agent artifact is ready.';return}
$secretDirectory=Join-Path (Split-Path $context.AuthEnv) 'storage\app\private\celestia\agents'
New-Item -ItemType Directory -Force -Path $secretDirectory|Out-Null
$user=[Security.Principal.WindowsIdentity]::GetCurrent().User
$system=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$directoryAcl=Get-Acl -LiteralPath $secretDirectory
$directoryAcl.SetAccessRuleProtection($true,$false)
foreach($existingRule in @($directoryAcl.Access)){$directoryAcl.RemoveAccessRuleSpecific($existingRule)}
foreach($sid in @($user,$system)){$directoryAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,[Security.AccessControl.FileSystemRights]::FullControl,([Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit),[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow))}
if(!(Test-PrivateWindowsAcl $secretDirectory)){Set-Acl -LiteralPath $secretDirectory -AclObject $directoryAcl}
Set-ProjectValue $context.AuthEnv 'CELESTIA_REMOTE_MANAGEMENT_ENABLED' 'true'
$linuxAuth=(& wsl.exe -d Ubuntu-24.04 --exec wslpath -u ((Split-Path $context.AuthEnv).Replace('\','/'))).Trim()
Invoke-LocalWsl -Arguments @('bash','-c','cd "$1" && COMPOSE_PROJECT_NAME=auth-api-local ./vendor/bin/sail artisan config:clear && COMPOSE_PROJECT_NAME=auth-api-local ./vendor/bin/sail artisan celestia:initialize-local-agents --write-container-secrets --no-interaction','celestia-initialize',$linuxAuth)
foreach($name in @('auth-api-local.json','novaverse-local.json')){
    $path=Join-Path $secretDirectory $name
    if(!(Test-Path -LiteralPath $path -PathType Leaf)){throw 'An enrolled agent credential file is missing.'}
    $acl=Get-Acl -LiteralPath $path;$acl.SetAccessRuleProtection($true,$false)
    foreach($existingRule in @($acl.Access)){$acl.RemoveAccessRuleSpecific($existingRule)}
    foreach($sid in @($user,$system)){$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,[Security.AccessControl.FileSystemRights]::FullControl,[Security.AccessControl.AccessControlType]::Allow))}
    if(!(Test-PrivateWindowsAcl $path)){Set-Acl -LiteralPath $path -AclObject $acl}
}
$networks=@(docker network ls --filter 'name=^celestia-management$' --format '{{.Name}}')
if($networks -notcontains 'celestia-management'){docker network create --internal --label 'com.epicnova.scope=local-management' celestia-management|Out-Null;if($LASTEXITCODE -ne0){throw 'Private network setup failed.'}}
if((docker network inspect celestia-management --format '{{.Internal}}') -ne 'true'){throw 'The management network must be internal.'}
function Protect-AgentDirectory([string]$Directory) {
    New-Item -ItemType Directory -Path $Directory -Force|Out-Null
    if(Test-PrivateWindowsAcl $Directory){return}
    $security=Get-Acl -LiteralPath $Directory
    $security.SetAccessRuleProtection($true,$false)
    foreach($rule in @($security.Access)){$security.RemoveAccessRuleSpecific($rule)}
    foreach($sid in @($user,$system)){$security.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,[Security.AccessControl.FileSystemRights]::FullControl,([Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit),[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow))}
    Set-Acl -LiteralPath $Directory -AclObject $security
}
foreach($deployment in @(@{Env=$context.AuthEnv;Project='auth-api-local';Instance='auth-api-local';Profile='AuthApiLocal'},@{Env=$context.SiteEnv;Project='novaverse';Instance='novaverse-local';Profile='NovaverseLocal'})){
    $appRoot=Split-Path $deployment.Env
    $profilePath=Join-Path $context.Root ('Configs\Instances\'+$deployment.Profile+'.json')
    $launcherPath=Join-Path $context.Root 'Utilities\containers\start-agent.sh'
    $releaseInput=$binaryDigest+[IO.File]::ReadAllText($profilePath)+[IO.File]::ReadAllText($launcherPath)
    $release=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($releaseInput))).ToLowerInvariant()
    $relativeRuntime='./storage/app/private/celestia/runtime/'+$release
    $runtimeDirectory=Join-Path $appRoot ('storage\app\private\celestia\runtime\'+$release)
    New-Item -ItemType Directory -Path $runtimeDirectory -Force|Out-Null
    foreach($asset in @(@{Source=$artifactPath;Name='celestia-agent'},@{Source=$profilePath;Name='agent.json'},@{Source=$launcherPath;Name='start-agent.sh'})){
        $destination=Join-Path $runtimeDirectory $asset.Name
        if(Test-Path -LiteralPath $destination){
            if((Get-FileHash -LiteralPath $destination).Hash -ne (Get-FileHash -LiteralPath $asset.Source).Hash){throw 'An immutable app-local agent artifact conflicts.'}
        }else{[IO.File]::Copy($asset.Source,$destination,$false)}
    }
    # Keep Docker Desktop binds within each project: cross-project WSL binds
    # can resolve to placeholder directories instead of the intended files.
    $destinationDirectory=Join-Path $appRoot 'storage\app\private\celestia\agents'
    Protect-AgentDirectory $destinationDirectory
    $sourceCredential=Join-Path $secretDirectory ($deployment.Instance+'.json')
    $destinationCredential=Join-Path $destinationDirectory ($deployment.Instance+'.json')
    if([IO.Path]::GetFullPath($sourceCredential) -ne [IO.Path]::GetFullPath($destinationCredential)){
        if(Test-Path -LiteralPath $destinationCredential){
            if((Get-FileHash -LiteralPath $destinationCredential).Hash -ne (Get-FileHash -LiteralPath $sourceCredential).Hash){throw 'An existing per-instance credential copy conflicts.'}
        }else{[IO.File]::Copy($sourceCredential,$destinationCredential,$false)}
    }
    if($deployment.Instance -eq 'auth-api-local' -and !(Test-Path -LiteralPath (Join-Path $secretDirectory 'status-reporter.json') -PathType Leaf)){throw 'The dedicated status reporter credential must be configured first.'}
    Set-ProjectValue $deployment.Env 'CELESTIA_AGENT_BINARY' ($relativeRuntime+'/celestia-agent')
    Set-ProjectValue $deployment.Env 'CELESTIA_AGENT_CONFIG' ($relativeRuntime+'/agent.json')
    Set-ProjectValue $deployment.Env 'CELESTIA_AGENT_LAUNCHER' ($relativeRuntime+'/start-agent.sh')
    $linuxApp=(& wsl.exe -d Ubuntu-24.04 --exec wslpath -u ((Split-Path $deployment.Env).Replace('\','/'))).Trim()
    Invoke-LocalWsl -Arguments @('bash','-c','cd "$1" && COMPOSE_PROJECT_NAME="$2" ./vendor/bin/sail config --quiet && COMPOSE_PROJECT_NAME="$2" ./vendor/bin/sail up -d --no-deps laravel.test','celestia-deploy',$linuxApp,$deployment.Project)
}
Write-Host 'Celestia agents deployed inside the two existing app containers. Database and queue-worker containers were preserved.'
