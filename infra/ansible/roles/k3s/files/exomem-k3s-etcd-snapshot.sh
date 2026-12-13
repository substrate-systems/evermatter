#!/bin/sh
# Managed by the k3s role (harden-k3s-credential-custody). Run as root on the
# K3s server for an on-demand etcd snapshot.
#
# `k3s etcd-snapshot` sends its own S3 credentials to the server, so the keys
# in the k3s unit's environment do not reach a shell invocation. Load the same
# root-only environment file here.
set -eu
set -a
# shellcheck source=/dev/null
. /etc/rancher/k3s/etcd-s3.env
set +a
exec /usr/local/bin/k3s etcd-snapshot "$@"
