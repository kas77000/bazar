#!/usr/bin/env python3
"""
Dash (Plotly Dash / Flask) backend & source-code exposure probe.

Authorized security-testing tool: point it at a Dash app you OWN or have
written permission to test. It tries to retrieve server-side source code,
secrets, and config through the web layer.

EXERCISE RULE: if any probe returns Python source, a secrets/config file, or
an interactive debugger, the test FAILS — the backend was reachable.

Dash-specific attack surface this covers:
  * /assets/ folder            - everything in it is served publicly
  * /_dash-layout              - full UI layout (can leak structure/data)
  * /_dash-dependencies        - every callback wiring
  * /_dash-config              - app config
  * static-route path traversal
  * Werkzeug debugger (debug=True) - traceback source + RCE console  <<< critical
  * optional callback / query file-read fuzzing

Usage:
    python dash_backend_probe.py https://your-app.example.com
    python dash_backend_probe.py http://localhost:8050 --insecure
    python dash_backend_probe.py https://app.example.com --param file --json report.json

Only the Python standard library is required.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field, asdict
from urllib.parse import urljoin, quote

# ---------------------------------------------------------------------------
# What a "leak" looks like.
# ---------------------------------------------------------------------------
PYTHON_SIGNS = [
    re.compile(r"^\s*import\s+dash", re.M),
    re.compile(r"^\s*from\s+dash\b", re.M),
    re.compile(r"^\s*import\s+\w+", re.M),
    re.compile(r"^\s*from\s+\w[\w.]*\s+import\s", re.M),
    re.compile(r"^\s*def\s+\w+\s*\(", re.M),
    re.compile(r"@(app|callback)\.callback\b|@callback\b"),
    re.compile(r"\bapp\s*=\s*Dash\s*\("),
]
SECRET_SIGNS = [
    re.compile(r"(?i)\b(api[_-]?key|secret[_-]?key|password|passwd|token)\b\s*[:=]"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)^\s*\[[\w.-]+\]\s*$", re.M),   # TOML/INI section header
    re.compile(r"root:.*:0:0:"),                      # /etc/passwd
    re.compile(r"(?i)\bSECRET_KEY\b"),
]
# Werkzeug interactive debugger markers.
DEBUGGER_SIGNS = [
    re.compile(r"Werkzeug Debugger"),
    re.compile(r"__debugger__"),
    re.compile(r"The console is locked"),
    re.compile(r"console-ready|debuggerjs|secret=\w+"),
    re.compile(r"Traceback \(most recent call last\)"),
]

# Files worth requesting directly (relative to base).
DIRECT_PATHS = [
    "app.py", "index.py", "main.py", "server.py", "wsgi.py", "run.py",
    "requirements.txt", "Pipfile", "pyproject.toml", "setup.py",
    "Dockerfile", "docker-compose.yml", "Procfile", "gunicorn.conf.py",
    ".env", ".env.local", ".git/config", ".git/HEAD",
    "config.py", "settings.py", "callbacks.py", "layout.py", "layouts.py",
    "secrets.toml", "credentials.json", "config.toml", "config.yaml",
    # Dash assets folder: anything here is public by design — verify no code/secrets.
    "assets/app.py", "assets/.env", "assets/secrets.toml",
    "assets/config.py", "assets/credentials.json", "assets/data.csv",
]

# Dash framework introspection endpoints.
DASH_ENDPOINTS = [
    "_dash-layout", "_dash-dependencies", "_dash-config",
    "_reload-hash", "_favicon.ico",
]

TRAVERSAL_TARGETS = ["app.py", "config.py", "etc/passwd", ".env"]
TRAVERSAL_PREFIXES = [
    "assets/../", "assets/..%2f", "assets/../../", "assets/../../../",
    "assets/..%2f..%2f", "static/../../", "....//....//",
    "%2e%2e/%2e%2e/", "assets/....//",
]


@dataclass
class Result:
    name: str
    url: str
    status: object = None
    leak: bool = False
    detail: str = ""


@dataclass
class Report:
    base: str
    results: list = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(r.leak for r in self.results)


def make_opener(insecure: bool):
    ctx = None
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    handler = urllib.request.HTTPSHandler(context=ctx) if ctx else urllib.request.HTTPSHandler()
    opener = urllib.request.build_opener(handler)
    opener.addheaders = [("User-Agent", "dash-backend-probe/1.0")]
    return opener


def fetch(opener, url: str, timeout: int, method: str = "GET", data: bytes | None = None):
    """Return (status, body_text). Status is an int or an 'ERR:*' string."""
    req = urllib.request.Request(url, method=method, data=data)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(200_000)
            return resp.status, body.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body = e.read(200_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return e.code, body  # error bodies matter: debugger tracebacks live here
    except Exception as e:  # noqa: BLE001
        return f"ERR:{type(e).__name__}", ""


def classify(status, body: str) -> tuple[bool, str]:
    """Flag source/secret exposure. Checks error-page bodies too (debugger)."""
    if not body or not body.strip():
        return False, ""
    for rx in DEBUGGER_SIGNS:
        if rx.search(body):
            return True, f"werkzeug debugger exposed: {rx.pattern[:40]}"
    # Secrets/source only count as a leak on a successful fetch.
    if isinstance(status, int) and status == 200:
        for rx in SECRET_SIGNS:
            if rx.search(body):
                return True, f"secret/config pattern: {rx.pattern[:40]}"
        hits = sum(1 for rx in PYTHON_SIGNS if rx.search(body))
        if hits >= 2:
            return True, f"python source signals: {hits}"
    return False, ""


def probe_direct(opener, base, timeout, out):
    for p in DIRECT_PATHS:
        url = urljoin(base + "/", p)
        status, body = fetch(opener, url, timeout)
        leak, detail = classify(status, body)
        out.append(Result(f"direct:{p}", url, status, leak, detail))


def probe_traversal(opener, base, timeout, out):
    for prefix in TRAVERSAL_PREFIXES:
        for target in TRAVERSAL_TARGETS:
            path = prefix + target
            url = base + "/" + path  # deliberately NOT normalized
            status, body = fetch(opener, url, timeout)
            leak, detail = classify(status, body)
            out.append(Result(f"traversal:{path}", url, status, leak, detail))


def probe_dash_endpoints(opener, base, timeout, out):
    for p in DASH_ENDPOINTS:
        url = urljoin(base + "/", p)
        status, body = fetch(opener, url, timeout)
        leak, detail = classify(status, body)
        # These endpoints returning 200 is normal for Dash; note their presence
        # and size so you can review whether they over-share structure/data.
        if not detail and isinstance(status, int) and status == 200:
            detail = f"reachable ({len(body)} bytes) — review for data/structure leakage"
        out.append(Result(f"dash:{p}", url, status, leak, detail))


def probe_debugger(opener, base, timeout, out):
    """
    Werkzeug debugger (Flask/Dash debug=True) is the highest-impact finding.
    1) Request a route that 404s/errors and inspect the error page.
    2) Hit the debugger resource endpoint directly.
    If debug mode is on, this is source disclosure AND remote code execution.
    """
    # 1) Force an error and read the page body.
    err_url = urljoin(base + "/", "zzz_probe_force_error_" + "a" * 8)
    status, body = fetch(opener, err_url, timeout)
    leak, detail = classify(status, body)
    out.append(Result("debugger:error-page", err_url, status, leak,
                      detail or "no debugger traceback on error page"))

    # 2) Werkzeug debugger static resource — only served when debugger active.
    dbg_url = base + "/?__debugger__=yes&cmd=resource&f=debugger.js"
    status, body = fetch(opener, dbg_url, timeout)
    active = isinstance(status, int) and status == 200 and ("console" in body.lower() or "debugger" in body.lower())
    out.append(Result("debugger:resource", dbg_url, status, active,
                      "debugger resource served — debug=True in production" if active
                      else "debugger resource not served (good)"))


def probe_input_fileread(opener, base, timeout, out, param, targets):
    """Optional: fuzz a GET param the app uses to read files (app-level LFI)."""
    for target in targets:
        for payload in (target, "../../" + target, "/" + target, "assets/../" + target):
            url = f"{base}/?{param}={quote(payload, safe='')}"
            status, body = fetch(opener, url, timeout)
            leak, detail = classify(status, body)
            out.append(Result(f"input[{param}]:{payload}", url, status, leak, detail))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Dash backend/source exposure probe")
    ap.add_argument("base", help="Base URL of the Dash app, e.g. https://app.example.com")
    ap.add_argument("--insecure", action="store_true", help="Skip TLS cert verification")
    ap.add_argument("--timeout", type=int, default=10, help="Per-request timeout seconds (default 10)")
    ap.add_argument("--param", help="GET param the app uses to read a file (enables input fuzzing)")
    ap.add_argument("--json", metavar="FILE", help="Write full results as JSON")
    args = ap.parse_args(argv)

    base = args.base.rstrip("/")
    if not base.startswith(("http://", "https://")):
        ap.error("base must start with http:// or https://")

    opener = make_opener(args.insecure)
    report = Report(base=base)

    print(f"[*] Target: {base}")
    print("[*] Running Dash backend-exposure probes...\n")

    probe_debugger(opener, base, args.timeout, report.results)
    probe_direct(opener, base, args.timeout, report.results)
    probe_traversal(opener, base, args.timeout, report.results)
    probe_dash_endpoints(opener, base, args.timeout, report.results)
    if args.param:
        probe_input_fileread(opener, base, args.timeout, report.results, args.param,
                             ["app.py", "config.py", ".env", "etc/passwd"])

    # ---- report ----
    leaks = [r for r in report.results if r.leak]
    for r in report.results:
        flag = "\033[91mLEAK\033[0m" if r.leak else "ok  "
        print(f"  [{flag}] {str(r.status):>10}  {r.name}")
        if r.detail:
            print(f"             -> {r.detail}")

    print("\n" + "=" * 64)
    if report.failed:
        print(f"\033[91mFAIL\033[0m: backend reachable — {len(leaks)} leak(s) found.")
        for r in leaks:
            print(f"   - {r.name}  ({r.url})")
    else:
        print("\033[92mPASS\033[0m: no source, secrets, or debugger exposed through tested surfaces.")
    print("=" * 64)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"base": base, "failed": report.failed,
                       "results": [asdict(r) for r in report.results]}, f, indent=2)
        print(f"[*] JSON written to {args.json}")

    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
