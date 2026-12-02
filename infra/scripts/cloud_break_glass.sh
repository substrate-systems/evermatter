#!/usr/bin/env bash
# Evermatter Cloud break-glass mint. Run on the K3s server, as root, from a checkout of
# the reviewed release. docs/runbooks/cloud-operator-access.md says when to open one.
#
#   cloud_break_glass.sh mint CELL_ID NAMESPACE...
#     Mint an identity for one cell that lives for one hour, and bind it to the one-cell
#     role in each NAMESPACE: the cell's own namespace or one of its scratch namespaces.
#     Name only the namespaces the task needs. Print the directory that holds the
#     kubeconfig. Progress goes to standard error.
#   cloud_break_glass.sh bind DIRECTORY NAMESPACE
#     Bind the opening in DIRECTORY to one more namespace, such as a scratch namespace
#     created after the mint.
#
# The identity can exec into the pods of the namespaces it is bound in, and nothing else.
# Every other call, reads, writes and logs alike, runs as the admin kubeconfig in the
# same node session. The cluster ends the opening: its bindings carry a TTL, and the reaper
# deletes the pods of a namespace whose last binding has lapsed. cloud_restore.sh sources
# this file and calls break_glass_mint and break_glass_bind.

# The certificate's lifetime that every opening asks for, and the cluster's signing cap.
BREAK_GLASS_CERT_SECONDS=3600
: "${K3S:=k3s}"
: "${ADMIN_KUBECONFIG:=/etc/rancher/k3s/k3s.yaml}"

_break_glass_admin() { "$K3S" kubectl --kubeconfig "$ADMIN_KUBECONFIG" "$@"; }

# The group, role, TTL label, name prefix and TTL bound, from the ConfigMap that the platform
# chart renders from its breakGlass values (operator-access.yaml). The admission policy checks
# a binding against the same values.
_break_glass_settings() {
  local settings
  settings=$(_break_glass_admin -n exomem-platform get configmap exomem-break-glass -o \
    jsonpath='{.data.group} {.data.role} {.data.ttlLabel} {.data.commonNamePrefix} {.data.maxTtlSeconds}') \
    || { echo '!! cannot read the ConfigMap exomem-break-glass in exomem-platform; install the platform chart' >&2; return 1; }
  read -r BREAK_GLASS_GROUP BREAK_GLASS_ROLE BREAK_GLASS_TTL_LABEL BREAK_GLASS_NAME_PREFIX BREAK_GLASS_MAX_TTL_SECONDS \
    <<< "$settings"
  [[ "${BREAK_GLASS_MAX_TTL_SECONDS:-}" =~ ^[1-9][0-9]*$ ]] \
    || { echo "!! the ConfigMap exomem-break-glass is incomplete: '$settings'" >&2; return 1; }
}

# _break_glass_lapse NOT_AFTER: when the opening's bindings lapse, in epoch seconds: the bound
# after its certificate began, and never more than the bound from now. With the default bound
# of 55 minutes, the reaper's period and a pod's termination grace fit in the hour's last five.
_break_glass_lapse() {
  local now lapse=$(($1 - BREAK_GLASS_CERT_SECONDS + BREAK_GLASS_MAX_TTL_SECONDS))
  now=$(date -u +%s)
  [ "$lapse" -le $((now + BREAK_GLASS_MAX_TTL_SECONDS)) ] || lapse=$((now + BREAK_GLASS_MAX_TTL_SECONDS))
  printf '%s' "$lapse"
}

# _break_glass_bind USER OPENING NAMESPACE NOT_AFTER: one RoleBinding, which admission accepts
# only for a user named after the namespace's cell.
_break_glass_bind() {
  local lapse ttl
  lapse=$(_break_glass_lapse "$4") || return 1
  ttl=$((lapse - $(date -u +%s)))
  [ "$ttl" -ge 60 ] || { echo '!! the opening lapses within a minute; mint a new one' >&2; return 1; }
  _break_glass_admin create -f - >/dev/null <<BINDING || return 1
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: break-glass-${2}
  namespace: ${3}
  labels:
    ${BREAK_GLASS_TTL_LABEL}: ${ttl}s
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: ${BREAK_GLASS_ROLE}
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: User
    name: ${1}
BINDING
}

_break_glass_field() { sed -n "s/^$2=//p" "$1/opening"; }

# break_glass_bind DIRECTORY NAMESPACE
break_glass_bind() {
  local dir=$1 user opening not_after
  [ "$#" -eq 2 ] || { echo 'usage: bind DIRECTORY NAMESPACE' >&2; return 1; }
  [ -s "$dir/opening" ] || { echo "!! $dir holds no opening" >&2; return 1; }
  user=$(_break_glass_field "$dir" user) opening=$(_break_glass_field "$dir" opening)
  not_after=$(_break_glass_field "$dir" not_after)
  _break_glass_settings || return 1
  _break_glass_bind "$user" "$opening" "$2" "$not_after"
}

