"""Small JSON transport with no credential-bearing redirects or error bodies."""
import http.client
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


# Error bodies are never returned or logged; only these known markers are recognized in them.
_ERROR_MARKERS = {b"empty response content": "empty_response"}
# Why a provider refused (HTTP 403). OpenCode Go sends the first three; Cloudflare, in front of many providers, the last.
_REFUSAL_MARKERS = {b"subscription required": "no_plan", b"regionerror": "region", b"requires explicit opt in": "region",
                    b'"cloudflare_error"': "firewall"}


class RequestError(RuntimeError):
    def __init__(self, message, status=None, reason=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.reason = reason
        # Seconds the server asked to wait (Retry-After), when it gave a number.
        self.retry_after = retry_after


def _error_reason(exc):
    try:
        head = exc.read(4096).lower()
    except (OSError, ValueError, http.client.HTTPException):
        return None
    markers = _ERROR_MARKERS | (_REFUSAL_MARKERS if exc.code == 403 else {})
    return next((reason for marker, reason in markers.items() if marker in head), None)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def json_request(url, *, headers=None, method="GET", body=None, timeout=30, limit=2_000_000):
    req = Request(url, method=method, headers=headers or {},
                  data=None if body is None else json.dumps(body, ensure_ascii=True, allow_nan=False).encode())
    try:
        handlers = [NoRedirect()]
        if urlsplit(url).hostname in ("127.0.0.1", "::1", "localhost"):
            handlers.append(ProxyHandler({}))
        with build_opener(*handlers).open(req, timeout=timeout) as resp:
            raw = resp.read(limit + 1)
    except HTTPError as exc:
        reason = _error_reason(exc)
        exc.close()
        wait = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
        raise RequestError(f"HTTP {exc.code}", exc.code, reason,
                           int(wait) if wait.isascii() and wait.isdigit() and len(wait) < 8 else None) from None
    except TimeoutError:
        # The request arrived and nothing came back; a connection that cannot be opened is a URLError.
        raise RequestError("Network or TLS error", reason="timeout") from None
    except (URLError, OSError, http.client.HTTPException, ValueError):
        raise RequestError("Network or TLS error") from None
    if len(raw) > limit:
        raise RequestError("Response exceeds the size limit")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise RequestError("Invalid JSON response") from None
