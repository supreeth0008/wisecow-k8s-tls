# wisecow on Kubernetes with TLS

Wisecow is a small bash web server: it pipes `fortune` through `cowsay` and serves
the result over a netcat listener on port 4499. I containerised it, deployed it to
Kubernetes, put HTTPS in front of it through an Ingress, and moved the build, the
push and the deployment into GitHub Actions. The repository also holds the two
operations scripts from the second part of the task.

## Repository layout

```
.
├── wisecow.sh                     upstream application script, unchanged
├── Dockerfile                     digest-pinned base, non-root, HEALTHCHECK
├── .dockerignore
├── k8s/
│   ├── namespace.yaml
│   ├── deployment.yaml            2 replicas, probes, limits, hardened pod
│   ├── service.yaml               ClusterIP, port 80 to container 4499
│   ├── ingress.yaml               TLS Ingress, cert-manager annotation
│   └── cert-manager/
│       └── selfsigned-issuer.yaml self-signed CA chain for clusters without DNS
├── hack/
│   ├── kind-config.yaml           kind cluster publishing 80/443
│   └── smoke-test.sh              container smoke test used by CI
├── scripts/
│   ├── analyze_logs.py            access-log analyzer
│   ├── health_checker.py          HTTP(S) uptime checker
│   ├── sample_data/nginx_access.log
│   └── README.md                  usage and example runs for both scripts
└── .github/workflows/ci-cd.yaml   build, push, deploy, verify
```

## Architecture

```mermaid
flowchart LR
  dev["push to main"] --> build["build job"]
  build -->|"docker build + smoke test"| image["ghcr.io/supreeth0008/wisecow:sha"]
  build --> deploy["deploy job"]

  subgraph cluster["kind cluster created inside the deploy job"]
    ing["ingress-nginx<br/>TLS on 443"] --> svc["Service wisecow:80"]
    svc --> p1["wisecow pod :4499"]
    svc --> p2["wisecow pod :4499"]
    cm["cert-manager<br/>self-signed CA"] -.->|"issues wisecow-tls"| ing
  end

  deploy -->|"kind load docker-image"| p1
  user["curl --cacert"] -->|"https://wisecow.local/"| ing
  deploy -->|"openssl s_client, curl"| ing
```

I terminate TLS at the Ingress and keep the pod on plain HTTP inside the cluster,
which is the usual Kubernetes arrangement.

## How the brief maps to this repository

| Requirement | Where it lives | How it is shown to work |
| --- | --- | --- |
| Dockerfile building an image of the app | `Dockerfile` | `build` job builds it, `hack/smoke-test.sh` runs the container and asserts the cowsay page comes back |
| Kubernetes deployment manifests | `k8s/deployment.yaml` | `deploy` job applies them to a real cluster and waits for `rollout status` |
| App exposed as a Kubernetes Service | `k8s/service.yaml` | `kubectl get svc` in the job log, and traffic reaches the pods through it |
| CI builds and pushes the image on change | `.github/workflows/ci-cd.yaml`, `build` job | commit-SHA and `latest` tags pushed to GHCR on every push to main |
| CD deploys the new image automatically | same file, `deploy` job (`needs: build`) | the SHA built in the first job is loaded into the cluster and rolled out |
| TLS for the app | `k8s/ingress.yaml`, `k8s/cert-manager/` | `openssl s_client` reports `Verify return code: 0` and `curl --cacert` gets 200 |
| Public, complete repository | this repo | - |
| Problem 2, objective 3: log analyzer | `scripts/analyze_logs.py` | run in CI on the ingress controller's own access log |
| Problem 2, objective 4: health checker | `scripts/health_checker.py` | run in CI against `https://wisecow.local/` |

## Running the container locally

```bash
docker build -t wisecow:local .
docker run --rm -p 4499:4499 wisecow:local
curl -s http://127.0.0.1:4499/
```

The response is an HTML page with the cow in a `<pre>` block. `docker inspect
-f '{{.State.Health.Status}}'` reports `healthy` once the image's own HEALTHCHECK
has run.

I install `cowsay`, `fortune-mod` and `fortunes-min` in the image. That last
package matters: Debian ships the fortune database as a *recommended* package, so
with `--no-install-recommends` and no `fortunes-min`, `fortune` prints nothing,
`cowsay` is then called with no argument, and cowsay reads its message from stdin,
which never arrives. The container listens on 4499 but never answers. The Dockerfile now
installs the data and asserts at build time that `fortune` produces a quote.

