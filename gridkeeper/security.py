"""Web hardening: CSRF tokens, login throttling, idle logout, security headers."""
import hmac
import secrets
import threading
import time

from flask import abort, request, session


# ---------------------------------------------------------------- CSRF
def csrf_token():
    tok = session.get("_csrf")
    if not tok:
        tok = session["_csrf"] = secrets.token_urlsafe(32)
    return tok


def check_csrf():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    tok = session.get("_csrf") or ""
    if not tok or not hmac.compare_digest(sent, tok):
        abort(400, "Your security token expired. Reload the page and try again.")


# ---------------------------------------------------------------- login throttling
class LoginLimiter:
    """In-memory sliding window: 5 failures per (ip, email) or 30 per ip in 15 min -> locked."""

    def __init__(self, per_account=5, per_ip=30, window=15 * 60):
        self.per_account, self.per_ip, self.window = per_account, per_ip, window
        self._fails = {}
        self._lock = threading.Lock()

    def _recent(self, key, t):
        hits = [x for x in self._fails.get(key, []) if t - x < self.window]
        self._fails[key] = hits
        return hits

    def retry_after(self, ip, email):
        t = time.time()
        with self._lock:
            for key, limit in (((ip, email), self.per_account), ((ip,), self.per_ip)):
                hits = self._recent(key, t)
                if len(hits) >= limit:
                    return int(self.window - (t - hits[0])) + 1
        return 0

    def fail(self, ip, email):
        t = time.time()
        with self._lock:
            for key in ((ip, email), (ip,)):
                self._recent(key, t).append(t)
            if len(self._fails) > 10000:  # keep memory bounded
                self._fails = {k: v for k, v in self._fails.items() if v and t - v[-1] < self.window}

    def reset(self, ip, email):
        with self._lock:
            self._fails.pop((ip, email), None)


# ---------------------------------------------------------------- headers
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
    if request.is_secure:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp
