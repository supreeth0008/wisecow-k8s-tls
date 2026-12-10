# Operations scripts

I wrote both utilities for the second part of the task in Python 3, standard
library only. `--help` on both, and exit codes that work in cron or CI.

| Script | Purpose | Exit codes |
| --- | --- | --- |
| `analyze_logs.py` | Summarise a web server access log | 0 report produced, 1 no parseable lines, 2 unreadable file or bad arguments |
| `health_checker.py` | Uptime check for one or more HTTP(S) URLs | 0 all up, 1 something down, 2 bad arguments |

Tested with Python 3.12. Nothing to install.

## Access log analyzer

Reads nginx and Apache combined logs, and nginx-ingress lines as well (the extra
upstream fields after the user agent are ignored). Query strings are dropped when
grouping pages, so `/x?a=1` and `/x?b=2` are one page. Lines that do not match are
counted and skipped rather than crashing the run.

```bash
python3 scripts/analyze_logs.py scripts/sample_data/nginx_access.log --top 5
python3 scripts/analyze_logs.py /var/log/nginx/access.log --top 10 --output reports/access.txt
python3 scripts/analyze_logs.py /var/log/nginx/access.log --format json
```

Output of a real run on the bundled sample:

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

The sample log contains a line that is not a log entry and a scanner request with
a malformed status field; both are skipped. The pipeline also runs this script
against the access log of the deployed ingress controller.

## Health checker

A check is UP when the request completes and the status code is inside `--expect`
(200-399 by default). Connection refused, DNS failure, timeout, TLS verification
failure, 4xx and 5xx are DOWN. For HTTPS it also prints the certificate subject,
issuer and days remaining.

```bash
# against the deployment, verifying the cluster CA
python3 scripts/health_checker.py --url https://wisecow.local/ --cacert /tmp/wisecow-ca.crt

# poll every 30s, log to a file, exit non-zero when anything is down
python3 scripts/health_checker.py --url https://wisecow.local/ --cacert /tmp/wisecow-ca.crt \
    --count 10 --interval 30 --log-file /var/log/wisecow-health.log
```

Real runs against a local HTTPS server with a self-signed certificate:

```console
$ python3 scripts/health_checker.py --url https://localhost:8443/ --cacert /tmp/cert.pem
[2026-12-07T15:45:52Z] UP   https://localhost:8443/  status=200  latency=14.2ms  HTTP 200  | TLS subject=localhost issuer=localhost expires=Jan  6 15:45:50 2027 GMT (29d left)

Checked 1 endpoint(s) x 1 round(s): 1 up, 0 down in the final round -> HEALTHY
$ echo $?
0

$ python3 scripts/health_checker.py --url https://localhost:8443/
Checked 1 endpoint(s) x 1 round(s): 0 up, 1 down in the final round -> UNHEALTHY
$ echo $?
1

$ python3 scripts/health_checker.py --url http://127.0.0.1:9/ --timeout 2
[2026-12-07T15:45:53Z] DOWN http://127.0.0.1:9/  status=-  latency=1.6ms  request failed: [Errno 111] Connection refused
$ echo $?
1

$ python3 scripts/health_checker.py --url https://localhost:8443/missing --cacert /tmp/cert.pem
[2026-12-07T15:45:53Z] DOWN https://localhost:8443/missing  status=404  latency=3.7ms  HTTP 404 File not found  | TLS subject=localhost issuer=localhost expires=Jan  6 15:45:50 2027 GMT (29d left)
$ echo $?
1

$ python3 scripts/health_checker.py --url https://localhost:8443/missing --cacert /tmp/cert.pem --expect 200-404
[2026-12-07T15:45:53Z] UP   https://localhost:8443/missing  status=404  latency=3.2ms  HTTP 404  | TLS subject=localhost issuer=localhost expires=Jan  6 15:45:50 2027 GMT (29d left)
$ echo $?
0
```

`--insecure` skips verification while debugging a certificate problem and `--json`
emits the final round for tooling.
