set -euo pipefail
umask 077
cd __WORK__
echo "__SHA__  ops.tgz" | sha256sum -c -
install -d -m 700 /opt/lanshare-ops
test "$(realpath /opt/lanshare-ops)" = /opt/lanshare-ops
dest=/opt/lanshare-ops/__SHA__
mkdir payload
tar --no-same-permissions -xzf ops.tgz -C payload
for name in __FILES__; do chmod 0600 -- "payload/$name"; done
if [ -e "$dest" ]; then
  test ! -L "$dest"
  diff -qr payload "$dest"
else
  mv -T payload "$dest"
fi
bash "$dest/install.sh" </dev/null
if test -d payload; then
  for name in __FILES__; do rm -f -- "payload/$name"; done
  rmdir payload
fi
rm -f -- ops.tgz
cd /
rmdir __WORK__
