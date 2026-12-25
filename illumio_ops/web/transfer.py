"""How much a browser downloads (6.31.0). Opening the console took 1.3 MB, and opening it again the 560 KB of its
words every time: somebody on call who follows an alert's link on a phone waited for that.

- Text is sent compressed: the assets, the words, every answer and report. Not what carries a CSRF token (/api/auth/):
  the size of a compressed answer can give away a secret in it.
- The words are kept by the browser, which asks whether they are still the same (ETag).
- Nothing else under /api/ is kept: alerts and settings do not stay behind on a shared computer's disk."""
from __future__ import annotations

import gzip
import hashlib
from functools import lru_cache

from flask import Response, request

SMALLEST = 1024  # below this the headers weigh more than what is saved
WORDS = "/api/i18n/"
_TEXT = frozenset({"text/html", "text/css", "text/plain", "text/javascript", "application/javascript",
                   "application/json", "image/svg+xml"})


@lru_cache(maxsize=16)
def _kept(body: bytes) -> bytes:
    """The assets and the words: the same bytes for every browser until the next version."""
    return gzip.compress(body, 9)


def lighten(response: Response) -> Response:
    path = request.path
    words = path.startswith(WORDS)
    if path.startswith("/api/") and not words:
        response.headers["Cache-Control"] = "no-store"
    if (response.status_code != 200 or response.mimetype not in _TEXT or path.startswith("/api/auth/")
            or "Content-Encoding" in response.headers):
        return response
    if words:
        response.direct_passthrough = False
        response.set_etag(hashlib.sha256(response.get_data()).hexdigest(), weak=True)  # weak: whatever the encoding
        response.headers["Cache-Control"] = "no-cache"  # kept, but asked about each time
        response.make_conditional(request)
        if response.status_code == 304:
            return response
    response.vary.add("Accept-Encoding")
    if request.accept_encodings.best_match(["gzip"]) != "gzip" or request.method != "GET":
        return response
    response.direct_passthrough = False
    body = response.get_data()
    if len(body) < SMALLEST:
        return response
    response.set_data(_kept(body) if words or path.startswith("/assets/") else gzip.compress(body, 5))
    response.headers["Content-Encoding"] = "gzip"
    response.headers.pop("Accept-Ranges", None)
    if (etag := response.get_etag()[0]) is not None:
        response.set_etag(etag, weak=True)
    return response
