#!/bin/sh
# Check every signature and hash in this folder, then install without internet.
#   ./install.sh --key release.pub
#   ./install.sh --trusted-root root.json      for a bundle signed by the release pipeline
# Bring cosign and the key or root yourself. Taken from this folder, they would prove nothing.
set -eu
cd "$(dirname "$0")"

case "${1:-} ${2:-}" in
  "--key "?*) set -- --key "$2" --insecure-ignore-tlog=true ;;
  "--trusted-root "?*) set -- --trusted-root "$2" \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    --certificate-identity-regexp '^https://github\.com/Adeeshalytics/Time-Capsule/\.github/workflows/release\.yml@refs/tags/v' ;;
  *) sed -n '2,5s/^# *//p' "$0" >&2; exit 2 ;;
esac

cosign verify-blob --bundle checksums.txt.sigstore.json "$@" checksums.txt
sha256sum -c --quiet checksums.txt
for file in * .[!.]* ..?*; do
  [ -e "$file" ] || [ -L "$file" ] || continue
  case $file in checksums.txt | checksums.txt.sigstore.json) continue ;; esac
  cut -c67- checksums.txt | grep -qxF -- "$file" || { echo "$file is not in the signed list" >&2; exit 1; }
done
echo "Every signature and hash is right"
[ -z "${CHECK_ONLY:-}" ] || exit 0

images=/var/lib/rancher/k3s/agent/images manifests=/var/lib/rancher/k3s/server/manifests
charts=/var/lib/rancher/k3s/server/static/charts
mkdir -p "$images" "$manifests" "$charts"
cp k3s-airgap-images-*.tar.zst "$images/"
gzip -dc images.tar.gz > "$images/time-capsule.tar"
cp time-capsule-*.tgz "$charts/time-capsule.tgz"

image=$(cat image.txt)
cat > "$manifests/time-capsule.yaml" <<YAML
apiVersion: helm.cattle.io/v1
kind: HelmChart
metadata:
  name: capsule
  namespace: kube-system
spec:
  chart: https://%{KUBERNETES_API}%/static/charts/time-capsule.tgz
  targetNamespace: capsule
  createNamespace: true
  valuesContent: |-
    image: {repository: "${image%:*}", tag: "${image##*:}", digest: "", pullPolicy: Never}
    demo: {enabled: true}
    api: {autoscaling: {min: 1, max: 2}}
YAML

install -m 755 k3s /usr/local/bin/k3s
[ -z "${SKIP_SERVICE:-}" ] || exit 0
INSTALL_K3S_SKIP_DOWNLOAD=true sh k3s-install.sh --disable traefik
