[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
$context=Get-LocalIntegrationContext
if ((Read-LocalEnvironmentValue $context.AuthEnv 'APP_ENV') -ne 'local') { throw 'The Auth API must use the local environment.' }
if ((Read-LocalEnvironmentValue $context.AuthEnv 'NOVA_LOCAL_LOGIN_BYPASS').ToLowerInvariant() -notin @('', 'false', '(false)', '0')) { throw 'Normal authentication is required. Local login bypass must remain disabled.' }
$vault=Join-Path $context.Root 'Content\.runtime\keyforge-v1.dpapi'
if (Test-Path -LiteralPath $vault) { Write-Host 'Protected vault already exists; no secrets were replaced.'; return }
$bootstrap=Read-LocalEnvironmentValue $context.AuthEnv 'KEYFORGE_OAUTH_PROVISIONING_KEY'
if ($bootstrap.Length -lt 32) { throw 'Configure a dedicated Auth API provisioning key before initializing KeyForge.' }
try {
    $protectedInput=ConvertTo-SecureString -String $bootstrap -AsPlainText -Force
    & (Join-Path $context.Root 'Utilities\Initialize-KeyForgeBootstrap.ps1') -VaultPath $vault -Secret $protectedInput
} finally { $bootstrap=$null; if ($protectedInput) { $protectedInput.Dispose() } }
