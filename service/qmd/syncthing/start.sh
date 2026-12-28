#!/bin/sh
set -eu
if [ "$(id -u)" = 0 ]; then
  chown 1000:1000 /var/syncthing /receive /ipc
  exec su-exec 1000:1000 sh "$0"
fi
umask 077
config="$STHOMEDIR/config.xml"
if [ ! -f "$config" ]; then
  head -c 48 /dev/urandom | base64 | syncthing generate --gui-user=qmd --gui-password=-
fi
# Keep the API on a shared Unix socket. Do not mount the device identity in QMD.
sed -i -E '
  /<gui /,/<\/gui>/s|<address>.*</address>|<address>/ipc/api.sock</address>|
  s|<listenAddress>.*</listenAddress>|<listenAddress>tcp://0.0.0.0:22000</listenAddress>|
  s#<(globalAnnounceEnabled|localAnnounceEnabled|relaysEnabled|natEnabled|crashReportingEnabled)>true#<\1>false#g
' "$config"
sed -n 's|.*<apikey>\(.*\)</apikey>.*|\1|p' "$config" > /ipc/api.key
test -s /ipc/api.key
for folder in codex-windows codex-mac vault; do
  mkdir -p "/receive/$folder"
  (cd "/receive/$folder" && sh /etc/qmd/markdown.sh > .stignore)
done
mkdir -p /receive/dotfiles
cp /etc/qmd/persona.stignore /receive/dotfiles/.stignore
exec syncthing serve --log-level=WARN --no-restart --no-browser --no-upgrade
