# School administrator tool. Preview is the default. No certificate installation.
[CmdletBinding()]
param([switch]$Apply,[switch]$LearnBroadcast,[switch]$SelfTest,[string]$DnsName,[string]$TeacherAccount)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function Get-ClassEchoEndpoint([string]$Name) {
    $Name=$Name.Trim().ToLowerInvariant()
    if ($Name -cnotmatch '\A(?=.{4,180}\z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}\z') {
        throw 'Supply a school DNS name for this computer.'
    }
    return $Name
}
function Test-ClassEchoPrivateIP([string]$IP) {
    return ($IP -match '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[0-1])\.)' -and
        [Net.IPAddress]::Parse($IP).AddressFamily -eq [Net.Sockets.AddressFamily]::InterNetwork)
}
function New-ClassEchoPlan([string]$Name,[string]$Hash,[string]$Sid) {
    $Name=Get-ClassEchoEndpoint $Name
    if ($Hash -notmatch '^[a-f0-9]{40}$' -or $Sid -notmatch '^S-1-5-[0-9-]+$') { throw 'Invalid certificate or user' }
    $uri='https://'+$Name+':44321/classecho-near/'
    $endpoint=$Name+':44321'
    return [pscustomobject]@{
        Bind=@('http','add','sslcert',"hostnameport=$endpoint","certhash=$Hash",'certstorename=MY','appid={4bb0c52e-b828-48b8-97ba-736fab441761}')
        Url=@('http','add','urlacl',"url=$uri","sddl=D:(A;;GX;;;$Sid)")
        Unbind=@('http','delete','sslcert',"hostnameport=$endpoint")
        Unreserve=@('http','delete','urlacl',"url=$uri")
    }
}
function Get-ClassEchoBroadcastEntry([string]$Path,[string]$ClassName) {
    if ($ClassName -notmatch '^[A-Za-z0-9_.:-]{1,63}$' -or $Path -match '[|;\r\n]' -or $Path -notmatch '\.exe$') { throw 'Unsupported window' }
    $file=[IO.Path]::GetFullPath($Path)
    foreach ($root in @($env:ProgramFiles,[Environment]::GetFolderPath('ProgramFilesX86'))) {
        if ($root -and $file.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase)) {
            return "broadcast|$file|$ClassName"
        }
    }
    throw 'Only school-installed Program Files applications are eligible.'
}
if ($SelfTest) {
    $plan=New-ClassEchoPlan 'P1.lab.example' ('a'*40) 'S-1-5-21-1'
    if ($plan.Url[3] -cne 'url=https://p1.lab.example:44321/classecho-near/') { throw 'Endpoint mismatch' }
    foreach ($name in 'aa..lab','127.0.0.1','foo:33.school','a;b.edu','-abc.school','abc-.edu') {
        $rejected=$false
        try { $null=Get-ClassEchoEndpoint $name } catch { $rejected=$true }
        if (!$rejected) { throw 'Invalid host accepted' }
    }
    if (!(Test-ClassEchoPrivateIP '172.31.1.3') -or (Test-ClassEchoPrivateIP '172.32.1.3') -or (Test-ClassEchoPrivateIP '127.0.0.1')) { throw 'Network mismatch' }
    $null=Get-ClassEchoBroadcastEntry "$env:ProgramFiles\Lab\Demo.exe" 'SchoolBroadcast'
    $rejected=$false
    try { $null=Get-ClassEchoBroadcastEntry 'C:\Temp\Demo.exe' 'SchoolBroadcast' } catch { $rejected=$true }
    if (!$rejected) { throw 'Unmanaged program accepted' }
    'PASS DNS / private IPv4 / binding / narrow URL reservation / broadcast allowlist. No machine changes.'
    return
}
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
if ($Apply -and !([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Apply requires the school administrator.'
}
if ($LearnBroadcast) {
    Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class EchoBroadcastTarget {
    [DllImport("user32")]public static extern IntPtr GetForegroundWindow();
    [DllImport("user32")]public static extern uint GetWindowThreadProcessId(IntPtr h,out int pid);
    [DllImport("user32",CharSet=CharSet.Unicode)]public static extern int GetClassName(IntPtr h,StringBuilder b,int size);
}
"@
    'Switch to the school broadcast window within five seconds.'
    Start-Sleep -Seconds 5
    $target=[EchoBroadcastTarget]::GetForegroundWindow()
    $processId=0
    $null=[EchoBroadcastTarget]::GetWindowThreadProcessId($target,[ref]$processId)
    $class=[Text.StringBuilder]::new(64)
    if (![EchoBroadcastTarget]::GetClassName($target,$class,64)) { throw 'No target' }
    $exe=(Get-Process -Id $processId).Path
    $entry=Get-ClassEchoBroadcastEntry $exe $class.ToString()
    if ([EchoBroadcastTarget]::GetForegroundWindow() -ne $target) { throw 'Window changed' }
    $old=[Environment]::GetEnvironmentVariable('CLASSECHO_PRESENTATION_WINDOWS','Machine')
    if ($entry -cin ($old -split ';')) { 'Already approved'; return }
    $merged=(@($old,$entry) | Where-Object { $_ }) -join ';'
    if ($merged.Length -gt 4096) { throw 'Configuration too long' }
    $entry
    if ($Apply -and (Read-Host 'Type APPROVE after verifying the application and window') -ceq 'APPROVE') {
        [Environment]::SetEnvironmentVariable('CLASSECHO_PRESENTATION_WINDOWS',$merged,'Machine')
        'Approved. Restart ClassEcho after signing back in.'
    }
    return
}
if (!$DnsName) { $DnsName=[Net.Dns]::GetHostEntry([Net.Dns]::GetHostName()).HostName }
$DnsName=Get-ClassEchoEndpoint $DnsName
if (!$TeacherAccount) { $TeacherAccount=$identity.Name }
$sid=([Security.Principal.NTAccount]::new($TeacherAccount)).Translate([Security.Principal.SecurityIdentifier]).Value
$local=@(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.AddressState -eq 'Preferred' } | Select-Object -ExpandProperty IPAddress)
$addresses=@([Net.Dns]::GetHostAddresses($DnsName) | Where-Object { $_.AddressFamily -eq 'InterNetwork' } | ForEach-Object { $_.IPAddressToString })
if (!$addresses.Count) { throw 'No IPv4 record for this school DNS name.' }
foreach ($addr in $addresses) {
    if ($addr -notin $local -or !(Test-ClassEchoPrivateIP $addr)) { throw 'DNS must resolve to this PC on a private network.' }
}
$cert=Get-ChildItem Cert:\LocalMachine\My | Where-Object {
    $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date).AddDays(1) -and $DnsName -in $_.DnsNameList.Unicode -and
        (Test-Certificate -Cert $_ -Policy SSL -DNSName $DnsName -ErrorAction SilentlyContinue)
} | Sort-Object NotAfter -Descending | Select-Object -First 1
if (!$cert) { throw 'Install a school-issued server certificate for this exact DNS name.' }
$plan=New-ClassEchoPlan $DnsName $cert.Thumbprint $sid
$rule='ClassEcho-Near-44321'
"Private local subnet, Domain/Private profiles only, TCP 44321. Account $TeacherAccount"
"Add this name to the server CLASSECHO_NEAR_HOSTS list: $DnsName"
"Certificate valid until $($cert.NotAfter)"
if (!$Apply) { 'Preview only. Use -Apply with the classroom account to provision this machine.'; return }
if ([Environment]::GetEnvironmentVariable('CLASSECHO_NEAR_HOST','Machine') -or (Get-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue)) { throw 'Already configured. Existing objects are never overwritten.' }
function Invoke-ClassEchoHttp([string[]]$NetArgs) {
    & "$env:SystemRoot\System32\netsh.exe" @NetArgs
    if ($LASTEXITCODE -ne 0) { throw "HTTP binding failed ($LASTEXITCODE)" }
}
$bound=$false
$reserved=$false
$opened=$false
try {
    Invoke-ClassEchoHttp $plan.Bind
    $bound=$true
    Invoke-ClassEchoHttp $plan.Url
    $reserved=$true
    $null=New-NetFirewallRule -Name $rule -DisplayName 'ClassEcho Near (private local subnet)' -Direction Inbound -Protocol TCP -LocalPort 44321 -Profile Domain,Private -Action Allow -RemoteAddress LocalSubnet -LocalAddress $addresses
    $opened=$true
    [Environment]::SetEnvironmentVariable('CLASSECHO_NEAR_HOST',$DnsName,'Machine')
    'Ready. Restart ClassEcho and verify from the approved phone on the same LAN.'
} catch {
    # Undo only objects created by this invocation.
    if ($opened) { Remove-NetFirewallRule -Name $rule }
    if ($reserved) { Invoke-ClassEchoHttp $plan.Unreserve }
    if ($bound) { Invoke-ClassEchoHttp $plan.Unbind }
    throw
}
