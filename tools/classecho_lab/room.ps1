# A02. Local inventory only. No network traffic, media capture or persistent system changes.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9_-]{1,40}$')][string]$Room,
    [Parameter(Mandatory)][string]$Report,
    [ValidateRange(1,500)][int]$Students=60,
    [ValidateSet('unknown','verified','blocked')][string]$PeerConnectivity='unknown',
    [ValidateSet('unknown','approved','denied')][string]$VlanRoute='unknown',
    [ValidateSet('unknown','persistent','reset')][string]$OnReboot='unknown',
    [ValidateSet('unknown','approved','denied')][string]$ClientPolicy='unknown',
    [ValidateSet('unknown','personal','encrypted_media','none')][string]$Handoff='unknown'
)
$ErrorActionPreference='Stop'
function Read-LocalFact([scriptblock]$Read) {
    try { & $Read } catch { $null }
}
$os=Read-LocalFact { Get-CimInstance Win32_OperatingSystem }
$cpu=Read-LocalFact { Get-CimInstance Win32_Processor | Select-Object -First 1 }
$adapters=@(Read-LocalFact { Get-NetAdapter -Physical | ForEach-Object {
    [ordered]@{type=[string]$_.MediaType; status=[string]$_.Status; link=[string]$_.LinkSpeed}
}})
$full=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Report)
$volume=Read-LocalFact { [IO.DriveInfo]::new([IO.Path]::GetPathRoot($full)) }
$required=@(500,1000,1500) | ForEach-Object {
    [ordered]@{kbps=$_; budget_mbps=[math]::Round($Students*$_*1.25/1000,2)}
}
$hold=@()
if($PeerConnectivity -ne 'verified' -or $VlanRoute -ne 'approved'){$hold+='network_path_not_verified'}
if($OnReboot -eq 'unknown' -or $Handoff -in @('none','unknown')){$hold+='storage_handoff_not_verified'}
if($ClientPolicy -ne 'approved'){$hold+='execution_not_approved'}
if(!$os -or $os.FreePhysicalMemory -lt 3GB/1KB){$hold+='low_or_unknown_available_memory'}
if(!$volume -or $volume.AvailableFreeSpace -lt 5GB){$hold+='low_or_unknown_report_drive_space'}
$result=[ordered]@{
    room=$Room; students=$Students; os=$os.Caption; build=$os.BuildNumber
    cpu=$cpu.Name; logical=$cpu.NumberOfLogicalProcessors
    memory_mib=[int]($os.TotalVisibleMemorySize/1024); available_mib=[int]($os.FreePhysicalMemory/1024)
    report_drive_free_gib=[math]::Round($volume.AvailableFreeSpace/1GB,1)
    links=$adapters; budget=$required
    manual=[ordered]@{peer=$PeerConnectivity; vlan=$VlanRoute; reboot=$OnReboot; policy=$ClientPolicy; handoff=$Handoff}
    holds=$hold; verdict='inventory_only_no_admission'
}
$stream=[IO.File]::Open($full,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write)
try {
    $data=[Text.Encoding]::UTF8.GetBytes(($result | ConvertTo-Json -Depth 5))
    $stream.Write($data,0,$data.Length)
    $stream.Flush($true)
} finally { $stream.Dispose() }
Write-Output "Saved $Room inventory. Check actual LAN throughput, projected view and handoff separately."