_break_glass_mint() {
  local dir=$1 cell=$2 opening user csr cert enddate not_after lapse server whoami namespace kc="$1/kubeconfig"
  shift 2
  [[ "$cell" =~ ^[a-z2-7]{16}$ ]] || { echo '!! CELL_ID is not a cell ID' >&2; return 1; }
  [ "$#" -gt 0 ] || { echo '!! name at least one namespace' >&2; return 1; }
  _break_glass_settings || return 1
  opening=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n') || return 1
  user="$BREAK_GLASS_NAME_PREFIX:$cell:$opening"
  csr="$BREAK_GLASS_NAME_PREFIX-$opening"
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/key.pem" 2>/dev/null || return 1
  openssl req -new -key "$dir/key.pem" -subj "/O=$BREAK_GLASS_GROUP/CN=$user" -out "$dir/csr.pem" || return 1
  _break_glass_admin apply -f - >/dev/null <<CSR || return 1
apiVersion: certificates.k8s.io/v1
kind: CertificateSigningRequest
metadata:
  name: ${csr}
spec:
  request: $(base64 -w0 < "$dir/csr.pem")
  signerName: kubernetes.io/kube-apiserver-client
  expirationSeconds: ${BREAK_GLASS_CERT_SECONDS}
  usages: [digital signature, client auth]
CSR
  _break_glass_admin certificate approve "$csr" >/dev/null || return 1
  cert=""
  for _ in $(seq 30); do
    cert=$(_break_glass_admin get csr "$csr" -o jsonpath='{.status.certificate}') && [ -n "$cert" ] && break
    sleep 1
  done
  [ -n "$cert" ] || return 1
  printf '%s' "$cert" | base64 -d > "$dir/cert.pem" || return 1
  # The signer must have honoured expirationSeconds: at most an hour from now (a minute's
  # slack for clock granularity), never its default year.
  enddate=$(openssl x509 -in "$dir/cert.pem" -noout -enddate | cut -d= -f2) || return 1
  echo "notAfter=$enddate"
  not_after=$(date -u -d "$enddate" +%s) || return 1
  [ "$not_after" -le $(($(date -u +%s) + BREAK_GLASS_CERT_SECONDS + 60)) ] \
    || { echo '!! the signer gave more than an hour' >&2; return 1; }
  _break_glass_admin config view --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' \
    | base64 -d > "$dir/ca.pem" || return 1
  server=$(_break_glass_admin config view --raw -o jsonpath='{.clusters[0].cluster.server}') || return 1
  "$K3S" kubectl --kubeconfig "$kc" config set-cluster exomem --server="$server" \
    --certificate-authority="$dir/ca.pem" --embed-certs=true >/dev/null || return 1
  "$K3S" kubectl --kubeconfig "$kc" config set-credentials "$BREAK_GLASS_NAME_PREFIX" \
    --client-certificate="$dir/cert.pem" --client-key="$dir/key.pem" --embed-certs=true >/dev/null || return 1
  "$K3S" kubectl --kubeconfig "$kc" config set-context break-glass --cluster=exomem \
    --user="$BREAK_GLASS_NAME_PREFIX" >/dev/null || return 1
  "$K3S" kubectl --kubeconfig "$kc" config use-context break-glass >/dev/null || return 1
  rm -f -- "$dir/key.pem" "$dir/csr.pem" "$dir/cert.pem" "$dir/ca.pem"
  printf 'user=%s\nopening=%s\ncsr=%s\nnot_after=%s\n' "$user" "$opening" "$csr" "$not_after" > "$dir/opening" || return 1
  whoami=$("$K3S" kubectl --kubeconfig "$kc" auth whoami) || return 1
  [[ "$whoami" == *"$user"* ]] || { echo '!! the new identity is not accepted' >&2; return 1; }
  # Every binding below lapses at this time or later.
  lapse=$(_break_glass_lapse "$not_after") || return 1
  for namespace in "$@"; do
    _break_glass_bind "$user" "$opening" "$namespace" "$not_after" || return 1
  done
  # shellcheck disable=SC2034 # the sourcing script reads it
  BREAK_GLASS_LAPSES_AT=$lapse
  echo "break-glass opening=$user csr=$csr namespaces=$* lapses=$(date -u -d "@$lapse" +%FT%TZ)"
}

# break_glass_mint DIRECTORY CELL_ID NAMESPACE...: DIRECTORY is a new private directory. A
# failed mint removes it, so no key outlives the failure. A success sets BREAK_GLASS_LAPSES_AT
# to the time its first binding lapses, in epoch seconds, and BREAK_GLASS_MAX_TTL_SECONDS to
# the deployment's bound.
break_glass_mint() {
  _break_glass_mint "$@" || { rm -rf -- "$1"; return 1; }
}

break_glass_cli() {
  local dir
  case "${1:-}" in
    mint)
      shift
      dir=$(mktemp -d "${BREAK_GLASS_TMP:-/dev/shm}/exomem-break-glass.XXXXXX") || return 1
      break_glass_mint "$dir" "$@" >&2 || return 1
      printf '%s\n' "$dir"
      ;;
    bind) shift && break_glass_bind "$@" ;;
    *) echo 'usage: cloud_break_glass.sh mint CELL_ID NAMESPACE... | bind DIRECTORY NAMESPACE' >&2; return 2 ;;
  esac
}

# Sourcing the file only defines the functions.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -euo pipefail
  umask 077
  break_glass_cli "$@"
fi
