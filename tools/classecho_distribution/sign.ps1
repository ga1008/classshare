# Run only on the publisher workstation. Never export or copy a private key.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{40}$')][string]$Thumbprint,
    [Parameter(Mandatory)][string]$Timestamp,
    [switch]$Catalog
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$cert = Get-Item -LiteralPath "Cert:\CurrentUser\My\$Thumbprint" -ErrorAction Stop
if (!$cert.HasPrivateKey -or !$cert.Verify() -or $cert.NotAfter -le (Get-Date) -or
    '1.3.6.1.5.5.7.3.3' -notin $cert.EnhancedKeyUsageList.ObjectId) {
    throw 'A valid, trusted code signing key is required'
}
if ($Catalog) {
    Add-Type -AssemblyName System.Security
    $info = [Security.Cryptography.Pkcs.ContentInfo]::new([IO.File]::ReadAllBytes($Path))
    $cms = [Security.Cryptography.Pkcs.SignedCms]::new($info, $false)
    $signer = [Security.Cryptography.Pkcs.CmsSigner]::new($cert)
    $signer.DigestAlgorithm = [Security.Cryptography.Oid]::new('2.16.840.1.101.3.4.2.1')
    $cms.ComputeSignature($signer)
    $cms.CheckSignature($true)
    [IO.File]::WriteAllBytes((Join-Path (Split-Path $Path) 'release.p7m'), $cms.Encode())
    return
}
$tool = (Get-Command signtool.exe -CommandType Application -ErrorAction Stop).Source
& $tool sign /sha1 $Thumbprint /s My /fd SHA256 /tr $Timestamp /td SHA256 $Path
if ($LASTEXITCODE -ne 0) {throw 'Signing or timestamp failed'}
& $tool verify /pa /all /tw $Path
if ($LASTEXITCODE -ne 0) {throw 'Signature verification failed'}
$sig = Get-AuthenticodeSignature -LiteralPath $Path
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Thumbprint -ne $Thumbprint -or !$sig.TimeStamperCertificate) {
    throw 'Unexpected signature, publisher or timestamp'
}
