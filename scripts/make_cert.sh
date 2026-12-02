#!/bin/sh
# Create a self-signed TLS certificate and private key for mini-sftp.
#
# Usage: make_cert.sh <cert_dir> [name ...]
#   Each name becomes a subject alternative name: a dotted address such as
#   127.0.0.1 is an IP entry, anything else is a DNS entry.
#   The first name is also the certificate's common name.
#
# Existing files are never overwritten, so running it twice is harmless.
set -eu

if [ "$#" -lt 1 ]; then
    echo "usage: $0 <cert_dir> [name ...]" >&2
    exit 2
fi

cert_dir="$1"
shift
if [ "$#" -eq 0 ]; then
    set -- localhost 127.0.0.1
fi

if [ -f "$cert_dir/server.crt" ] && [ -f "$cert_dir/server.key" ]; then
    echo "Certificate already exists in $cert_dir"
    exit 0
fi

mkdir -p "$cert_dir"
san=""
for name in "$@"; do
    case "$name" in
        *[!0-9.]*) san="${san}DNS:${name}," ;;
        *) san="${san}IP:${name}," ;;
    esac
done
san="${san%,}"

umask 077
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
    -keyout "$cert_dir/server.key" -out "$cert_dir/server.crt" \
    -subj "/CN=$1" -addext "subjectAltName=$san" 2>/dev/null
chmod 600 "$cert_dir/server.key"
echo "Created certificate in $cert_dir (names: $*)"
