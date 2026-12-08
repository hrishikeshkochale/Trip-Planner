"""One small HTTP layer for every data provider.

It does three things the providers should not each reinvent:

* sends a descriptive User-Agent (Wikimedia and the OSM routing servers ask for one),
* caches JSON responses on disk with a time-to-live, so a re-run of the same plan
  costs no API calls (this matters for SerpApi's 250 free searches a month),
* can be swapped for :class:`FixtureHttp`, which answers from recorded responses so
  the demo and the tests run offline and deterministically.

Only the standard library is used.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "trip-planner/3.0 (+https://github.com/hrishikeshkochale/trip-planner)"
SECRET_PARAMS = {"api_key", "key", "token"}


class ProviderError(RuntimeError):
    """A data source failed or is unavailable. The message is safe to show to users."""


def default_cache_dir() -> Path:
    env = os.environ.get("TRIP_PLANNER_CACHE")
    if env:
        return Path(env)
    return Path.home() / ".cache" / "trip-planner"


def _cache_key(url: str, params: dict | None) -> str:
    clean = {k: v for k, v in (params or {}).items() if k not in SECRET_PARAMS}
    raw = url + "?" + urllib.parse.urlencode(sorted(clean.items()))
    return hashlib.sha256(raw.encode()).hexdigest()


class Http:
    """Live HTTP client with an optional disk cache."""

    sample_data = False  # True when responses are illustrative samples (demo mode)

    def __init__(self, cache_dir: Path | None = None, use_cache: bool = True, timeout: float = 30.0,
                 retries: int = 2):
        self.cache_dir = cache_dir or default_cache_dir()
        self.use_cache = use_cache
        self.timeout = timeout
        self.retries = retries
        self.calls = 0  # network requests actually sent (useful for tests and quota tracking)

    # -- public -----------------------------------------------------------------------
    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                 ttl: float = 24 * 3600) -> Any:
        key = _cache_key(url, params)
        cached = self._read_cache(key, ttl)
        if cached is not None:
            return cached
        body = self._fetch(url, params, headers)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as err:
            raise ProviderError(f"{_host(url)} returned something that is not JSON") from err
        self._write_cache(key, data)
        return data

    # -- internals --------------------------------------------------------------------
    def _fetch(self, url: str, params: dict | None, headers: dict | None) -> bytes:
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(full, headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                                    **(headers or {})})
        delay = 2.0
        for attempt in range(self.retries + 1):
            try:
                self.calls += 1
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as err:
                retryable = err.code == 429 or err.code >= 500
                if retryable and attempt < self.retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                detail = _error_detail(err)
                raise ProviderError(f"{_host(url)} answered HTTP {err.code}{': ' + detail if detail else ''}") from err
            except (urllib.error.URLError, TimeoutError, OSError) as err:
                if attempt < self.retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise ProviderError(f"Could not reach {_host(url)} ({err})") from err
        raise ProviderError(f"Could not reach {_host(url)}")  # pragma: no cover

    def _read_cache(self, key: str, ttl: float) -> Any:
        if not self.use_cache:
            return None
        path = self.cache_dir / f"{key}.json"
        try:
            if time.time() - path.stat().st_mtime > ttl:
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _write_cache(self, key: str, data: Any) -> None:
        if not self.use_cache:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / f"{key}.json").write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass  # a read-only home directory should not break planning


class FixtureHttp(Http):
    """Answers requests from recorded fixture files instead of the network.

    A fixture file holds ``entries``; each entry names a host, a path (or ``path_prefix``)
    and the query parameters that must match. ``"*"`` means "present with any value" and
    a value ending in ``*`` is a prefix pattern. The first matching entry wins, so more
    specific entries go first.
    """

    def __init__(self, *fixture_files: Path | str):
        super().__init__(use_cache=False)
        self.entries: list[dict] = []
        for f in fixture_files:
            self.entries.extend(json.loads(Path(f).read_text(encoding="utf-8"))["entries"])
        self.sample_data = any(e.get("sample") for e in self.entries)
        self.requests: list[tuple[str, dict]] = []

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                 ttl: float = 0) -> Any:
        params = {k: str(v) for k, v in (params or {}).items()}
        self.requests.append((url, params))
        parts = urllib.parse.urlsplit(url)  # urlparse would cut the path at ";"
        for entry in self.entries:
            if entry["host"] != parts.hostname:
                continue
            if "path" in entry and entry["path"] != parts.path:
                continue
            if "path_prefix" in entry and not parts.path.startswith(entry["path_prefix"]):
                continue
            if all(_param_matches(params.get(k), v) for k, v in entry.get("params", {}).items()):
                return json.loads(json.dumps(entry["body"]))  # a fresh copy each time
        raise ProviderError(f"Offline mode: no recorded response for {parts.hostname}{parts.path}")


def _param_matches(actual: str | None, expected: str) -> bool:
    if actual is None:
        return False
    if expected == "*":
        return True
    return fnmatch.fnmatchcase(actual.lower(), expected.lower())


def _host(url: str) -> str:
    return urllib.parse.urlparse(url).hostname or url


def _error_detail(err: urllib.error.HTTPError) -> str:
    try:
        payload = json.loads(err.read() or b"{}")
    except (json.JSONDecodeError, OSError):
        return ""
    if isinstance(payload, dict):
        return str(payload.get("error") or payload.get("message") or "")[:200]
    return ""
