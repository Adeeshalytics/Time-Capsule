#!/bin/sh
# Pack everything a machine without internet needs into one folder.
#   deploy/offline/bundle.sh VERSION FOLDER [amd64|arm64]
# IMAGE and CHART replace the released image and chart, for testing a local build.
set -eu

version=$1 out=$2 arch=${3:-amd64}
here=$(cd "$(dirname "$0")" && pwd)
image=${IMAGE:-ghcr.io/adeeshalytics/time-capsule:$version}
chart=${CHART:-}
k3s=v1.37.4+k3s1

mkdir -p "$out"
out=$(cd "$out" && pwd)
[ -z "$(ls -A "$out")" ] || { echo "$out is not empty" >&2; exit 1; }

suffix=$([ "$arch" = amd64 ] || echo "-$arch")
from="https://github.com/k3s-io/k3s/releases/download/$k3s"
cd "$out"
curl -fsSL --retry 5 -o k3s "$from/k3s$suffix"
curl -fsSLO --retry 5 "$from/k3s-airgap-images-$arch.tar.zst"
curl -fsSL --retry 5 -o k3s.sums "$from/sha256sum-$arch.txt"
grep " k3s-airgap-images-$arch.tar.zst\$" k3s.sums | sha256sum -c -
[ "$(sha256sum < k3s)" = "$(sed -n "s/ k3s$suffix\$/ -/p" k3s.sums)" ]
rm k3s.sums
curl -fsSL --retry 5 -o k3s-install.sh "https://raw.githubusercontent.com/k3s-io/k3s/$k3s/install.sh"

if [ -n "$chart" ]; then
  cp "$chart" "time-capsule-$version.tgz"
else
  curl -fsSLO --retry 5 "https://github.com/Adeeshalytics/Time-Capsule/releases/download/v$version/time-capsule-$version.tgz"
fi

tar -xzOf "time-capsule-$version.tgz" time-capsule/values.yaml > values.yaml
set -- "$image" $(sed -n 's/^    image: //p' values.yaml)
rm values.yaml
for name in "$@"; do
  docker image inspect "$name" > /dev/null 2>&1 || docker pull --quiet --platform "linux/$arch" "$name"
done
docker save "$@" | gzip -1 > images.tar.gz
echo "$image" > image.txt

cp "$here/install.sh" .
chmod +x install.sh k3s
sha256sum -- * > checksums.txt
echo "Packed $(du -sh . | cut -f1) in $out. Sign checksums.txt before moving it."
