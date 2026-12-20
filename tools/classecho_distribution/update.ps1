# Rendered and signed at build time. No command, executable path or URL from a server is executed.
[CmdletBinding()]
param([switch]$CheckOnly)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$feed = '@FEED@'
$scope = '@SCOPE@'
$pin = '@PIN@'
$upgrade = '@UPGRADE@'
$machine = $scope -eq 'campus'

function Assert-ClassEchoSignature([string]$File) {
    $sig = Get-AuthenticodeSignature -LiteralPath $File
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Thumbprint -ne $pin -or !$sig.TimeStamperCertificate) {
        throw 'Signature, timestamp or publisher mismatch'
    }
}

function Read-ClassEchoCatalog([byte[]]$Bytes) {
    $cms = [Security.Cryptography.Pkcs.SignedCms]::new()
    $cms.Decode($Bytes)
    if ($cms.SignerInfos.Count -ne 1 -or $cms.SignerInfos[0].Certificate.Thumbprint -ne $pin -or
        $cms.SignerInfos[0].DigestAlgorithm.Value -ne '2.16.840.1.101.3.4.2.1') {
        throw 'Catalog publisher mismatch'
    }
    $cms.CheckSignature($true)
    return $cms
}

function Read-ClassEchoRelease([byte[]]$Bytes) {
    $cms = Read-ClassEchoCatalog $Bytes
    $cert = $cms.SignerInfos[0].Certificate
    if (!$cert.Verify() -or '1.3.6.1.5.5.7.3.3' -notin $cert.EnhancedKeyUsageList.ObjectId) {
        throw 'Catalog signing certificate is not trusted for code signing'
    }
    $meta = [Text.Encoding]::UTF8.GetString($cms.ContentInfo.Content) | ConvertFrom-Json
    Assert-ClassEchoMetadata $meta
    return $meta
}

function Assert-ClassEchoMetadata($Meta) {
    if ($Meta.scope -cne $scope -or $Meta.upgrade -ne $upgrade -or $Meta.publisher -ne $pin -or
        $Meta.version -cnotmatch '^(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,4})\z' -or
        $Meta.file -cne ("ClassEcho-$scope-" + $Meta.version + '.msi') -or
        $Meta.sha256 -cnotmatch '^[0-9A-F]{64}\z' -or $Meta.size -lt 1 -or $Meta.size -gt 536870912) {
        throw 'Invalid release catalog'
    }
    $v = [version]$Meta.version
    if ($v.Major -gt 255 -or $v.Minor -gt 255 -or $v.Build -gt 65535) {throw 'Invalid version'}
}