## Deploying it

### kind, which is what CI does

```bash
kind create cluster --name wisecow --config hack/kind-config.yaml

docker build -t ghcr.io/supreeth0008/wisecow:local .
kind load docker-image ghcr.io/supreeth0008/wisecow:local --name wisecow

kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/deployment.yaml -f k8s/service.yaml
kubectl -n wisecow rollout status deploy/wisecow

kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/controller-v1.15.1/deploy/static/provider/kind/deploy.yaml
kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/v1.21.3/cert-manager.yaml
kubectl -n ingress-nginx wait --for=condition=Available deploy --all --timeout=300s
kubectl -n cert-manager wait --for=condition=Available deploy --all --timeout=300s

kubectl apply -f k8s/cert-manager/selfsigned-issuer.yaml
kubectl wait --for=condition=Ready certificate/wisecow-ca -n cert-manager --timeout=180s
kubectl apply -f k8s/ingress.yaml
kubectl -n wisecow wait --for=condition=Ready certificate/wisecow-tls --timeout=300s

echo "127.0.0.1 wisecow.local" | sudo tee -a /etc/hosts
kubectl -n cert-manager get secret wisecow-ca-key-pair -o jsonpath='{.data.ca\.crt}' | base64 -d > /tmp/wisecow-ca.crt
curl --cacert /tmp/wisecow-ca.crt https://wisecow.local/
```

### minikube, EKS, AKS, GKE

The manifests are plain Kubernetes and do not depend on kind:

```bash
kubectl apply -f k8s/
```

Two things are environment specific:

1. `k8s/ingress.yaml` sets `ingressClassName: nginx`. Change it to the class your
   controller registers.
2. The hostname is `wisecow.local` and the certificate comes from a self-signed CA,
   which only works because nothing external needs to trust it. For a real
   deployment point a DNS name at the ingress load balancer, use that name in
   `spec.tls[].hosts` and the rule, and create a Let's Encrypt ClusterIssuer:

   ```yaml
   apiVersion: cert-manager.io/v1
   kind: ClusterIssuer
   metadata:
     name: letsencrypt-prod
   spec:
     acme:
       server: https://acme-v02.api.letsencrypt.org/directory
       email: you@example.com
       privateKeySecretRef:
         name: letsencrypt-prod
       solvers:
         - http01:
             ingress:
               ingressClassName: nginx
   ```

   Then change the Ingress annotation to `cert-manager.io/cluster-issuer:
   letsencrypt-prod`. Nothing else changes.

### Why a self-signed CA in CI

I use a self-signed CA in CI because the CI cluster has no public hostname and no
inbound route from the internet, so an ACME HTTP-01 challenge cannot complete.
`k8s/cert-manager/selfsigned-issuer.yaml` creates a root certificate and a CA
ClusterIssuer, and the Ingress asks that issuer for its certificate through the
normal `cert-manager.io/cluster-issuer` annotation.
It is real cert-manager issuance, not a hand-made secret, so switching to Let's
Encrypt is a one-line change to the annotation.

## The pipeline

`.github/workflows/ci-cd.yaml` runs on every push to main, on pull requests, and
manually.

The `build` job builds the image with Buildx, runs `hack/smoke-test.sh` against the
built image (start the container, wait for the page, print state and logs if it
fails), then tags the image with the 12-character commit SHA and `latest` and
pushes both to `ghcr.io/supreeth0008/wisecow` with the built-in `GITHUB_TOKEN`.

The `deploy` job runs only for pushes to main and only if the build succeeded. It
creates a kind cluster, pulls the image that was just pushed and loads it into the
node, rewrites the image tag in `k8s/deployment.yaml`, applies namespace,
deployment and service, installs ingress-nginx and cert-manager, waits for the
issued certificate, and then verifies the app over HTTPS: `openssl s_client` with
`-verify_return_error`, `curl --cacert` without `-k`, the HTTP to HTTPS redirect,
and the certificate details. It finishes by running both scripts against the live
endpoint and uploading the collected output as the `deployment-evidence` artifact.

I deploy the commit-SHA tag on purpose: the cluster runs exactly the image the
pipeline built, not whatever `latest` happens to point at.

## The two scripts

I wrote both in Python 3 with no dependencies beyond the standard library.

### Log analyzer

```bash
python3 scripts/analyze_logs.py scripts/sample_data/nginx_access.log --top 5
```

