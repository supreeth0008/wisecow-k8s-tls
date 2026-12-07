#!/usr/bin/env bash
# CI smoke test for the built wisecow image.
#
# Starts the container, waits for it to answer, and asserts that the response is
# the cowsay HTML page. Every failure path prints the container state, its logs
# and an in-container probe so the reason is visible in the job log.
#
#   bash hack/smoke-test.sh local/wisecow:smoke [port]
set -uo pipefail

image="${1:?usage: smoke-test.sh IMAGE [PORT]}"
port="${2:-4499}"
name="wisecow-smoke"

docker image inspect "${image}" --format 'image size: {{.Size}} bytes'

echo "== tools available inside the image =="
docker run --rm --entrypoint /bin/bash "${image}" -c '
  echo "PATH=$PATH"
  for tool in cowsay fortune nc bash curl; do
    printf "%-8s " "$tool"
    command -v "$tool" || echo MISSING
  done
' 2>&1 || true

docker rm -f "${name}" >/dev/null 2>&1 || true
docker run -d --name "${name}" -p "${port}:${port}" "${image}"

body=""
for attempt in $(seq 1 40); do
  status="$(docker inspect -f '{{.State.Status}}' "${name}" 2>/dev/null || echo gone)"
  if [ "${status}" != "running" ]; then
    echo "container left the running state on attempt ${attempt}: ${status}"
    break
  fi
  if body="$(curl -fsS --max-time 3 "http://127.0.0.1:${port}/" 2>/tmp/curl-error.txt)"; then
    echo "container answered on attempt ${attempt}"
    break
  fi
  sleep 1
done

echo "== container state =="
docker inspect -f 'status={{.State.Status}} exit_code={{.State.ExitCode}} started={{.State.StartedAt}}' "${name}" 2>&1 || true
echo "== published ports =="
docker port "${name}" 2>&1 || true
echo "== last host curl error =="
cat /tmp/curl-error.txt 2>/dev/null || true
echo "== container logs =="
docker logs "${name}" 2>&1 || true
echo "== request from inside the container =="
docker exec "${name}" curl -sS -o /dev/null -w 'internal_http_code=%{http_code}\n' --max-time 5 "http://127.0.0.1:${port}/" 2>&1 || true
echo "== response seen from the host =="
printf '%s\n' "${body}"

if [ -z "${body}" ] || ! printf '%s' "${body}" | grep -q '<pre>'; then
  summary="$(
    {
      docker inspect -f 'status={{.State.Status}} exit={{.State.ExitCode}}' "${name}"
      docker logs "${name}"
      docker run --rm --entrypoint /bin/bash "${image}" -c 'echo PATH=$PATH; command -v cowsay fortune nc'
    } 2>&1 | tr '\n' '|' | cut -c1-900
  )"
  echo "::error::smoke test failed - the container did not serve the wisecow page: ${summary}"
  docker rm -f "${name}" >/dev/null 2>&1 || true
  exit 1
fi

echo "smoke test passed: container serves the wisecow page on port ${port}"
docker rm -f "${name}" >/dev/null
