[CmdletBinding()]
param([string]$RemoteHost, [string]$RemoteUser, [string]$SshKey, [switch]$DryRun)
$ErrorActionPreference = 'Stop'
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$expected = @('catalog.py','manager.py','postgres.py','release.py','selftest.py','snapshots.py',
    'install.sh','motd','lanshare-ops','lanshare-backup@.service','lanshare-monitor.timer',
    'lanshare-daily.timer','lanshare-maintain.timer')
$root = Join-Path $PSScriptRoot "ops"
$repo = Split-Path $PSScriptRoot
$artifacts = Join-Path $repo ".codex-temp/evidence/ops-release-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path $artifacts | Out-Null
$bundle = Join-Path $artifacts "ops.tgz"
foreach ($name in $expected) {
    $p = Get-Item -LiteralPath (Join-Path $root $name)
    if ($p.PSIsContainer -or ($p.LinkType -in @('SymbolicLink','Junction')) -or
        [IO.File]::ReadAllText($p.FullName).Contains([char]13)) { throw "Expected regular LF source $name" }
}
& tar -czf $bundle -C $root @expected
if ($LASTEXITCODE) { throw "Packaging failed" }
$list = @(& tar -tzf $bundle)
if ($LASTEXITCODE -or $list.Count -ne $expected.Count -or (Compare-Object $list $expected)) {
    throw "Unexpected operations payload"
}
$details = @(& tar -tvzf $bundle)
if ($LASTEXITCODE -or $details.Count -ne $expected.Count -or ($details | Where-Object { $_ -notmatch '^-' })) {
    throw "Payload must contain only regular files."
}
$hash = (Get-FileHash $bundle -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "OPS_ARCHIVE=$bundle"
Write-Host "OPS_SHA256=$hash"
if ($DryRun) { return }
if ($RemoteUser -ne 'root' -or $RemoteHost -notmatch '^[a-zA-Z0-9][a-zA-Z0-9.-]+$') { throw 'Invalid host' }
$target = "$RemoteUser@$RemoteHost"
$argsSSH = @('-o','BatchMode=yes','-o','ConnectTimeout=15','-o','ServerAliveInterval=20','-i',$SshKey)
$work = & ssh @argsSSH $target 'set -e; umask 077; test -d /lanshare/data/postgres; test -f /lanshare/docker.env; test $(df --output=avail -B1 /var/backups | tail -1) -gt 3221225472; mktemp -d /var/tmp/lanshare-ops.XXXXXXXX'
if ($LASTEXITCODE -or $work -cnotmatch '^/var/tmp/lanshare-ops\.[a-zA-Z0-9]{8}$') { throw 'Remote preflight failed' }
& scp -q @argsSSH $bundle ("{0}:{1}/ops.tgz" -f $target,$work)
if ($LASTEXITCODE) { throw "Upload failed, retained $work" }
$run = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'ops-bootstrap.sh'))
$payload = $run.Replace('__WORK__',$work).Replace('__SHA__',$hash).Replace('__FILES__',($expected -join ' ')).Replace([string][char]13, '')
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($payload))
& ssh @argsSSH $target "echo '$encoded' | base64 -d | bash -seu -o pipefail"
if ($LASTEXITCODE) { throw "Operations install failed, inspect $work" }
& ssh @argsSSH $target "test /opt/lanshare-ops/$hash = `$(readlink -e /opt/lanshare-ops/current) && /usr/local/sbin/lanshare-ops monitor"
if ($LASTEXITCODE) { throw "Installed operations version did not pass postflight." }
