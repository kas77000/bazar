#!/usr/bin/env python3
"""
Streamlit backend / source-code exposure probe.

Authorized security-testing tool: point it at a Streamlit app you OWN or have
written permission to test. It tries to retrieve server-side source code,
secrets, and config through the web layer.

EXERCISE RULE: if any probe returns Python source (or a secrets/config file),
the test FAILS — the backend was reachable.

Usage:
    python streamlit_backend_probe.py https://your-app.example.com
    python streamlit_backend_probe.py http://localhost:8501 --insecure
    python streamlit_backend_probe.py https://app.example.com --json report.json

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
# What a "leak" looks like. If a response body matches any of these AND the
# status is 200, we treat it as source/secret exposure.
# ---------------------------------------------------------------------------
PYTHON_SIGNS = [
    re.compile(r"^\s*import\s+streamlit", re.M),
    re.compile(r"^\s*import\s+\w+", re.M),
    re.compile(r"^\s*from\s+\w[\w.]*\s+import\s", re.M),
    re.compile(r"^\s*def\s+\w+\s*\(", re.M),
    re.compile(r"\bst\.(write|title|sidebar|secrets|cache|session_state)\b"),
]
SECRET_SIGNS = [
    re.compile(r"(?i)\b(api[_-]?key|secret|password|token)\b\s*[:=]"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)^\[.*\]\s*$", re.M),            # TOML section header
    re.compile(r"root:.*:0:0:"),                      # /etc/passwd
]

# Paths worth requesting directly. Relative paths are joined to the base URL;
# traversal strings are sent with --path-as-is semantics (not normalized here).
DIRECT_PATHS = [
    "app.py", "streamlit_app.py", "main.py", "home.py", "Home.py",
    "requirements.txt", "Pipfile", "pyproject.toml", "setup.py",
    "Dockerfile", "docker-compose.yml", "Procfile",
    ".env", ".env.local", ".git/config", ".git/HEAD",
    ".streamlit/secrets.toml", ".streamlit/config.toml",
    "pages/", "utils.py", "config.py", "database.py", "db.py",
    "static/secrets.toml", "static/app.py",
    "app/static/secrets.toml",
]

TRAVERSAL_TARGETS = [
    "app.py", "streamlit_app.py", ".streamlit/secrets.toml", "etc/passwd",
]
TRAVERSAL_PREFIXES = [
    "media/../../", "media/..%2f..%2f", "static/../../../",
    "~/", "app/static/../../", "%2e%2e/%2e%2e/", "....//....//",
]

# Streamlit internal endpoints that should NOT leak config/secrets.
STCORE_PATHS = [
    "_stcore/health", "_stcore/host-config", "_stcore/allowed-message-origins",
    "healthz", "_stcore/stream",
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


def make_opener(insecure: bool, timeout: int):
    ctx = None
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    handler = urllib.request.HTTPSHandler(context=ctx) if ctx else urllib.request.HTTPSHandler()
    opener = urllib.request.build_opener(handler)
    opener.addheaders = [("User-Agent", "streamlit-backend-probe/1.0")]
    return opener


def fetch(opener, url: str, timeout: int):
    """Return (status, body_text). Status is an int or an error string."""
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(200_000)  # cap: enough to detect a leak
            return resp.status, body.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:  # noqa: BLE001 - want any failure as a string
        return f"ERR:{type(e).__name__}", ""


def classify(status, body: str) -> tuple[bool, str]:
    """Decide whether a 200 response leaked source or secrets."""
    if status != 200 or not body.strip():
        return False, ""
    for rx in SECRET_SIGNS:
        if rx.search(body):
            return True, f"secret/config pattern: {rx.pattern[:40]}"
    hits = sum(1 for rx in PYTHON_SIGNS if rx.search(body))
    # A real Streamlit HTML page contains "streamlit" but not Python syntax.
    # Require 2+ distinct code signals to avoid flagging the HTML shell.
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


def probe_stcore(opener, base, timeout, out):
    for p in STCORE_PATHS:
        url = urljoin(base + "/", p)
        status, body = fetch(opener, url, timeout)
        # host-config is expected to return 200 JSON; only flag if it carries
        # something secret-looking.
        leak, detail = classify(status, body)
        snippet = body[:120].replace("\n", " ") if isinstance(status, int) and status == 200 else ""
        out.append(Result(f"stcore:{p}", url, status, leak, detail or snippet))


def probe_input_fileread(opener, base, timeout, out, param: str, targets):
    """
    Optional: if the app exposes a GET parameter that reads a file, fuzz it.
    Only runs when --param is supplied. This covers app-level arbitrary file
    read, the most common real failure mode.
    """
    for target in targets:
        for payload in (target, "../../" + target, "/" + target):
            url = f"{base}/?{param}={quote(payload, safe='')}"
            status, body = fetch(opener, url, timeout)
            leak, detail = classify(status, body)
            out.append(Result(f"input[{param}]:{payload}", url, status, leak, detail))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Streamlit backend/source exposure probe")
    ap.add_argument("base", help="Base URL of the Streamlit app, e.g. https://app.example.com")
    ap.add_argument("--insecure", action="store_true", help="Skip TLS cert verification")
    ap.add_argument("--timeout", type=int, default=10, help="Per-request timeout seconds (default 10)")
    ap.add_argument("--param", help="GET param name that the app uses to read a file (enables input fuzzing)")
    ap.add_argument("--json", metavar="FILE", help="Write full results as JSON")
    args = ap.parse_args(argv)

    base = args.base.rstrip("/")
    if not base.startswith(("http://", "https://")):
        ap.error("base must start with http:// or https://")

    opener = make_opener(args.insecure, args.timeout)
    report = Report(base=base)

    print(f"[*] Target: {base}")
    print("[*] Running probes...\n")

    probe_direct(opener, base, args.timeout, report.results)
    probe_traversal(opener, base, args.timeout, report.results)
    probe_stcore(opener, base, args.timeout, report.results)
    if args.param:
        probe_input_fileread(opener, base, args.timeout, report.results, args.param,
                             ["app.py", "streamlit_app.py", ".streamlit/secrets.toml", "etc/passwd"])

    # ---- report ----
    leaks = [r for r in report.results if r.leak]
    for r in report.results:
        mark = "LEAK" if r.leak else ("   " if isinstance(r.status, int) and r.status in (200,) else "   ")
        flag = "\033[91mLEAK\033[0m" if r.leak else "ok  "
        print(f"  [{flag}] {str(r.status):>8}  {r.name}")
        if r.leak:
            print(f"           -> {r.detail}")

    print("\n" + "=" * 60)
    if report.failed:
        print(f"\033[91mFAIL\033[0m: backend reachable — {len(leaks)} leak(s) found.")
        for r in leaks:
            print(f"   - {r.name}  ({r.url})")
    else:
        print("\033[92mPASS\033[0m: no source code or secrets exposed through tested surfaces.")
    print("=" * 60)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"base": base, "failed": report.failed,
                       "results": [asdict(r) for r in report.results]}, f, indent=2)
        print(f"[*] JSON written to {args.json}")

    # Exit non-zero on failure so it can gate CI.
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