It reports total requests, bandwidth, error rate, 404 count and the pages that
produced them, the most requested pages and the busiest clients, and it skips
lines it cannot parse instead of crashing. Text or JSON output
(`--format json`), optional `--output`. In CI it also runs against the ingress
controller's real access log.

Real run on the bundled sample:

```
Access log report
------------------------------------------------------------------
Log file        scripts/sample_data/nginx_access.log
Window          07/Dec/2026:10:00:01 +0000 -> 07/Dec/2026:10:02:20 +0000
Requests        34 (12 unique clients)
Bandwidth       34.9 KiB
Errors          15 (44.1%) - 4xx: 12, 5xx: 3
404 Not Found   12
Malformed       2 line(s) skipped

Most requested pages (top 5)
   1. /                                            17   50.0%
   2. /wp-login.php                                 3    8.8%
   3. /api/health                                   3    8.8%
   4. /favicon.ico                                  2    5.9%
   5. /admin                                        2    5.9%

404 Not Found by page (top 5)
   1. /wp-login.php                                 3
   2. /admin                                        2
   3. /sitemap.xml                                  1
   4. /admin/login.php                              1
   5. /phpmyadmin/                                  1

Clients by request count (top 5)
   1. 10.0.0.5                  6 requests,   0 error(s)
   2. 66.249.66.1               4 requests,   3 error(s)
   3. 45.33.32.156              4 requests,   4 error(s)
   4. 172.16.4.8                4 requests,   0 error(s)
   5. 192.168.1.10              3 requests,   3 error(s)

Status codes
  200      19
  404      12
  500       2
  503       1
```

### Health checker

```bash
python3 scripts/health_checker.py --url https://wisecow.local/ --cacert /tmp/wisecow-ca.crt --count 3 --interval 2
```

It treats connection refused, timeouts, TLS verification failures and status codes
outside `--expect` (default `200-399`) as DOWN, prints the certificate details it
got from the handshake when the peer presents a subject, and exits non-zero when
anything is down, so it can drive a probe or a cron alert. `--cacert` verifies
against a private CA, `--insecure` skips verification, `--json` emits the last
round.

Real run in CI against the deployed ingress, verifying with the cluster CA:

```
[2026-12-07T20:13:56Z] UP   https://wisecow.local/  status=200  latency=20.5ms  HTTP 200
[2026-12-07T20:13:58Z] UP   https://wisecow.local/  status=200  latency=20.5ms  HTTP 200
[2026-12-07T20:14:00Z] UP   https://wisecow.local/  status=200  latency=21.2ms  HTTP 200

Checked 1 endpoint(s) x 3 round(s): 1 up, 0 down in the final round -> HEALTHY
```

## Evidence

