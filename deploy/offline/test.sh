#!/bin/sh
# Pack a local build, install it on a machine with no internet, and play the whole demo there.
# Needs docker, helm and cosign. Usage: deploy/offline/test.sh IMAGE
set -eu
cd "$(dirname "$0")/../.."
image=$1 work=$(mktemp -d) name=capsule-offline-test
export COSIGN_PASSWORD=test COSIGN_YES=true

finish() {
  status=$?
  [ $status = 0 ] || {
    docker logs --tail 30 $name 2>&1 || true
    kube get pods --all-namespaces || true
    kube -n capsule get events --sort-by .lastTimestamp | tail -n 25 || true
    for pod in $(kube -n capsule get pods -o name); do
      kube -n capsule logs "$pod" --all-containers --tail 15 || true
    done
  }
  docker rm -fv $name > /dev/null 2>&1 || true
  docker network rm $name > /dev/null 2>&1 || true
  rm -rf "$work"
  exit $status
}
trap finish EXIT
kube() { docker exec $name k3s kubectl "$@"; }
say() { printf '\n== %s\n' "$*"; }

say "Pack and sign"
helm package deploy/helm/time-capsule --destination "$work" > /dev/null
IMAGE=$image CHART=$(ls "$work"/time-capsule-*.tgz) deploy/offline/bundle.sh "$(sed -n 's/^version: //p' deploy/helm/time-capsule/Chart.yaml)" "$work/bundle"
(cd "$work" && cosign generate-key-pair)
(cd "$work/bundle" && cosign sign-blob --key ../cosign.key --use-signing-config=false --tlog-upload=false --bundle checksums.txt.sigstore.json checksums.txt > /dev/null)

say "A changed or added file is refused"
check() { (cd "$work/bundle" && CHECK_ONLY=1 ./install.sh --key ../cosign.pub); }
check
echo x >> "$work/bundle/image.txt"
if check; then echo "A changed file was accepted" >&2; exit 1; fi
echo "$image" > "$work/bundle/image.txt"
for added in extra .extra ..extra; do
  touch "$work/bundle/$added"
  if check; then echo "An added file was accepted: $added" >&2; exit 1; fi
  rm "$work/bundle/$added"
done
check

say "Install where there is no internet"
docker network create --internal $name > /dev/null
# Kubernetes will not start without a default route, even one that leads nowhere.
docker run -d --name $name --network $name --privileged --tmpfs /run --tmpfs /var/run \
  -v "$work:/media:ro" -v "$(command -v cosign):/usr/local/bin/cosign:ro" -e SKIP_SERVICE=1 \
  --entrypoint sh rancher/k3s:v1.37.4-k3s1 -c '
    set -e
    ip route add default dev eth0
    cp -r /media/bundle /bundle
    /bundle/install.sh --key /media/cosign.pub
    exec /usr/local/bin/k3s server --disable traefik' > /dev/null
if docker exec $name wget -q -T 5 -O /dev/null https://1.1.1.1; then
  echo "This machine has internet, so the test proves nothing" >&2; exit 1
fi

say "Play the demo"
for _ in $(seq 100); do kube -n capsule get job/capsule-time-capsule-demo > /dev/null 2>&1 && break; sleep 3; done
kube -n capsule wait --for=condition=complete job/capsule-time-capsule-demo --timeout=10m
kube -n capsule logs job/capsule-time-capsule-demo | sed 's/#token=.*/#token=.../' | tee "$work/demo.txt"
grep -q "90 of 90 planted effects found, 0 missed, 0 wrongly flagged" "$work/demo.txt"
grep -q "Put back as it was: 0 problems" "$work/demo.txt"
kube -n capsule wait --for=condition=available deployment --all --timeout=3m

say "Pods reach only what they need"
probe='import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 5)'
outside=metrics-server.kube-system.svc.cluster.local
database=capsule-time-capsule-postgres.capsule.svc.cluster.local
kube run stranger --image "$image" --image-pull-policy Never --command -- sleep 600
kube wait --for=condition=ready pod/stranger --timeout=1m
kube -n kube-system wait --for=condition=available deployment/metrics-server --timeout=2m
api="kube -n capsule exec deploy/capsule-time-capsule-api -c api -- python -c"
$api "$probe" "$database" 5432
kube exec stranger -- python -c "$probe" "$outside" 443
if $api "$probe" "$outside" 443 2> /dev/null; then echo "A pod got out" >&2; exit 1; fi
if kube exec stranger -- python -c "$probe" "$database" 5432 2> /dev/null; then
  echo "A stranger reached the database" >&2; exit 1
fi
echo "The API reaches its database and nothing outside. A stranger cannot reach the database."
