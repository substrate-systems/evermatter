set -eu
cd "$W"
spec=openspec/changes/move-the-evermatter-core-to-rust/specs/core-command-cutover/spec.md
design=openspec/changes/move-the-evermatter-core-to-rust/design.md
contract() {
    awk '
        /^### Requirement: / { hosted = ($0 ~ /hosted cell|Hosted comparison|A cell counts|Hosted read/); body = 1; next }
        hosted && body && NF { if (length($0) > 500) bad++; found++; body = 0 }
        END { printf "%d hosted requirements, %d over limit\n", found, bad; exit !(found >= 6 && bad == 0) }
    ' "$1"
}
git show "HEAD^:$spec" > "$T/before.md"
if contract "$T/before.md"; then
    exit 1
fi
contract "$spec"
awk '/^### Hosted cell read qualification/{yes=1; next} /^## Risks/{yes=0} yes{words += NF} END{print words " design words"; exit !(words > 0 && words < 1500)}' "$design"
source infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@"$OPENSPEC_VERSION" --
