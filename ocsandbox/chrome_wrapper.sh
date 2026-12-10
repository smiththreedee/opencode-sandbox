#!/bin/sh
# Starts the real Chrome or Chromium with settings that suit the sandbox.
# It is copied under several names (google-chrome, chromium, ...) and put
# first in PATH, so typing the usual name runs this.
#
#   --no-sandbox     Chrome's own sandbox cannot start inside bubblewrap. The
#                    sandbox around it is the protection.
#   --disable-gpu    there is no GPU in the sandbox
#   --proxy-server   the same mitmproxy as everything else
#   the CA           trusted through certutil, or if that is missing, by the
#                    fingerprint of its public key

name=${0##*/}
PATH=${PATH#/run/oc-bin:}
real=$(command -v "$name") || { echo "$name: not installed" >&2; exit 127; }
[ "$real" = "$0" ] && { echo "$name: only the sandbox wrapper was found" >&2; exit 127; }

ca=/run/oc-ca.pem
db="$HOME/.pki/nssdb"
extra=
if command -v certutil >/dev/null 2>&1; then
    mkdir -p "$db"
    [ -f "$db/cert9.db" ] || certutil -d "sql:$db" -N --empty-password
    certutil -d "sql:$db" -D -n oc-sandbox-ca 2>/dev/null
    certutil -d "sql:$db" -A -t "C,," -n oc-sandbox-ca -i "$ca"
elif command -v openssl >/dev/null 2>&1; then
    hash=$(openssl x509 -in "$ca" -pubkey -noout \
        | openssl pkey -pubin -outform der \
        | openssl dgst -sha256 -binary | base64)
    extra="--ignore-certificate-errors-spki-list=$hash"
else
    echo "$name: no certutil or openssl, https pages will show certificate errors" >&2
fi

# $extra is one word without spaces
exec "$real" --no-sandbox --disable-gpu --no-first-run --no-default-browser-check \
    --password-store=basic ${http_proxy:+--proxy-server="$http_proxy"} $extra "$@"
