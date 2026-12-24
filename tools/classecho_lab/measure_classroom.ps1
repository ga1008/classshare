#Requires -Version 5.1
# Optional lab observer. No input, screen capture, session data or network requests.
[CmdletBinding(DefaultParameterSetName='observe')]
param(
    [Parameter(Mandatory, ParameterSetName='observe')][ValidateRange(1,2147483647)][int]$ClassEchoId,
    [Parameter(Mandatory, ParameterSetName='observe')][ValidateSet(90,120)][int]$Minutes,
    [Parameter(Mandatory, ParameterSetName='observe')][string]$Csv,
    [Parameter(Mandatory, ParameterSetName='test')][switch]$SelfTest
)
$ErrorActionPreference='Stop'
function Get-ClassEchoSample {
    param([int]$RootId, [object[]]$Rows, [int]$Elapsed)
    $children=@{}
    $byId=@{}
    foreach($row in $Rows) {
        $id=[int]$row.ProcessId
        $parent=[int]$row.ParentProcessId
        $byId[$id]=$row
        if(!$children.ContainsKey($parent)) { $children[$parent]=[System.Collections.Generic.List[int]]::new() }
        $children[$parent].Add($id)
    }
    if(!$byId.ContainsKey($RootId) -or $byId[$RootId].Name -ne 'ClassEcho.exe') { throw 'No matching ClassEcho process' }
    $queue=[System.Collections.Generic.Queue[int]]::new()
    $queue.Enqueue($RootId)
    $seen=[System.Collections.Generic.HashSet[int]]::new()
    [long]$memory=0
    [long]$privateBytes=0
    [long]$models=0
    [long]$ticks=0
    while($queue.Count) {
        $id=$queue.Dequeue()
        if(!$seen.Add($id)) { continue }
        $row=$byId[$id]
        $memory+=[long]$row.WorkingSetSize
        $privateBytes+=[long]$row.PrivatePageCount
        $ticks+=[long]$row.UserModeTime+[long]$row.KernelModeTime
        if($row.Name -eq 'worker.exe') { $models+=[long]$row.WorkingSetSize }
        foreach($child in $children[$id]) {
            if($byId[$child].CreationDate -ge $row.CreationDate) { $queue.Enqueue($child) }
        }
    }
    [pscustomobject][ordered]@{
        elapsed_s=$Elapsed
        logical_cpus=[Environment]::ProcessorCount
        processes=$seen.Count
        tree_working_bytes=$memory
        tree_private_bytes=$privateBytes
        model_working_bytes=$models
        active_process_cpu_ms=[long]($ticks/10000)
    }
}
$props='Name','ProcessId','ParentProcessId','CreationDate','WorkingSetSize','PrivatePageCount','UserModeTime','KernelModeTime'
if($SelfTest) {
    $fixture=@(
        @{Name='ClassEcho.exe';ProcessId=1;ParentProcessId=0;CreationDate=4;WorkingSetSize=8;PrivatePageCount=5},
        @{Name='worker.exe';ProcessId=2;ParentProcessId=1;CreationDate=5;WorkingSetSize=11;PrivatePageCount=6},
        @{Name='child';ProcessId=3;ParentProcessId=2;CreationDate=6;WorkingSetSize=3;PrivatePageCount=1},
        @{Name='stale';ProcessId=4;ParentProcessId=1;CreationDate=3;WorkingSetSize=100}
    )
    $sample=Get-ClassEchoSample 1 $fixture 60
    if($sample.processes -ne 3 -or $sample.tree_working_bytes -ne 22 -or
        $sample.tree_private_bytes -ne 12 -or $sample.model_working_bytes -ne 11) {throw 'Invalid totals'}
    $current=Get-CimInstance -ClassName Win32_Process -Property $props -Filter "ProcessId=$PID"
    if(!$current.WorkingSetSize) {throw 'CIM unavailable'}
    'PASS synthetic process tree, PID reuse, separate model count and local counters'
    return
}
$target=Get-Process -Id $ClassEchoId
if($target.ProcessName -ne 'ClassEcho') {throw 'Expected an active ClassEcho.exe'}
$path=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Csv)
if([IO.Path]::GetExtension($path) -ne '.csv' -or $path.StartsWith('\\')) {throw 'Choose a new local CSV'}
$stream=[IO.File]::Open($path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
try {
    $writer=[IO.StreamWriter]::new($stream,[Text.Encoding]::UTF8)
    $writer.AutoFlush=$true
    $timer=[Diagnostics.Stopwatch]::StartNew()
    for($i=0;$i -le $Minutes;$i++) {
        $delay=[int](60000*$i-$timer.ElapsedMilliseconds)
        if($delay -gt 0) {Start-Sleep -Milliseconds $delay}
        $rows=Get-CimInstance -ClassName Win32_Process -Property $props
        if($target.HasExited) {throw 'Client exited. Keep the partial CSV and mark this run interrupted.'}
        $sample=Get-ClassEchoSample $ClassEchoId $rows ([int]$timer.Elapsed.TotalSeconds)
        $lines=$sample | ConvertTo-Csv -NoTypeInformation
        if($i -eq 0) {$writer.WriteLine($lines[0])}
        $writer.WriteLine($lines[1])
        if($i -in 5,45,89) {Write-Output "Minute $i - record the planned lab event and verify the time mark."}
    }
    'Sampling complete. Review the recording and time marks separately.'
} finally {
    if($writer) {$writer.Dispose()}
    $stream.Dispose()
}
