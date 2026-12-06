from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass

USER_AGENT = "Mozilla/5.0 (compatible; personal-stock-watcher/1.0)"
TIMEOUT_SECONDS = 15


class FetchError(Exception):
    pass


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    content_type: str
    etag: str | None


class HttpFetcher:
    def get(self, url: str, etag: str | None = None) -> Response:
        headers = {"User-Agent": USER_AGENT}
        if etag:
            headers["If-None-Match"] = etag
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:
                return Response(
                    status=res.status,
                    body=res.read(),
                    content_type=res.headers.get("Content-Type", ""),
                    etag=res.headers.get("ETag"),
                )
        except urllib.error.HTTPError as e:
            # 304 や 404 も判定材料なので例外にせず呼び出し側に返す
            return Response(
                status=e.code,
                body=b"",
                content_type=e.headers.get("Content-Type", "") if e.headers else "",
                etag=e.headers.get("ETag") if e.headers else None,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FetchError(f"{url}: {e}") from e