function Receive-ClassEchoFile([string]$Name, [string]$Path, [long]$Limit) {
    $req = [Net.HttpWebRequest]::Create("$feed/$Name")
    $req.AllowAutoRedirect = $false
    $req.Timeout = 15000
    $req.ReadWriteTimeout = 20000
    $req.UseDefaultCredentials = $false
    $req.CachePolicy = [Net.Cache.RequestCachePolicy]::new([Net.Cache.RequestCacheLevel]::NoCacheNoStore)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $res = $req.GetResponse()
    try {
        if ([int]$res.StatusCode -ne 200 -or $res.ContentLength -gt $Limit) {throw 'Unexpected response'}
        $inputStream = $res.GetResponseStream()
        $outputStream = [IO.File]::Open($Path, 'CreateNew', 'Write', 'None')
        try {
            $buffer = [byte[]]::new(131072)
            while (($n = $inputStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                if ($watch.Elapsed.TotalMinutes -gt 10 -or $outputStream.Length + $n -gt $Limit) {
                    throw 'Transfer limit reached'
                }
                $outputStream.Write($buffer, 0, $n)
            }
        } finally { $outputStream.Dispose() }
    } finally { $res.Dispose() }
}

function Read-ClassEchoProperty($Database, [string]$Name) {
    $view = $Database.OpenView("SELECT Value FROM Property WHERE Property='$Name'")
    try {
        [void]$view.Execute()
        $record = $view.Fetch()
        if (!$record) {throw 'Missing MSI property'}
        return $record.StringData(1)
    } finally { [void]$view.Close() }
}

function Assert-ClassEchoPackage([string]$Path, $Meta) {
    if ((Get-Item -LiteralPath $Path).Length -ne $Meta.size -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Meta.sha256) {throw 'Package checksum mismatch'}
    Assert-ClassEchoSignature $Path
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase($Path, 0)
    try {
        if ((Read-ClassEchoProperty $db 'UpgradeCode') -ne $upgrade -or
            (Read-ClassEchoProperty $db 'ProductVersion') -ne $Meta.version -or
            (Read-ClassEchoProperty $db 'CE_RELEASE') -ne 'signed' -or
            (Read-ClassEchoProperty $db 'CE_SCOPE') -ne $scope) {throw 'Unexpected MSI identity'}
    } finally {
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($db)
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($installer)
    }
}

function Test-ClassEchoIdle {
    if (Get-Process -Name ClassEcho,ClassEchoHost -ErrorAction SilentlyContinue) {return $false}
    if ($machine -and ((Get-Process -Name explorer -ErrorAction SilentlyContinue) -or
        (Get-CimInstance -ClassName Win32_ComputerSystem -Property UserName -OperationTimeoutSec 10).UserName)) {
        return $false
    }
    return $true
}

function Get-ClassEchoVersion {
    $key = if ($machine) {'HKLM:'} else {'HKCU:'}
    $owner = "$key\Software\LanShare\ClassEcho\ManagedV1"
    if (!(Test-Path -LiteralPath $owner)) {
        if (!$machine) {throw 'Personal edition not installed'}
        return [version]'0.0.0'
    }
    $current = Get-ItemProperty -LiteralPath $owner
    if ($current.Scope -ne $scope -or $current.Publisher -ne $pin) {throw 'Unmanaged or unexpected publisher'}
    return [version]$current.Version
}

function Invoke-ClassEchoUpdate {
    if (![Environment]::Is64BitProcess -or $pin -notmatch '^[A-F0-9]{40}$' -or
        $scope -notin @('campus','personal') -or !$feed.StartsWith('https://')) {throw 'Invalid build profile'}
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $admin = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($admin -ne $machine) {throw 'Wrong update context'}
    $policy = 'HKLM:\Software\Policies\LanShare\ClassEcho'
    foreach ($location in @($policy, 'HKCU:\Software\LanShare\ClassEcho\Preferences')) {
        if ($machine -and $location -ne $policy) {continue}
        if (1 -eq (Get-ItemPropertyValue -LiteralPath $location -Name DisableUpdates -ErrorAction SilentlyContinue)) {return 0}
    }
    Assert-ClassEchoSignature $PSCommandPath
    $parent = if ($machine) {$env:ProgramFiles} else {$env:LOCALAPPDATA}
    $root = Join-Path $parent 'ClassEchoMaintenance'
    [void][IO.Directory]::CreateDirectory($root)
    if ((Get-Item -LiteralPath $root).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'Unsafe staging path'}
    return Sync-ClassEchoRelease $root
}

function Install-ClassEchoPackage([string]$Path) {
    $exe = Join-Path ([Environment]::SystemDirectory) 'msiexec.exe'
    $job = Start-Process -FilePath $exe -ArgumentList ('/i "' + $Path + '" /qn /norestart') -WindowStyle Hidden -Wait -PassThru
    return $job.ExitCode
}

function Sync-ClassEchoRelease([string]$Root) {
    $lock = [IO.File]::Open((Join-Path $root 'update.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try {
        $status = Join-Path $root 'last.txt'
        if (!$CheckOnly -and (Test-Path -LiteralPath $status) -and
            (Get-Item -LiteralPath $status).LastWriteTimeUtc -gt [DateTime]::UtcNow.AddHours(-8)) {return 0}
        if (!$CheckOnly) {
            $max = if ($machine) {301} else {16}
            Start-Sleep -Seconds (Get-Random -Minimum 3 -Maximum $max)
            if (!(Test-ClassEchoIdle)) {return 1618}
        }
        $installed = Get-ClassEchoVersion
        $catalog = Join-Path $root 'release.p7m'
        $payload = Join-Path $root 'candidate.msi'
        try {
            foreach ($path in @($catalog, $payload)) {
                if (Test-Path -LiteralPath $path) {Remove-Item -LiteralPath $path -Force}
            }
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Receive-ClassEchoFile 'release.p7m' $catalog 65536
            $meta = Read-ClassEchoRelease ([IO.File]::ReadAllBytes($catalog))
            if ([version]$meta.version -le $installed) {
                if (!$CheckOnly) {[IO.File]::WriteAllText($status, "current $installed")}
                return 0
            }
            $disk = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($root))
            if ($disk.AvailableFreeSpace -lt (1GB + $meta.size)) {return 112}
            Receive-ClassEchoFile $meta.file $payload $meta.size
            Assert-ClassEchoPackage $payload $meta
            if ($CheckOnly) {return 0}
            if (!(Test-ClassEchoIdle) -or (Get-ClassEchoVersion) -ne $installed) {return 1618}
            $code = Install-ClassEchoPackage $payload
            if ($code -notin @(0,3010)) {return $code}
            if ((Get-ClassEchoVersion) -ne [version]$meta.version) {throw 'Post-install verification failed'}
            [IO.File]::WriteAllText($status, "installed $($meta.version) $code")
            return $code
        } finally {
            foreach ($path in @($catalog, $payload)) {
                if (Test-Path -LiteralPath $path) {Remove-Item -LiteralPath $path -Force}
            }
        }
    } finally { $lock.Dispose() }
}

try {
    $env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
    Add-Type -AssemblyName System.Security
    exit (Invoke-ClassEchoUpdate)
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
