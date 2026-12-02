#!/bin/sh
# Container entrypoint: make sure a certificate exists, then run the command.
set -eu

here="$(dirname "$0")"

# MINI_SFTP_CERT_NAMES is a space-separated list of names the certificate covers.
# shellcheck disable=SC2086
sh "$here/make_cert.sh" "$MINI_SFTP_CERT_DIR" $MINI_SFTP_CERT_NAMES

exec "$@"
