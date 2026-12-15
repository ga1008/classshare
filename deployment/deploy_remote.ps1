<#
.SYNOPSIS
Deploy local Lanshare code to the remote Docker Compose server.

.DESCRIPTION
This script packages local code/configuration files, uploads them to the remote
/lanshare directory, backs up remote code, optionally backs up the SQLite
database for legacy hosts. PostgreSQL uses a verified host controller and
quiesced cutover. The script rebuilds Docker Compose, and starts services in the
background.

It intentionally never uploads or replaces production runtime data such as
lanshare/data, logs, submissions, storage, .env, or docker.env.

Every archive gets a unique LANSHARE_RELEASE_ID. After a successful restart,
the application uses that ID to make each browser clear only its HTTP cache on
the next HTML request. Browser storage and server-side assignment/exam drafts
are deliberately preserved.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\deployment\deploy_remote.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\deployment\deploy_remote.ps1 -DryRun

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\deployment\deploy_remote.ps1 -DryRun -MigrationReport C:\offline-lab\native-report.json -MigrationBackup C:\offline-lab\snapshot.dump
#>

[CmdletBinding()]
param(
    [string]$RemoteHost = $env:LANSHARE_DEPLOY_HOST,
    [switch]$OperationsOnly,
    [string]$RemoteUser = "root",
    [string]$RemotePath = "/lanshare",
    [string]$SshKey = "$env:USERPROFILE\.ssh\lanshare_deploy_rsa",
    [int]$KeepBackups = 2,
    [string]$BackupDir = "/tmp/lanshare-deploy-backups",
    [string]$MigrationReport = "",
    [string]$MigrationBackup = "",
    [switch]$DryRun,
    [switch]$KeepLocalArtifacts,
    [switch]$QuiesceForMigration,
    [switch]$SkipDatabaseBackup,
    [switch]$SkipHealthCheck
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Git blob IDs of the three reviewed portable examples shipped with the author guide.
$publicGameBlobs = [ordered]@{
    "docs/minigames/downloads/beacon-relay.zip" = "2002421e110aaabe1d45b7c6e1c3658734c50dd9"
    "docs/minigames/downloads/star-map.zip" = "ec0ea4e4e7876529b5ae8f132053d2a7a8498f18"
    "docs/minigames/downloads/three-in-line.zip" = "e390930e752cd4520dfb9ff78e09cd003ce00b14"
}
$publicGameManifest = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($publicGameBlobs | ConvertTo-Json -Compress)))

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Require-Command {
    param([string]$Name)
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Required command '$Name' was not found in PATH."
    }
}

function Normalize-ArchivePath {
    param([string]$Path)
    return ($Path -replace "\\", "/").Trim()
}

