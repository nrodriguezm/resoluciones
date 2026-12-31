"""Polite HTTP access to the gestar site and fetching of one resolution by UNID."""
import time

import httpx

from pipeline.config import settings

# Every real resolution page carries its body in this element. Domino error pages
# ("Entry not found", login forms, ...) come back without it, sometimes with HTTP 200.
BODY_MARKER = b'id="cuerpores"'
MAX_TRIES = 3


class FetchError(Exception):
    """A request that failed for good (after retries) or returned an unusable page."""


class Blocked(FetchError):
    """The site's bot protection answered instead of the application. Stop and wait."""


# Markers of the F5 challenge page ("Please enable JavaScript", a captcha and a support ID).
# It comes back as HTTP 200, so it must be recognised by content.
CHALLENGE_MARKERS = (b"TSPD", b"Please enable JavaScript to view the page content")


def is_challenge(content: bytes) -> bool:
    head = content[:4000]
    return any(marker in head for marker in CHALLENGE_MARKERS)


class PoliteClient:
    """One connection, a fixed pause between requests, retries with backoff on 5xx/timeouts."""

    def __init__(self, transport=None, delay=None, timeout=None, sleep=time.sleep):
        self.delay = settings.REQUEST_DELAY_SECONDS if delay is None else delay
        self._sleep = sleep
        self._last_request = None
        self.requests_made = 0
        self._http = httpx.Client(
            headers={"User-Agent": settings.USER_AGENT},
            timeout=settings.REQUEST_TIMEOUT_SECONDS if timeout is None else timeout,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            follow_redirects=True,
            transport=transport,
        )

    def _wait(self):
        if self._last_request is not None and self.delay > 0:
            remaining = self.delay - (time.monotonic() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)

    def get(self, url: str) -> bytes:
        """Return the response body, untouched. Raises FetchError when it cannot be had."""
        error = None
        for attempt in range(MAX_TRIES):
            if attempt:
                self._sleep(self.delay * 2 ** attempt)  # backoff on top of the usual pause
            self._wait()
            try:
                self.requests_made += 1
                response = self._http.get(url)
            except httpx.TransportError as exc:  # timeouts, resets, DNS
                error = repr(exc)
                continue
            finally:
                self._last_request = time.monotonic()
            if response.status_code >= 500:
                error = f"HTTP {response.status_code}"
                continue
            if response.status_code != 200:
                raise FetchError(f"HTTP {response.status_code} for {url}")
            if is_challenge(response.content):
                raise Blocked(f"bot-protection challenge page for {url}")
            return response.content
        raise FetchError(f"{error} after {MAX_TRIES} tries for {url}")

    def close(self):
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def doc_url(unid: str) -> str:
    return settings.DOC_URL_TEMPLATE.format(unid=unid)


def fetch_document(client: PoliteClient, unid: str) -> bytes:
    """Raw bytes of one resolution page. A page without the body marker is a failure."""
    content = client.get(doc_url(unid))
    if BODY_MARKER not in content:
        raise FetchError(f"no resolution body in the page for {unid} ({len(content)} bytes)")
    return content
