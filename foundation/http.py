"""Small JSON transport. Credentials belong exclusively to the fantasy host."""
import gzip
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
FANTASY = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba"


class SourceError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fantasy_cookie(path=Path(".env")):
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() in {"SWID", "ESPN_S2"}:
                values[key.strip()] = value.strip().strip("\"'")
    s2, swid = (os.environ.get(k, values.get(k)) for k in ("ESPN_S2", "SWID"))
    if not (s2 or swid):
        return {}
    if not (s2 and swid) or any(c in s2 + swid for c in ";\r\n"):
        raise SourceError("Set both valid ESPN_S2 and SWID cookie values locally")
    return {"Cookie": f"espn_s2={s2}; SWID={swid}"}


def fetch(url, headers=None, *, timeout=25, attempts=3):
    headers = headers or {}
    if "Cookie" in headers and not url.startswith(FANTASY + "/"):
        raise SourceError("Invalid cookie destination")
    req = Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                "User-Agent": "nba-fantasy-eagles/1", **headers})
    for attempt in range(attempts):
        try:
            with build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
                data = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return json.loads(data)
        except HTTPError as exc:
            code = exc.code
            if code in (401, 403):
                raise SourceError(f"{urlsplit(url).hostname} denied access (HTTP {code})") from None
            if code != 429 and code < 500 or attempt == attempts - 1:
                raise SourceError(f"HTTP {code} at {urlsplit(url).path}") from None
            delay = exc.headers.get("Retry-After", "")
            if delay.isdigit() and int(delay) > 60:
                raise SourceError("Source requested a longer retry interval") from None
            time.sleep(int(delay) if delay.isdigit() else 2 ** attempt)
        except (URLError, TimeoutError, ConnectionError) as exc:
            if attempt == attempts - 1:
                raise SourceError(f"{type(exc).__name__} contacting {urlsplit(url).hostname}") from None
            time.sleep(2 ** attempt)