Run [47908486797](https://github.com/supreeth0008/wisecow-k8s-tls/actions/runs/47908486797)
passed both jobs, and the two runs after it on `main` are green as well. Its commit
was later replaced when I finished the documentation, so the link points at the run
rather than at a commit still in the log; the job itself has not changed since. The
`deploy` job starts from an empty kind node, so everything quoted below was produced
by that run, and the job uploads its transcript as the `deployment-evidence`
artifact.

Cluster state at the end of the run:

```
NAME                      READY   UP-TO-DATE   AVAILABLE   AGE   IMAGES
deployment.apps/wisecow   2/2     2            2           43s   ghcr.io/supreeth0008/wisecow:fb19f2393ff5

NAME                           READY   STATUS    RESTARTS   AGE   IP
pod/wisecow-5645cbcfb6-2qcz7   1/1     Running   0          43s   10.244.0.5
pod/wisecow-5645cbcfb6-nq45p   1/1     Running   0          43s   10.244.0.6

NAME              TYPE        CLUSTER-IP      EXTERNAL-IP   PORT(S)
service/wisecow   ClusterIP   10.96.255.210   <none>        80/TCP

NAME                                CLASS   HOSTS           ADDRESS   PORTS
ingress.networking.k8s.io/wisecow   nginx   wisecow.local             80, 443

NAME                                      READY   SECRET        ISSUER              STATUS
certificate.cert-manager.io/wisecow-tls   True    wisecow-tls   wisecow-ca-issuer   Certificate is up to date and has not expired
```

The Ingress terminates TLS for the host with the certificate cert-manager issued:

```
TLS:
  wisecow-tls terminates wisecow.local
Rules:
  Host           Path  Backends
  ----           ----  --------
  wisecow.local
                 /   wisecow:80 (10.244.0.5:4499,10.244.0.6:4499)
Annotations:     cert-manager.io/cluster-issuer: wisecow-ca-issuer
                 nginx.ingress.kubernetes.io/force-ssl-redirect: true
```

The ingress controller answers with its own placeholder certificate for a moment
after the secret appears, so the job waits for a request that verifies against the
CA before it checks anything:

```
== waiting until the ingress serves the issued certificate ==
attempt 1: issued certificate not served yet
verified against the cluster CA on attempt 2
```

The response over HTTPS, with the chain verified against the CA cert-manager
created for the cluster (`ssl_verify_result=0` means the verification succeeded):

```
$ curl -sS --cacert /tmp/wisecow-ca.crt https://wisecow.local/ -w 'http_code=%{http_code} ssl_verify_result=%{ssl_verify_result}\n'
http_code=200 ssl_verify_result=0 time_total=0.021765s

<pre> ________________________________________
/ Every why hath a wherefore. -- William \
\ Shakespeare, "A Comedy of Errors"      /
 ----------------------------------------
        \   ^__^
         \  (oo)\_______
            (__)\       )\/\
                ||----w |
                ||     ||</pre>
```

The handshake, with `-verify_return_error` so a bad chain fails the step:

```
== TLS handshake, chain checked against the cluster CA ==
issuer=CN=wisecow-ca
New, TLSv1.3, Cipher is TLS_AES_256_GCM_SHA384
Verify return code: 0 (ok)
== certificate the ingress presents ==
notBefore=Dec  7 20:13:53 2026 GMT
notAfter=Mar  7 20:13:53 2027 GMT
X509v3 Subject Alternative Name: critical
    DNS:wisecow.local
== plain HTTP is redirected to HTTPS ==
http_code=308 redirect=https://wisecow.local/
```

The issued certificate carries no subject CN, only the SAN, which is why `subject`
is blank there and why the health checker prints only the counters for it.

Both scripts in the same job, the first against the live endpoint and the second
against the ingress controller's own access log:

```
[2026-12-07T20:14:00Z] UP   https://wisecow.local/  status=200  latency=21.2ms  HTTP 200
Checked 1 endpoint(s) x 3 round(s): 1 up, 0 down in the final round -> HEALTHY

Access log report
------------------------------------------------------------------
Log file        /tmp/ingress-access-filtered.log
Window          07/Dec/2026:20:13:56 +0000 -> 07/Dec/2026:20:14:00 +0000
Requests        6 (1 unique clients)
Bandwidth       1.8 KiB
Errors          0 (0.0%) - 4xx: 0, 5xx: 0
404 Not Found   0
Malformed       0 line(s) skipped

Most requested pages (top 5)
   1. /                                             6  100.0%

Status codes
  200       5
  308       1
```

The six requests are the ones this job made, which is the point: the analyzer is
reading what the cluster actually served, not a fixture.

## What I would add for production

The pipeline proves the manifests and the TLS path work, but it is a lab setup, and
I would not ship it as is.

- Real certificates: replace the CA issuer with Let's Encrypt, or an internal CA if
  the cluster is private, and use the real hostname.
- GitOps instead of `kubectl apply` in CI: Argo CD or Flux reconciling a declared
  commit, with CI only building and pushing images.
- Secrets: nothing sensitive lives in this repo, but anything that did would come
  from External Secrets Operator backed by Vault or a cloud secret manager.
- Scaling: a PodDisruptionBudget, an HPA on CPU, topology spread across zones and a
  NetworkPolicy allowing only the ingress controller to reach the pods. The app
  itself serves one connection at a time, so real traffic needs more replicas or a
  small proxy in front.
- Observability: Prometheus scraping for ingress-nginx and the pods, alerts on the
  5xx rate, and an alert on certificate expiry using cert-manager's
  `certmanager_certificate_expiration_timestamp_seconds` metric.
- Supply chain: pin actions by SHA, deploy by digest rather than tag, scan with
  Trivy and sign images with cosign.

## Notes

- `wisecow.sh` is upstream code used unchanged. The image only adds the tools and
  the runtime layout it needs.
- The application is single threaded by design: `nc -lN` serves one connection per
  loop iteration. The Kubernetes probes are tuned for that rather than hiding it.
- Every push to main rebuilds the image and re-runs the whole deployment from an
  empty cluster, so the evidence in the Actions logs is reproducible.