function Test-ProtectedDeployPath {
    param([string]$Path)

    $p = Normalize-ArchivePath $Path
    while ($p.StartsWith("./", [System.StringComparison]::Ordinal)) {
        $p = $p.Substring(2)
    }
    if ([string]::IsNullOrWhiteSpace($p)) {
        return $true
    }
    if ($p.StartsWith("/") -or $p -match "(^|/)\.\.(/|$)") {
        return $true
    }
    if ($p -cmatch "[^\x00-\x7F]") {
        return $true
    }

    $protectedPrefixes = @(
        ".git/",
        ".claude/",
        ".idea/",
        ".sync_state/",
        ".deploy_tmp/",
        "doc/online-data-backups/",
        "deployment/ops/",
        "deployment/deploy_remote.ps1",
        "deployment/install_ops.ps1",
        "deployment/ops-bootstrap.sh",
        ".codex_tmp/",
        ".codex-temp/",
        ".tmp_loadtest_run",
        ".tmp_loadtest_run2",
        "__pycache__/",
        ".pytest_cache/",
        "attendance/",
        "chat_logs/",
        "data/",
        "dist/",
        "build/",
        "homework_submissions/",
        "logs/",
        "node_modules/",
        "rosters/",
        "shared_files/",
        "storage/",
        "test-results/",
        "venv/",
        ".venv/",
        "env/",
        "ENV/",
        "tools/guardianangel.net.cn_nginx/",
        "tools/cert-backup-",
        "tools/cert-new-",
        "docs/ai-vision-",
        "docs/ai-multimodal-grading-benchmark-"
    )

    foreach ($prefix in $protectedPrefixes) {
        if ($p.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }

    $fileName = Split-Path -Leaf $p
    if ($fileName -in @(".env", "docker.env", "_.env", "settings.zip")) {
        return $true
    }
    if ($fileName -match "\.env$") {
        return $true
    }
    if ($fileName -match "\.log$") {
        return $true
    }
    if ($fileName -match "\.pyc$") {
        return $true
    }
    if ($fileName -match "\.zip$") {
        return $p -cnotin $publicGameBlobs.Keys
    }
    if ($fileName -match "\.(key|pem|pfx|p12|jks|csr|crt)$") {
        return $true
    }

    return $false
}

function Get-DeployFileList {
    param([string]$RepoRoot)

    Push-Location $RepoRoot
    try {
        $insideGit = $false
        try {
            $insideGit = ((& git rev-parse --is-inside-work-tree 2>$null) -eq "true")
        } catch {
            $insideGit = $false
        }

        if ($insideGit) {
            $rawFiles = & git -c core.quotePath=false ls-files -co --exclude-standard
            if ($LASTEXITCODE -ne 0) {
                throw "git ls-files failed."
            }
        } else {
            Write-Warning "Not inside a Git worktree; falling back to filesystem enumeration."
            $rawFiles = Get-ChildItem -Path $RepoRoot -Recurse -File -Force |
                ForEach-Object {
                    $_.FullName.Substring($RepoRoot.Length).TrimStart("\", "/")
                }
        }

        # Only this explicit gitignored build directory may supplement Git.
        $frontendOutput = Join-Path $RepoRoot "static/dist"
        if (Test-Path -LiteralPath $frontendOutput -PathType Container) {
            $rawFiles += @(Get-ChildItem -LiteralPath $frontendOutput -Recurse -File | Where-Object {
                -not ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -and
                $_.Extension -match '^\.(js|css|json|woff|woff2|ttf|svg|png|webp)$'
            } | ForEach-Object { $_.FullName.Substring($RepoRoot.Length).TrimStart("\", "/") })
        }

        $files = @()
        foreach ($item in $rawFiles) {
            $path = Normalize-ArchivePath $item
            if (-not [string]::IsNullOrWhiteSpace($path) -and -not (Test-ProtectedDeployPath $path)) {
                $files += $path
            }
        }

        $files = $files | Sort-Object -Unique
        if (-not $files -or $files.Count -eq 0) {
            throw "No deployable files were found."
        }
        return $files
    } finally {
        Pop-Location
    }
}

function Write-Utf8NoBomFile {
    param(
        [string]$Path,
        [string]$Content
    )
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $encoding)
}

$hostFile = Join-Path $PSScriptRoot "../.deploy_tmp/remote-host.txt"
if (-not $RemoteHost -and (Test-Path -LiteralPath $hostFile -PathType Leaf)) {
    $RemoteHost = [IO.File]::ReadAllText($hostFile).Trim()
}
if (-not $DryRun -and ($RemoteHost -notmatch '^[A-Za-z0-9][A-Za-z0-9.-]+$' -or $RemoteUser -notmatch '^[A-Za-z_][A-Za-z0-9_-]+$')) {
    throw "Set LANSHARE_DEPLOY_HOST or supply -RemoteHost."
}
if ($OperationsOnly) {
    & (Join-Path $PSScriptRoot "install_ops.ps1") -RemoteHost $RemoteHost -RemoteUser $RemoteUser -SshKey $SshKey -DryRun:$DryRun
    return
}
if ($BackupDir -notmatch '^/(?:tmp/lanshare-deploy-backups|var/backups/lanshare-releases/[A-Za-z0-9][A-Za-z0-9._-]{0,110}/cutover)$' -or
    $RemotePath -notmatch '^/[A-Za-z0-9_-]+$') { throw "Unsafe deployment directory." }
if ($KeepBackups -lt 2 -or $KeepBackups -gt 20) {
    throw "KeepBackups must be between 2 and 20."
}
if ($RemotePath -eq "/" -or [string]::IsNullOrWhiteSpace($RemotePath)) {
    throw "RemotePath '$RemotePath' is unsafe."
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$deployId = Get-Date -Format "yyyyMMdd-HHmmss"
$uploadId = "$deployId-$([guid]::NewGuid().ToString('N'))"
$localWorkDir = Join-Path ([System.IO.Path]::GetTempPath()) "lanshare-deploy-$uploadId"
$archiveName = "lanshare-code-$uploadId.tgz"
$archivePath = Join-Path $localWorkDir $archiveName
$manifestPath = Join-Path $localWorkDir "deploy-files.txt"
$remoteScriptPath = Join-Path $localWorkDir "remote-deploy.sh"
$remoteArchivePath = "/tmp/$archiveName"
$remoteScriptUploadPath = "/tmp/lanshare-remote-deploy-$uploadId.sh"
$remote = "$RemoteUser@$RemoteHost"

New-Item -ItemType Directory -Force -Path $localWorkDir | Out-Null

try {
    Write-Step "Checking local tools"
    Require-Command git
    Require-Command tar
    Require-Command ssh
    Require-Command scp
    Require-Command python
    if (-not (Test-Path -LiteralPath $SshKey)) {
        throw "SSH key not found: $SshKey"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $repoRoot "docker-compose.yml"))) {
        throw "docker-compose.yml was not found under $repoRoot."
    }

    Write-Step "Checking PostgreSQL deployment gates"
    Push-Location $repoRoot
    try {
        $migrationReportPath = Join-Path $localWorkDir "migration-report.json"
        if ([string]::IsNullOrWhiteSpace($MigrationReport) -ne [string]::IsNullOrWhiteSpace($MigrationBackup)) {
            throw "MigrationReport and MigrationBackup must be provided together."
        }
        if ($QuiesceForMigration -and ($SkipDatabaseBackup -or [string]::IsNullOrWhiteSpace($MigrationReport))) {
            throw "QuiesceForMigration requires a native MigrationReport/Backup and cannot skip the cutover backup."
        }
        $localDockerEnv = Join-Path $repoRoot "docker.env"
        $configuredPostgres = (Test-Path -LiteralPath $localDockerEnv) -and
            ((Get-Content -LiteralPath $localDockerEnv -Raw) -match '(?im)^\s*DB_ENGINE\s*=\s*["'']?postgres["'']?\s*(?:#.*)?$')
        if (-not [string]::IsNullOrWhiteSpace($MigrationReport)) {
            $nativeReport = (Resolve-Path -LiteralPath $MigrationReport).Path
            $nativeBackup = (Resolve-Path -LiteralPath $MigrationBackup).Path
            & python tools\deploy\validate_native_pg_rehearsal.py --report $nativeReport --backup-file $nativeBackup --repo-root $repoRoot --json-output (Join-Path $localWorkDir "native-migration-validation.json")
            if ($LASTEXITCODE -ne 0) {
                throw "Native PostgreSQL report, backup or migration source validation failed."
            }
            Copy-Item -LiteralPath $nativeReport -Destination $migrationReportPath
        } elseif ($configuredPostgres) {
            throw "PostgreSQL requires an explicit native MigrationReport and matching MigrationBackup; SQLite rehearsal is not sufficient."
        } else {
            # Preserve the explicit legacy SQLite flow. Never substitute it for
            # the native PostgreSQL backup/source validation above.
            $previousDbEngine = $env:DB_ENGINE
            $env:DB_ENGINE = "sqlite"
            try {
                & python tools\deploy\migration_dry_run.py --json-output $migrationReportPath
            } finally {
                if ($null -eq $previousDbEngine) {
                    Remove-Item Env:\DB_ENGINE -ErrorAction SilentlyContinue
                } else {
                    $env:DB_ENGINE = $previousDbEngine
                }
            }
            if ($LASTEXITCODE -ne 0) {
                throw "SQLite migration dry-run failed. See $migrationReportPath."
            }
        }
        & python tools\deploy\postgres_preflight.py --migration-report $migrationReportPath --json-output (Join-Path $localWorkDir "postgres-preflight.json")
        if ($LASTEXITCODE -ne 0) {
            throw "PostgreSQL deployment preflight failed. See $(Join-Path $localWorkDir "postgres-preflight.json")."
        }
    } finally {
        Pop-Location
    }

    Write-Step "Building deploy manifest"
    $files = Get-DeployFileList -RepoRoot $repoRoot
    $badFiles = $files | Where-Object { Test-ProtectedDeployPath $_ }
    if ($badFiles) {
        throw "Protected paths unexpectedly entered the deploy manifest:`n$($badFiles -join "`n")"
    }
    $missingFiles = $files | Where-Object { -not (Test-Path -LiteralPath (Join-Path $repoRoot ($_ -replace "/", [System.IO.Path]::DirectorySeparatorChar))) }
    if ($missingFiles) {
        throw "Deploy manifest contains paths that do not exist locally:`n$($missingFiles -join "`n")"
    }
    Write-Utf8NoBomFile -Path $manifestPath -Content (($files -join "`n") + "`n")
    Write-Host "Deployable files: $($files.Count)"

    Write-Step "Creating archive"
    Push-Location $repoRoot
    try {
        & tar -czf $archivePath -T $manifestPath
        if ($LASTEXITCODE -ne 0) {
            throw "tar failed while creating $archivePath."
        }
    } finally {
        Pop-Location
    }

    $archiveList = & tar -tzf $archivePath
    if ($LASTEXITCODE -ne 0) {
        throw "tar failed while reading back $archivePath."
    }
    $archiveBad = $archiveList | Where-Object { Test-ProtectedDeployPath $_ }
    if ($archiveBad) {
        throw "Archive contains protected paths and will not be deployed:`n$($archiveBad -join "`n")"
    }
    $sampleVerifier = Join-Path $repoRoot "deployment/docker/verify_release_game_samples.py"
    & python $sampleVerifier --archive $archivePath $publicGameManifest
    if ($LASTEXITCODE -ne 0) {
        throw "The release archive does not contain the reviewed game package bytes."
    }

    $archiveInfo = Get-Item -LiteralPath $archivePath
    $archiveHash = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    $cacheReleaseId = "$deployId-$($archiveHash.Substring(0, 12))"
    Write-Host ("Archive: {0} ({1:N2} MB)" -f $archivePath, ($archiveInfo.Length / 1MB))
    Write-Host "Browser cache release: $cacheReleaseId"

    if ($DryRun) {
        Write-Step "Dry run complete"
        Write-Host "No files were uploaded and Docker Compose was not touched."
        Write-Host "First 30 deploy files:"
        $files | Select-Object -First 30 | ForEach-Object { Write-Host "  $_" }
        return
    }

    $remoteScript = @'
#!/usr/bin/env bash
set -Eeuo pipefail

remote_path="${1:?remote path required}"
archive="${2:?archive path required}"
keep_backups="${3:?backup retention required}"
backup_dir="${4:?backup directory required}"
skip_database_backup="${5:-False}"
skip_health_check="${6:-False}"
cache_release_id="${7:?browser cache release id required}"
quiesce_for_migration="${8:-False}"
managed=False
started=False
archive_sha="__ARCHIVE_SHA__"
ops() { /usr/local/sbin/lanshare-ops "$@" --inherited; }
on_deploy_exit() {
  local rc=$?
  trap - EXIT
  if [ "$rc" != 0 ] && [ "$started" = True ]; then
    ops fail "$cache_release_id" || echo "RECOVERY_INCOMPLETE: inspect the protected deployment journal" >&2
    echo "CUTOVER_FAILED: automatic code rollback is limited to pre-migration failures. Never auto-restore a live database." >&2
  fi
  if [ -n "${list:-}" ]; then rm -f -- "$list"; fi
  exit "$rc"
}
trap on_deploy_exit EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
echo "$archive_sha  $archive" | sha256sum -c -

if [ "$remote_path" = "/" ] || [ -z "$remote_path" ]; then
  echo "Unsafe remote path: $remote_path" >&2
  exit 2
fi
if [ ! -d "$remote_path" ]; then
  echo "Remote path does not exist: $remote_path" >&2
  exit 2
fi
if ! [[ "$keep_backups" =~ ^[0-9]+$ ]] || [ "$keep_backups" -lt 2 ] || [ "$keep_backups" -gt 20 ]; then
  echo "Invalid backup retention: $keep_backups" >&2
  exit 2
fi
if ! [[ "$cache_release_id" =~ ^[A-Za-z0-9._-]{8,96}$ ]]; then
  echo "Invalid browser cache release ID: $cache_release_id" >&2
  exit 2
fi

list="$(mktemp /tmp/lanshare-deploy-files.XXXXXXXX)"
tar -tzf "$archive" > "$list"

if awk '($0 ~ /^\// || $0 ~ /(^|\/)\.\.(\/|$)/) {print; bad=1} END{exit bad}' "$list"; then
  :
else
  echo "Archive contains unsafe absolute or parent paths." >&2
  exit 2
fi

if grep -E '(^|/)(data|attendance|chat_logs|homework_submissions|logs|rosters|shared_files|storage|node_modules|venv|\.venv|\.git|\.claude|tools/guardianangel\.net\.cn_nginx)(/|$)|(^|/)(\.env|docker\.env|[^/]*\.env)$' "$list"; then
  echo "Archive contains protected production/runtime paths. Refusing to deploy." >&2
  exit 2
fi

sample_manifest='__PUBLIC_GAME_MANIFEST__'
python3 - --archive "$archive" "$sample_manifest" <<'VERIFY_GAME_SAMPLES'
__PUBLIC_GAME_VERIFIER__
VERIFY_GAME_SAMPLES

cd "$remote_path"
ts="$(date +%Y%m%d-%H%M%S)"

configure_compose_cmd() {
  compose_cmd=(docker compose)
  compose_files_description="docker-compose.yml"
  minigames_enabled=False
  material_export_worker_enabled=False
  local db_engine="" services
  if [ -f "$remote_path/docker.env" ]; then
    db_engine="$(awk -F= '$1 == "DB_ENGINE" {print $2; exit}' "$remote_path/docker.env" | tr -d ' "\r')"
  fi
  if [ "$db_engine" = "postgres" ] && [ -f "$remote_path/docker-compose.postgres.yml" ]; then
    compose_cmd=(docker compose -f docker-compose.yml -f docker-compose.postgres.yml)
    compose_files_description="docker-compose.yml + docker-compose.postgres.yml"
  fi
  if [ -f "$remote_path/deployment/docker/minigame-compose.sh" ]; then
    source "$remote_path/deployment/docker/minigame-compose.sh"
    configure_minigames_overlay "${1:-after_extract}" || return $?
  elif [ -f "$remote_path/minigames.env" ] && [ "${1:-}" != "before_extract" ]; then
    echo "Missing optional minigames deployment helper." >&2
    return 2
  fi
  if [ -f "$remote_path/docker-compose.yml" ]; then
    services="$("${compose_cmd[@]}" config --services)" || return $?
    if grep -qx 'material-export-worker' <<< "$services"; then
      material_export_worker_enabled=True
    fi
  fi
  echo "COMPOSE_FILES=$compose_files_description"
}

configure_compose_cmd before_extract

db_engine=""
if [ -f "$remote_path/docker.env" ]; then
  db_engine="$(awk -F= '$1 == "DB_ENGINE" {print $2; exit}' "$remote_path/docker.env" | tr -d ' "\r')"
fi
echo "DB_ENGINE=${db_engine:-sqlite}"
writer_services=(app ai mailer blog-crawler scheduler agent-worker)
if [ "$minigames_enabled" = "True" ]; then writer_services+=(game-api game-content); fi
if [ "$material_export_worker_enabled" = "True" ]; then writer_services+=(material-export-worker); fi
if [ "$db_engine" = postgres ]; then
  if [ "$quiesce_for_migration" != True ] || [ "$skip_health_check" = True ] || [ "$skip_database_backup" = True ] || [ "$remote_path" != /lanshare ]; then
    echo "Managed PostgreSQL requires protected migration and all health checks." >&2
    exit 2
  fi
  managed=True
  exec 8>>/var/backups/lanshare-managed/operation.lock
  flock -n 8 || { echo "Release or maintenance already in progress" >&2; exit 75; }
  result="$(ops begin "$cache_release_id" --directory "$backup_dir" --ts "$ts" --keep "$keep_backups" --bytes "$(stat -c %s "$archive")")"
  started=True
  backup_dir="$(sed -n 's/^BACKUP_DIR=//p' <<< "$result")"
  test -n "$backup_dir"
else
  mkdir -p "$backup_dir"
fi
if [ "$quiesce_for_migration" = "True" ]; then
  if [ "$db_engine" != "postgres" ] || [ "$skip_database_backup" = "True" ]; then
    echo "Quiesced migration requires PostgreSQL and an enabled cutover backup." >&2
    exit 2
  fi
  # The canonical stack binds runtime data only. Reject unexpected live source
  # mounts before extraction rather than changing code under an old process.
  for service in "${writer_services[@]}"; do
    container_id="$("${compose_cmd[@]}" ps -q "$service")"
    if [ -n "$container_id" ]; then
      while IFS= read -r mount; do
        case "$mount" in
          /app/data|/app/attendance|/app/chat_logs|/app/homework_submissions|/app/logs|/app/rosters|/app/shared_files|/app/storage) ;;
          /app/data/games/locks|/app/data/games/versions) [ "$service" = "game-content" ] || exit 2 ;;
          /app/data/games|/app/minigame-register) [ "$service" = "game-api" ] || exit 2 ;;
          /app|/app/*) echo "Unexpected source mount in $service: $mount; stop and use a separate release build directory." >&2; exit 2 ;;
        esac
      done < <(docker inspect --format '{{range .Mounts}}{{println .Destination}}{{end}}' "$container_id")
      old_image="$(docker inspect --format '{{.Image}}' "$container_id")"
      rollback_tag="lanshare-app:rollback-$ts-$service"
      docker image tag "$old_image" "$rollback_tag"
      echo "ROLLBACK_IMAGE=$service:$rollback_tag"
    fi
  done
fi

echo "Backing up remote code to $backup_dir"
code_backup="$backup_dir/code-$ts.tgz"
(umask 077
tar \
  --exclude='./.codex-temp' --exclude='./.deploy_tmp' --exclude='./doc/online-data-backups' \
  --exclude='./.git' \
  --exclude='./.claude' \
  --exclude='./.env' \
  --exclude='./*.env' \
  --exclude='./docker.env' \
  --exclude='./attendance' \
  --exclude='./chat_logs' \
  --exclude='./data' \
  --exclude='./dist' \
  --exclude='./build' \
  --exclude='./homework_submissions' \
  --exclude='./logs' \
  --exclude='./node_modules' \
  --exclude='./rosters' \
  --exclude='./shared_files' \
  --exclude='./storage' \
  --exclude='./test-results' \
  --exclude='./venv' \
  --exclude='./.venv' \
  --exclude='./tools/guardianangel.net.cn_nginx' \
  -czf "$code_backup.partial" -C "$remote_path" .
gzip -t "$code_backup.partial"
mv -T "$code_backup.partial" "$code_backup"
)
echo "CODE_BACKUP=$code_backup"

if [ "$quiesce_for_migration" != "True" ] && [ "$skip_database_backup" != "True" ]; then
    # Legacy SQLite engine: keep the online sqlite backup path.
    db_path=""
    if [ -f "$remote_path/data/classroom.db" ]; then
      db_path="$remote_path/data/classroom.db"
    elif [ -f "$remote_path/data/db/classroom.db" ]; then
      db_path="$remote_path/data/db/classroom.db"
    fi
    if [ -n "$db_path" ] && [ -f "$db_path" ] && command -v python3 >/dev/null 2>&1; then
      db_backup="$backup_dir/db-$ts.db"
      python3 - "$db_path" "$db_backup" <<'PY'
import sqlite3
import sys

src, dst = sys.argv[1], sys.argv[2]
source = sqlite3.connect(src)
target = sqlite3.connect(dst)
try:
    source.backup(target)
finally:
    target.close()
    source.close()
PY
      echo "DB_BACKUP=$db_backup"
    else
      echo "SQLite backup unavailable" >&2; exit 2
    fi
else
  echo "Early database backup skipped; quiesced mode takes a mandatory backup after writers stop."
fi

# No pruning before cutover. Only registry-owned points can be retired.
echo "Extracting code archive into $remote_path"
if [ "$managed" = True ]; then
  ops apply "$cache_release_id" --archive "$archive" --sha256 "$archive_sha"
else
  tar -xzf "$archive" -C "$remote_path"
fi
if [ -f "$remote_path/deployment/docker/entrypoint.sh" ]; then
  chmod +x "$remote_path/deployment/docker/entrypoint.sh"
fi
configure_compose_cmd
if [ "$minigames_enabled" = "True" ] && [[ " ${writer_services[*]} " != *" game-content "* ]]; then
  writer_services+=(game-api game-content)
fi
if [ "$material_export_worker_enabled" = "True" ] && [[ " ${writer_services[*]} " != *" material-export-worker "* ]]; then
  writer_services+=(material-export-worker)
fi

docker_env="$remote_path/docker.env"
if [ -f "$docker_env" ]; then
  echo "Updating browser cache release marker"
  if command -v python3 >/dev/null 2>&1; then
    remote_python="python3"
  elif command -v python >/dev/null 2>&1; then
    remote_python="python"
  else
    echo "Neither python3 nor python is available for updating docker.env" >&2
    exit 127
  fi
  upsert_env_value() {
    local key="$1"
    local value="$2"
    if grep -q "^${key}=" "$docker_env"; then
      "$remote_python" - "$docker_env" "$key" "$value" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
key = sys.argv[2]
value = sys.argv[3]
lines = path.read_text(encoding="utf-8").splitlines()
updated = False
out = []
for line in lines:
    if line.startswith(f"{key}="):
        if not updated:
            out.append(f"{key}={value}")
            updated = True
        continue
    out.append(line)
if not updated:
    out.append(f"{key}={value}")
import os, tempfile
fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".release-env-")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(out).rstrip() + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
finally:
    Path(tmp).unlink(missing_ok=True)
PY
    else
      printf '\n%s=%s\n' "$key" "$value" >> "$docker_env"
    fi
  }
  # This is the only deployment-time browser cache invalidation marker.
  # The application sends Clear-Site-Data: "cache" once per browser/release.
  # Never add "storage" or "cookies" here: exam answers use localStorage and
  # submission drafts/files also live in protected database/data volumes.
  upsert_env_value LANSHARE_RELEASE_ID "$cache_release_id"
  echo "CACHE_RELEASE_ID=$cache_release_id"


fi

source "$remote_path/deployment/dsh/deploy_integration.sh"
dsh_preflight "$remote_path" "$quiesce_for_migration"

echo "Checking Docker Compose configuration"
"${compose_cmd[@]}" config --quiet
preserve_game_postgres=False
if [ "$minigames_enabled" = "True" ] && [ "$quiesce_for_migration" = "True" ]; then
  preserve_game_postgres=True
  minigames_previous_postgres="$(minigames_postgres_id)"
  # Test the actual new vhost, TLS mounts and includes while the old service still runs.
  "${compose_cmd[@]}" run --rm --no-deps -T nginx nginx -t
fi

# All app-side services (app, ai, mailer, blog-crawler, scheduler, agent-worker)
# share ONE image (lanshare-app:latest). Build it a single time, then bring the
# stack up without --build so compose reuses that freshly-built image for every
# service instead of rebuilding the same image six times. This is the main
# deploy-time and peak-memory win on the small host.
echo "Building application image once (shared by all app services)"
bash deployment/docker/build_app.sh "${compose_cmd[@]}"
# Inspect the built runtime before stopping writers, without attaching classroom credentials or volumes.
release_image="$("${compose_cmd[@]}" config --format json app | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["app"]["image"])')"
docker run --rm --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --entrypoint python "$release_image" /app/deployment/docker/verify_release_game_samples.py --directory /app "$sample_manifest"
# Preserve old immutable chunks before any application cutover. The portable
# implementation and failure gate live in the tracked deployment helper.
bash deployment/docker/seed_previous_static_assets.sh "${compose_cmd[@]}"
run_quiesced_migration() {
  ops stopping "$cache_release_id" --writers "${writer_services[@]}" || return $?
  echo "Stopping all application writers; PostgreSQL remains running"
  "${compose_cmd[@]}" stop --timeout 120 "${writer_services[@]}" || return $?
  for service in "${writer_services[@]}"; do
    if "${compose_cmd[@]}" ps --status running -q "$service" | grep -q .; then
      echo "Writer still running after stop: $service" >&2
      return 1
    fi
  done
  local db_user db_name db_backup
  db_user="$(awk -F= '$1 == "POSTGRES_USER" {print $2; exit}' "$remote_path/docker.env" | tr -d ' "\r')"
  db_name="$(awk -F= '$1 == "POSTGRES_DB" {print $2; exit}' "$remote_path/docker.env" | tr -d ' "\r')"
  db_user="${db_user:-lanshare}"
  db_name="${db_name:-lanshare}"
  db_backup="$backup_dir/db-cutover-$ts.sql.gz"
  echo "Taking mandatory PostgreSQL backup after all application writers stopped"
  "${compose_cmd[@]}" exec -T postgres pg_dump -U "$db_user" -d "$db_name" --no-owner --no-privileges --lock-wait-timeout=5s | gzip -c > "$db_backup.partial" || return $?
  gzip -t "$db_backup.partial" || return $?
  mv "$db_backup.partial" "$db_backup" || return $?
  chmod 600 "$db_backup"
  echo "CUTOVER_DB_BACKUP=$db_backup"
  ops seal "$cache_release_id" || return $?
  echo "Running schema initialization once with the newly built application image"
  "${compose_cmd[@]}" run --rm --no-deps -T app python - <<'PYMIGRATION' || return $?
import contextlib
import io
import json
logs = io.StringIO()
with contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
    from classroom_app.db.schema import init_database
    result = init_database()
skipped = sum(" step skipped:" in line or " schema step skipped:" in line for line in logs.getvalue().splitlines())
required = result.get("required_table_count", 0)
summary = {"required_table_count": required, "present_required_table_count": result.get("present_required_table_count"),
           "index_failed": result.get("performance_indexes", {}).get("failed", 0), "skipped_step_count": skipped}
print("SCHEMA_MIGRATION=" + json.dumps(summary, sort_keys=True))
if required <= 0 or summary["present_required_table_count"] != required or summary["index_failed"] or skipped:
    raise SystemExit("Schema initialization did not complete; writers must remain stopped.")
PYMIGRATION
  if [ "${minigames_enabled:-False}" = "True" ]; then
    "${compose_cmd[@]}" run --rm --no-deps -T app python tools/db/migrate_minigames.py --apply || return $?
  fi
}
if [ "$quiesce_for_migration" = "True" ]; then
  run_quiesced_migration
fi
dsh_activate "$remote_path"
echo "Starting Docker Compose in the background"
if [ "$preserve_game_postgres" = "True" ]; then
  minigames_start_classroom
else
  "${compose_cmd[@]}" up -d --no-build --pull never
  if [ "$material_export_worker_enabled" = "True" ]; then
    "${compose_cmd[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 material-export-worker
  fi
fi
echo "Restarting nginx to refresh upstream service addresses"
"${compose_cmd[@]}" restart nginx
"${compose_cmd[@]}" ps

if [ "$skip_health_check" != "True" ]; then
  echo "Checking health endpoints"
  public_headers="/tmp/lanshare-health-headers-$$.txt"
  curl -fsS --retry 6 --retry-delay 1 --retry-connrefused --max-time 10 -D "$public_headers" http://127.0.0.1/api/internal/health
  echo
  public_release="$(awk 'tolower($1) == "x-lanshare-release:" {gsub(/\r/, "", $2); print $2; exit}' "$public_headers")"
  rm -f "$public_headers"
  if [ "$public_release" != "$cache_release_id" ]; then
    echo "Public cache release mismatch: expected $cache_release_id, got ${public_release:-missing}" >&2
    exit 1
  fi
  echo "PUBLIC_CACHE_RELEASE_VERIFIED=$public_release"
  "${compose_cmd[@]}" exec -T -e "EXPECTED_CACHE_RELEASE=$cache_release_id" -e "EXPECT_MATERIAL_EXPORT_WORKER=$material_export_worker_enabled" app python - <<'PY'
import json
import os
import urllib.request

expected = os.environ["EXPECTED_CACHE_RELEASE"]
response = urllib.request.urlopen("http://127.0.0.1:8000/api/internal/health", timeout=8)
actual = response.headers.get("X-LanShare-Release", "")
payload = json.loads(response.read().decode())
if actual != expected or payload.get("release_id") != expected:
    raise SystemExit(
        f"cache release mismatch: expected={expected}, header={actual}, "
        f"health={payload.get('release_id')}"
    )
expected_consumer = "external" if os.environ["EXPECT_MATERIAL_EXPORT_WORKER"] == "True" else "embedded"
if payload.get("material_export_consumer", "embedded") != expected_consumer:
    raise SystemExit(f"Material export consumer mismatch: expected {expected_consumer}")
print(json.dumps(payload, ensure_ascii=False))
print(f"CACHE_RELEASE_VERIFIED={actual}")
PY
  if [ "$material_export_worker_enabled" = "True" ]; then
    "${compose_cmd[@]}" exec -T material-export-worker python -m classroom_app.material_export_worker --check
    echo "MATERIAL_EXPORT_WORKER_VERIFIED=healthy"
  fi
  "${compose_cmd[@]}" exec -T ai python - <<'PY'
import urllib.request
print(urllib.request.urlopen("http://127.0.0.1:8001/api/internal/health", timeout=8).read().decode())
PY
  if "${compose_cmd[@]}" logs --tail=120 app ai mailer | grep -Ei 'traceback|exception|critical|failed|error'; then
    echo "WARNING: recent logs contain error-like lines; inspect the output above." >&2
  else
    echo "NO_RECENT_ERROR_LOGS"
  fi
else
  echo "Health checks skipped by flag."
fi

if [ "$preserve_game_postgres" = "True" ]; then
  echo "Classroom services restarted; starting the independent game services"
  "${compose_cmd[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 180 game-api game-content || {
    echo "GAME_START_FAILED: classroom services have restarted; inspect game services before marking the release complete." >&2
    exit 1
  }
  minigames_check_postgres
fi
if [ "$minigames_enabled" = "True" ] && [ "$skip_health_check" != "True" ]; then
  minigames_verify_running || {
    echo "GAME_POSTFLIGHT_FAILED: inspect game routing and mounts; classroom services have restarted." >&2
    exit 1
  }
fi

dsh_verify_and_retire "$remote_path"
if [ "$managed" = True ]; then
  ops success "$cache_release_id"
  started=False
fi

if [ -d "$remote_path/data" ]; then
  echo "DATA_DIR_SIZE=$(du -sh "$remote_path/data" | cut -f1)"
fi

# Reclaim Docker build cache and dangling images so repeated --build deploys
# do not fill the small disk. Keep a little cache for faster rebuilds. On the
# 2c/4GB/70GB host the build cache had grown to ~19GB before this was added.
# Tagged dependency images retain Python/LibreOffice/npm dependencies independently
# of build cache. Keep only 2 GB of disposable application build cache.
echo "Reclaiming Docker build cache and dangling images"
flock -w 1200 /tmp/lanshare-dependency-build.lock docker builder prune -a -f --keep-storage=2GB >/dev/null 2>&1 || true
docker image prune -f >/dev/null 2>&1 || true

# Only retire exact registered image tags after the matching recovery point retires.
if [ "$managed" = True ]; then
  exec 8>&-
  systemctl start --no-block lanshare-backup@maintain.service || echo "Maintenance queued for retry" >&2
fi
if command -v df >/dev/null 2>&1; then
  echo "ROOT_DISK_USAGE=$(df -h / | awk 'NR==2{print $5" used, "$4" free"}')"
fi

rm -f "$archive" "$list" "$0"
echo "DEPLOY_DONE"
'@

    $remoteScript = $remoteScript.Replace("__ARCHIVE_SHA__", $archiveHash).Replace("__PUBLIC_GAME_MANIFEST__", $publicGameManifest).Replace("__PUBLIC_GAME_VERIFIER__", [IO.File]::ReadAllText($sampleVerifier))
    Write-Utf8NoBomFile -Path $remoteScriptPath -Content ($remoteScript.Replace("`r`n", "`n"))

    $sshBaseArgs = @()
    if (-not [string]::IsNullOrWhiteSpace($SshKey)) {
        $sshBaseArgs += @("-i", $SshKey)
    }
    $sshBaseArgs += @(
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=20",
        "-o", "TCPKeepAlive=yes",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=120"
    )

    if ($QuiesceForMigration) {
        if ($SkipHealthCheck) { throw "Protected releases require health verification." }
        & ssh @sshBaseArgs $remote /usr/local/sbin/lanshare-ops preflight --bytes $archiveInfo.Length
        if ($LASTEXITCODE -ne 0) { throw "Host capacity or backup gate refused this release." }
    }
    Write-Step "Uploading archive and remote script"
    & scp @sshBaseArgs $archivePath "${remote}:$remoteArchivePath"
    if ($LASTEXITCODE -ne 0) {
        throw "scp failed while uploading archive."
    }
    & scp @sshBaseArgs $remoteScriptPath "${remote}:$remoteScriptUploadPath"
    if ($LASTEXITCODE -ne 0) {
        throw "scp failed while uploading remote script."
    }

    Write-Step "Running remote deployment"
    $skipDb = if ($SkipDatabaseBackup) { "True" } else { "False" }
    $skipHealth = if ($SkipHealthCheck) { "True" } else { "False" }
    $quiesce = if ($QuiesceForMigration) { "True" } else { "False" }
    & ssh @sshBaseArgs $remote "bash" $remoteScriptUploadPath $RemotePath $remoteArchivePath $KeepBackups $BackupDir $skipDb $skipHealth $cacheReleaseId $quiesce
    if ($LASTEXITCODE -ne 0) {
        throw "Remote deployment failed with exit code $LASTEXITCODE."
    }

    Write-Step "Deployment finished"
} finally {
    if ($KeepLocalArtifacts) {
        Write-Host "Local review artifacts retained: $localWorkDir"
    } elseif (Test-Path -LiteralPath $localWorkDir) {
        $resolvedWorkDir = (Resolve-Path -LiteralPath $localWorkDir).Path
        $expectedTempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath()).TrimEnd("\", "/")
        if ((Split-Path -Parent $resolvedWorkDir) -ne $expectedTempRoot -or
            (Split-Path -Leaf $resolvedWorkDir) -ne "lanshare-deploy-$uploadId") {
            throw "Refusing cleanup outside the exact generated deployment directory."
        }
        Remove-Item -LiteralPath $localWorkDir -Recurse -Force
    }
}
