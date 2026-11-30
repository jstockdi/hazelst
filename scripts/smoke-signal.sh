#!/usr/bin/env bash
# Smoke test the Signal sidecar, unlinked, beside hazelst under the production
# constraints: read-only rootfs, own uid and volume, private network, no ports.
# Nothing is linked and nothing is sent.
# Usage: scripts/smoke-signal.sh <signal-image> <hazelst-image>
# SMOKE_SKIP_NATIVE=1 skips running signal-cli itself (it needs x86-64-v3, which
# emulation on an Apple-silicon Mac does not provide).
set -euo pipefail

usage="usage: scripts/smoke-signal.sh <signal-image> <hazelst-image>"
signal_image="${1:?$usage}"
hazelst_image="${2:?$usage}"
id="hazelst-signal-smoke-$$"
sidecar="$id-sidecar"
app="$id-app"

cleanup() {
  local code=$?
  if [ "$code" -ne 0 ]; then
    echo "smoke-signal: failed; sidecar logs:" >&2
    docker logs "$sidecar" >&2 || true
  fi
  docker rm -f "$sidecar" "$app" >/dev/null 2>&1 || true
  docker volume rm "$id-store" >/dev/null 2>&1 || true
  docker network rm "$id" >/dev/null 2>&1 || true
}
trap cleanup EXIT

limits=(--platform linux/amd64 --read-only --cap-drop ALL
  --security-opt no-new-privileges:true --cpus 1 --memory 512m)

docker network create --internal "$id" >/dev/null
docker volume create "$id-store" >/dev/null
docker run -d --name "$sidecar" --network "$id" --network-alias hazelst-signal \
  "${limits[@]}" --memory 1g --tmpfs /tmp:exec,mode=1777,size=512m -v "$id-store:/store" "$signal_image" >/dev/null

health=""
for _ in $(seq 1 60); do
  health="$(docker exec "$sidecar" python /app/shim.py status 2>/dev/null || true)"
  case "$health" in *'"linked"'*) break ;; esac
  sleep 1
done
echo "health: $health"
test "$health" = '{"status": "ok", "linked": false, "state": "not linked", "group": "unknown"}'
docker exec "$sidecar" python /app/shim.py healthcheck >/dev/null

test "$(docker exec "$sidecar" id -u)" = 65533
test "$(docker exec "$sidecar" stat -c '%a %u' /store)" = "700 65533"
test -z "$(docker port "$sidecar")"
test "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$sidecar")" = true
echo "sidecar: uid 65533, store 0700, rootfs read-only, no ports"

test "$(docker exec "$sidecar" stat -c '%a %u' /store/avatars)" = "500 65533"
if docker exec "$sidecar" sh -c ': > /store/avatars/group-smoke' 2>/dev/null; then
  echo "a picture can be stored" >&2
  exit 1
fi
docker exec "$sidecar" sh -c 'chmod 700 /store/avatars && : > /store/avatars/group-smoke'
for _ in $(seq 1 15); do
  left="$(docker exec "$sidecar" ls -A /store/avatars)"
  if [ -z "$left" ]; then break; fi
  sleep 1
done
test -z "$left"
test "$(docker exec "$sidecar" stat -c '%a' /store/avatars)" = 500
echo "avatars: cleared, unwritable"

if [ "${SMOKE_SKIP_NATIVE:-}" != 1 ]; then
  docker exec "$sidecar" signal-cli --version
  # Loads libsignal from /tmp and opens the (empty) store.
  docker exec "$sidecar" signal-cli --config /store listAccounts
  echo "signal-cli: runs"
fi

docker exec "$sidecar" sh -c 'umask 077; echo smoke-marker > /store/smoke-marker'
test "$(docker exec "$sidecar" stat -c '%a' /store/smoke-marker)" = 600

docker run -d --name "$app" --network "$id" "${limits[@]}" --user 65532:65532 \
  --tmpfs /tmp --tmpfs /data:uid=65532,gid=65532,mode=0750 "$hazelst_image" >/dev/null
docker exec -i "$app" python - <<'PY'
import json, os, socket, urllib.error, urllib.request

BASE = "http://hazelst-signal:8081"


def call(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(BASE + path, data=data, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


text = "smoke-text\n\nhttps://hazelst.thmxtp.com"
assert call("/health")[1]["linked"] is False
assert call("/post", {"text": text}) == (503, {"outcome": "not_sent", "reason": "not_linked"})
for extra in ({"recipient": "x"}, {"groupId": "x"}, {"attachment": ["/store/smoke-marker"]},
              {"account": "x"}, {"preview": {"url": "https://example.com", "title": "x"}}):
    status, answer = call("/post", {"text": text, **extra})
    assert (status, answer["outcome"]) == (400, "rejected"), (extra, status, answer)
assert call("/note-to-self", {})[0] == 404
try:
    socket.create_connection(("hazelst-signal", 8082), 5)
    raise SystemExit("the loopback admin port is reachable from hazelst")
except OSError:
    pass
assert not os.path.exists("/store")
print("shim: not linked, extra fields rejected, admin port closed, no store in hazelst")
PY
docker inspect -f '{{range .Mounts}}{{.Name}}{{end}}' "$app" | grep -q "$id-store" && exit 1
# Even mounted by mistake, hazelst's uid cannot read it.
if docker run --rm --platform linux/amd64 -v "$id-store:/store:ro" --user 65532:65532 \
  --cap-drop ALL --entrypoint cat "$hazelst_image" /store/smoke-marker >/dev/null 2>&1; then
  echo "hazelst's uid can read the store" >&2
  exit 1
fi
echo "store: unreadable by hazelst's uid"
if docker logs "$sidecar" 2>&1 | grep -q smoke-text; then
  echo "the sidecar logged message text" >&2
  exit 1
fi
docker stop -t 10 "$sidecar" >/dev/null
test "$(docker inspect -f '{{.State.ExitCode}}' "$sidecar")" = 0
echo "smoke-signal: ok"
