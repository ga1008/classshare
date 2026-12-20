# Offline, current-process only. No persistent key, trust store change, network or installation.
param([Parameter(Mandatory)][string]$Preview)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Add-Type -AssemblyName System.Security
foreach ($name in 'sign','update') {
    $errors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot "$name.ps1"),[ref]$null,[ref]$errors)
    if ($errors) {throw $errors[0]}
    if ($name -eq 'update') {
        foreach ($node in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$false)) {
            . ([scriptblock]::Create($node.Extent.Text))
        }
    }
}
function Assert-Rejected([scriptblock]$Action, [string]$Pattern) {
    try {& $Action}
    catch {
        if ($_.Exception.Message -notmatch $Pattern) {throw}
        return
    }
    throw "Unexpected success: $Pattern"
}
$rsa = [Security.Cryptography.RSA]::Create(2048)
$req = [Security.Cryptography.X509Certificates.CertificateRequest]::new('CN=ClassEcho Volatile Test',$rsa,
    [Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
$oids = [Security.Cryptography.OidCollection]::new()
[void]$oids.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.3'))
$req.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($oids,$true))
$cert = $req.CreateSelfSigned([DateTimeOffset]::Now.AddMinutes(-2),[DateTimeOffset]::Now.AddMinutes(10))
try {
    $pin = $cert.Thumbprint
    $scope = 'personal'
    $machine = $false
    $upgrade = '{F06F04EA-2673-5901-9993-CE06744ED483}'
    $previewMeta = Get-Content -Raw -LiteralPath (Join-Path $Preview 'release.json') | ConvertFrom-Json
    $path = (Resolve-Path -LiteralPath (Join-Path $Preview $previewMeta.file)).Path
    $meta = @{file='ClassEcho-personal-1.17.0.msi'; scope=$scope; publisher=$pin; version='1.17.0';
        upgrade=$upgrade; sha256=$previewMeta.sha256; size=$previewMeta.size}
    Assert-ClassEchoMetadata $meta
    foreach ($pair in @(@('scope','campus'),@('upgrade','other'),@('file','..\other.msi'),
        @('file','https://invalid'),@('version','1.2'),@('version','999.0.0'),@('sha256','abc'),
        @('size',536870913),@('size',0),@('publisher','B'*40))) {
        $bad = $meta.Clone()
        $bad[$pair[0]] = $pair[1]
        Assert-Rejected {Assert-ClassEchoMetadata $bad} 'Invalid'
    }
    $data = [Text.Encoding]::UTF8.GetBytes(($meta | ConvertTo-Json -Compress))
    $cms = [Security.Cryptography.Pkcs.SignedCms]::new([Security.Cryptography.Pkcs.ContentInfo]::new($data), $false)
    $signer = [Security.Cryptography.Pkcs.CmsSigner]::new($cert)
    $signer.DigestAlgorithm = [Security.Cryptography.Oid]::new('2.16.840.1.101.3.4.2.1')
    $cms.ComputeSignature($signer)
    $bytes = $cms.Encode()
    $verified = Read-ClassEchoCatalog $bytes
    if ('1.3.6.1.5.5.7.3.3' -notin $verified.SignerInfos[0].Certificate.EnhancedKeyUsageList.ObjectId) {throw 'EKU mismatch'}
    Assert-Rejected {Read-ClassEchoRelease $bytes} 'not trusted'
    $pin = 'B'*40
    Assert-Rejected {Read-ClassEchoCatalog $bytes} 'publisher mismatch'
    $pin = $cert.Thumbprint
    $bytes[$bytes.Length-1] = $bytes[$bytes.Length-1] -bxor 1
    Assert-Rejected {Read-ClassEchoCatalog $bytes} '.'
    Assert-Rejected {Assert-ClassEchoPackage $path $meta} 'Signature'
    $bad = $meta.Clone()
    $bad.sha256 = '0'*64
    Assert-Rejected {Assert-ClassEchoPackage $path $bad} 'checksum'
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase($path, 0)
    if ((Read-ClassEchoProperty $db 'UpgradeCode') -ne $upgrade -or
        (Read-ClassEchoProperty $db 'CE_RELEASE') -ne 'preview') {throw 'Unexpected MSI'}
    [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($db)
    [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($installer)
    Write-Output 'Windows PowerShell parser, offline CMS signature/tamper/trust/pin, 10 catalog rejections, Authenticode refusal, SHA-256 and MSI COM OK'
} finally {
    $cert.Dispose()
    $rsa.Dispose()
}

# Exercise the unchanged orchestrator in scratch. Transport, idle status and installer are fakes.
if ($PSScriptRoot -notlike '*\ce-qa-*') {return}
function Start-Sleep([int]$Seconds) {
    if ($Seconds -lt 3 -or $Seconds -gt 300) {throw 'Jitter bound'}
}
function Test-ClassEchoIdle {
    $script:checks++
    return $script:checks -ne $blockAt
}
function Get-ClassEchoVersion {return $script:version}
function Receive-ClassEchoFile([string]$Name, [string]$Path, [long]$Limit) {
    if ($failDownload) {throw 'Network unavailable'}
    $script:downloads++
    [IO.File]::WriteAllText($Path, 'synthetic')
}
function Read-ClassEchoRelease([byte[]]$Bytes) {return @{version='1.17.0';file='fixture';size=12}}
function Assert-ClassEchoPackage([string]$Path, $Meta) {
    if (!(Test-Path -LiteralPath $Path)) {throw 'Missing download'}
}
function Install-ClassEchoPackage([string]$Path) {
    $script:installs++
    if ($result -in @(0,3010) -and !$stale) {$script:version = [version]'1.17.0'}
    return $result
}
$CheckOnly=$false
$i=0
foreach ($case in 'busy','midway','same','older','offline','msi-busy','stale','reboot','deployment','success','verify') {
    $i++
    $work=Join-Path $PSScriptRoot "scenario-$i"
    [void][IO.Directory]::CreateDirectory($work)
    $machine=$case -eq 'deployment'
    $script:version=[version]'1.16.0'
    if ($machine) {$script:version=[version]'0.0.0'}
    if ($case -eq 'same') {$script:version=[version]'1.17.0'}
    if ($case -eq 'older') {$script:version=[version]'1.18.0'}
    $script:checks=$script:downloads=$script:installs=0
    $CheckOnly=$case -eq 'verify'
    $failDownload=$case -eq 'offline'
    $stale=$case -eq 'stale'
    $result=switch ($case) {'msi-busy' {1618} 'reboot' {3010} default {0}}
    $blockAt=switch ($case) {'busy' {1} 'midway' {2} default {-1}}
    $expected=if ($blockAt -gt 0) {1618} else {$result}
    if ($failDownload) {Assert-Rejected {Sync-ClassEchoRelease $work} 'Network unavailable'}
    elseif ($stale) {Assert-Rejected {Sync-ClassEchoRelease $work} 'Post-install'}
    else {
        $actual=Sync-ClassEchoRelease $work
        if ($actual -ne $expected) {throw "$case unexpected result $actual"}
    }
    if ($case -in @('busy','midway','same','older','offline','verify')) {
        if ($script:installs -ne 0) {throw "$case unexpected install"}
    } elseif ($script:installs -ne 1) {throw "$case no install"}
    if ($case -in @('same','older') -and $script:downloads -ne 1) {throw 'Unnecessary MSI download'}
    if ($case -eq 'success') {
        if ((Sync-ClassEchoRelease $work) -ne 0 -or $script:downloads -ne 2) {throw 'Interval'}
    }
    if ((Test-Path (Join-Path $work 'candidate.msi')) -or (Test-Path (Join-Path $work 'release.p7m'))) {
        throw "$case transfer leak"
    }
}
Write-Output '11 orchestration scenarios OK incl. offline, active class, first deployment, downgrade, readback, interval and MSI codes'
