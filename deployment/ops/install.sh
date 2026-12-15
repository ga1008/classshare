#!/bin/bash
# Runs from the verified release, before publishing the CLI.
set -Eeuo pipefail
umask 077
cd "$(dirname "$0")"
[[ "$(id -u)" == 0 && "$(pwd -P)" =~ ^/opt/lanshare-ops/[a-f0-9]{64}$ ]]
here="$(pwd -P)"
python3 -EsB selftest.py
root=/var/backups/lanshare-managed
python3 -EsB -c 'from catalog import private, ROOT; private(ROOT)'
exec 8>>"$root/operation.lock"
flock -n 8 || { echo 'Backup or release in progress.' >&2; exit 75; }
ionice -c3 nice -n 15 python3 -EsB manager.py init --inherited
command -v systemd-analyze >/dev/null
units=(lanshare-backup@.service lanshare-monitor.timer lanshare-daily.timer lanshare-maintain.timer)
systemd-analyze verify "${units[@]}"
old=''
if [[ -L /opt/lanshare-ops/current ]]; then old=$(readlink -e /opt/lanshare-ops/current); fi
if [[ -n "$old" && ! "$old" =~ ^/opt/lanshare-ops/[a-f0-9]{64}$ ]];then exit 1;fi
deploy() {
    local src="$1" unit
    for unit in "${units[@]}"; do
        install -m 0644 "$src/$unit" "/etc/systemd/system/$unit.new"
        mv -Tf "/etc/systemd/system/$unit.new" "/etc/systemd/system/$unit"
    done
    install -m 0755 "$src/lanshare-ops" /usr/local/sbin/lanshare-ops.new
    mv -Tf /usr/local/sbin/lanshare-ops.new /usr/local/sbin/lanshare-ops
    install -m 0755 "$src/motd" /etc/update-motd.d/96-lanshare-disk.new
    mv -Tf /etc/update-motd.d/96-lanshare-disk.new /etc/update-motd.d/96-lanshare-disk
    ln -s "$src" /opt/lanshare-ops/.next-$$
    mv -Tf /opt/lanshare-ops/.next-$$ /opt/lanshare-ops/current
    systemctl daemon-reload
}
revert() {
    rc=$?
    trap - ERR
    if [[ -n "$old" ]]; then
        deploy "$old"
        systemctl restart lanshare-{monitor,daily,maintain}.timer
    else
        systemctl disable --now lanshare-{monitor,daily,maintain}.timer || true
    fi
    exit "$rc"
}
trap revert ERR
deploy "$here"
lanshare-ops list --inherited >/dev/null
lanshare-ops monitor
systemctl enable --now lanshare-{monitor,daily,maintain}.timer
systemctl restart lanshare-{monitor,daily,maintain}.timer
systemctl is-active lanshare-{monitor,daily,maintain}.timer
echo "OPS_INSTALLED=$here"
