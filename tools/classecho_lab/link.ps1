# A02 authorized two-endpoint check. Never discovers neighbours or sends user data.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Send','Receive')][string]$Mode,
    [Parameter(Mandatory)][ipaddress]$Local,
    [Parameter(Mandatory)][ipaddress]$Peer,
    [Parameter(Mandatory)][string]$Report,
    [ValidateRange(1024,65535)][int]$Port=48531,
    [ValidateRange(1,64)][int]$MiB=16
)
$ErrorActionPreference='Stop'
function Test-PrivateIPv4([ipaddress]$Address) {
    if ($Address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) {return $false}
    $b=$Address.GetAddressBytes()
    return ($b[0] -eq 10 -or ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) -or
            ($b[0] -eq 192 -and $b[1] -eq 168) -or $Address.Equals([ipaddress]::Loopback))
}
if (!(Test-PrivateIPv4 $Local) -or !(Test-PrivateIPv4 $Peer)) {throw 'Use two approved private IPv4 endpoints.'}
if ([ipaddress]::IsLoopback($Local) -ne [ipaddress]::IsLoopback($Peer)) {throw 'Do not mix loopback and LAN.'}
$full=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Report)
$destination=[IO.File]::Open($full,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write)
$listener=$null
$client=$null
$timer=[Diagnostics.Stopwatch]::StartNew()
$stage='connect'
$result=[ordered]@{mode=$Mode;loopback=[ipaddress]::IsLoopback($Local);bytes=0;status='failed';mbps=$null}
try {
    if ($Mode -eq 'Send') {
        $listener=[Net.Sockets.TcpListener]::new($Local,$Port)
        $listener.Start(1)
        Write-Output 'Ready for one specified receiver (30s).'
        while (!$listener.Pending()) {
            if ($timer.Elapsed.TotalSeconds -ge 30) {throw 'No receiver'}
            Start-Sleep -Milliseconds 30
        }
        $client=$listener.AcceptTcpClient()
        $listener.Stop()
        if (!$client.Client.RemoteEndPoint.Address.Equals($Peer)) {throw 'Unexpected peer'}
    } else {
        $client=[Net.Sockets.TcpClient]::new([Net.IPEndPoint]::new($Local,0))
        if (!$client.ConnectAsync($Peer,$Port).Wait(6000)) {throw 'No route'}
    }
    $channel=$client.GetStream()
    $channel.ReadTimeout=5000
    $channel.WriteTimeout=5000
    $stage='protocol'
    $header=[Text.Encoding]::ASCII.GetBytes("CE-LAB-1/$MiB/")
    $buf=[byte[]]::new(65536)
    $total=$MiB*1MB
    if ($Mode -eq 'Send') {
        foreach ($byte in $header) {if ($channel.ReadByte() -ne $byte) {throw 'Bad request'}}
        $rng=[Security.Cryptography.RandomNumberGenerator]::Create()
        try {$rng.GetBytes($buf)} finally {$rng.Dispose()}
        $stage='send'
        $timer.Restart()
        while ($result.bytes -lt $total) {
            if ($timer.Elapsed.TotalSeconds -gt 30) {throw 'Transfer deadline'}
            $channel.Write($buf,0,$buf.Length)
            $result.bytes+=$buf.Length
        }
        if ($channel.ReadByte() -ne 1) {throw 'Missing acknowledgement'}
    } else {
        $stage='receive'
        $timer.Restart()
        $channel.Write($header,0,$header.Length)
        while ($result.bytes -lt $total) {
            if ($timer.Elapsed.TotalSeconds -gt 30) {throw 'Transfer deadline'}
            $got=$channel.Read($buf,0,$buf.Length)
            if ($got -le 0) {throw 'Truncated transfer'}
            $result.bytes+=$got
        }
        $channel.WriteByte(1)
    }
    $timer.Stop()
    $result.mbps=[math]::Round($total*8/1e6/$timer.Elapsed.TotalSeconds,2)
    $result.status='complete'
} finally {
    if ($client) {$client.Dispose()}
    if ($listener) {$listener.Stop()}
    $result.stage=$stage
    try {
        $bytes=[Text.Encoding]::UTF8.GetBytes(($result | ConvertTo-Json))
        $destination.Write($bytes,0,$bytes.Length)
    } finally {$destination.Dispose()}
}
Write-Output "One-pair TCP only. $($result.mbps) Mbps."
