param([Parameter(Mandatory=$true)][string]$Evidence)
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '../../.codex-temp/evidence')).Path
$target=(Resolve-Path -LiteralPath $Evidence).Path
if (!$target.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase)) { throw "Not an evidence folder" }
$v=New-Object -ComObject SAPI.SpVoice
$v.Voice=$v.GetVoices('Language=804').Item(0)
$f=New-Object -ComObject SAPI.SpMemoryStream
$f.Format.Type=18
$v.AudioOutputStream=$f
$null=$v.Speak('同学们好，今天我们一起学习计算机网络，请看屏幕上的例子。')
$pcm=$f.GetData()
$stream=[IO.File]::Open((Join-Path $target 'fixture.pcm'),[IO.FileMode]::CreateNew)
try { $stream.Write($pcm,0,$pcm.Length) } finally {$stream.Dispose()}
