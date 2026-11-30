#!/usr/bin/env python3
"""Fresh web search for Pega (Nanobot version) via DuckDuckGo.

No API key needed. Returns fresh results with titles, links and snippets
as JSON so the agent can cite them instead of guessing.

Usage:
  python3 tools/pega_search.py "پرس و جو" [--n 8]
  python3 tools/pega_search.py "query" --n 5 --timelimit d   # d/w/m/y
"""

from __future__ import annotations

import argparse
import json


def search(query: str, n: int = 8, timelimit: str | None = None) -> list[dict]:
    """Fresh web search. Tries the `ddgs` backends first (lite → html →
    auto); if every backend fails — e.g. the sandbox egress proxy blocks
    them — falls back to a direct httpx scrape of DuckDuckGo's HTML
    endpoint, then to a Bing HTML scrape. Raises only if all paths fail.
    """
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS  # type: ignore[no-redef]
    kwargs: dict = {"max_results": n}
    if timelimit:
        kwargs["timelimit"] = timelimit
    last_error: Exception | None = None
    for backend in ("lite", "html", "auto"):
        try:
            with DDGS() as ddgs:
                results = [
                    {"title": r.get("title", ""), "url": r.get("href", ""),
                     "snippet": r.get("body", "")}
                    for r in ddgs.text(query, backend=backend, **kwargs)
                ]
            if results:
                return results
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    for fallback in (_search_ddg_html, _search_bing_html):
        try:
            results = fallback(query, n, timelimit)
            if results:
                return results
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    raise RuntimeError(f"all search backends failed: {last_error}")


def _search_ddg_html(query: str, n: int = 8, timelimit: str | None = None) -> list[dict]:
    """Minimal DuckDuckGo HTML scrape via plain httpx (no ddgs dependency).

    Parses the result links (a.result__a) and snippets (a.result__snippet)
    from https://html.duckduckgo.com/html/ with the stdlib HTMLParser.
    """
    import html as html_mod
    from html.parser import HTMLParser

    import httpx

    params = {"q": query}
    if timelimit in ("d", "w", "m", "y"):
        params["df"] = timelimit
    with httpx.Client(timeout=25, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                                             "AppleWebKit/537.36 (KHTML, like Gecko) "
                                             "Chrome/120.0 Safari/537.36"}) as client:
        resp = client.get("https://html.duckduckgo.com/html/", params=params)
        resp.raise_for_status()
        page = resp.text

    class _Parser(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.results: list[dict] = []
            self._cur: dict | None = None
            self._in_a = False
            self._in_snip = False

        def handle_starttag(self, tag: str, attrs: list) -> None:
            attrs_d = dict(attrs)
            cls = attrs_d.get("class", "")
            if tag == "a" and "result__a" in cls:
                self._cur = {"title": "", "url": attrs_d.get("href", ""), "snippet": ""}
                self._in_a = True
            elif tag == "a" and "result__snippet" in cls:
                self._in_snip = True

        def handle_endtag(self, tag: str) -> None:
            if tag == "a" and self._in_a:
                self._in_a = False
            elif tag == "a" and self._in_snip:
                self._in_snip = False
                if self._cur:
                    self.results.append(self._cur)
                    self._cur = None

        def handle_data(self, data: str) -> None:
            if self._in_a and self._cur is not None:
                self._cur["title"] += data.strip()
            elif self._in_snip and self._cur is not None:
                self._cur["snippet"] += data.strip()

    parser = _Parser()
    parser.feed(page)
    out = []
    for r in parser.results[:n]:
        url = r["url"]
        # DDG wraps links as /l/?uddg=<urlencoded>; unwrap to the real URL.
        if url.startswith("//duckduckgo.com/l/?uddg=") or "uddg=" in url:
            from urllib.parse import parse_qs, unquote, urlparse

            qs = parse_qs(urlparse(url).query)
            if qs.get("uddg"):
                url = unquote(qs["uddg"][0])
        out.append({"title": html_mod.unescape(r["title"]),
                    "url": url, "snippet": html_mod.unescape(r["snippet"])})
    return out


def _search_bing_html(query: str, n: int = 8, timelimit: str | None = None) -> list[dict]:
    """Bing HTML scrape via plain httpx.

    Parses <li class="b_algo"> blocks: the <h2><a> title/link and the
    <div class="b_caption"><p> snippet. Bing wraps result links as
    /ck/a?... — each is resolved to its real destination with one quick
    HEAD request (failure keeps the wrapped link, which still redirects
    in a browser). Timelimit maps to Bing's qft filter (day/week/month).
    """
    import html as html_mod
    import re

    import httpx

    params: dict = {"q": query}
    if timelimit in ("d", "w", "m"):
        params["qft"] = f"interval={ {'d': 1, 'w': 7, 'm': 30}[timelimit] }"
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                             "AppleWebKit/537.36 (KHTML, like Gecko) "
                             "Chrome/120.0 Safari/537.36"}
    with httpx.Client(timeout=25, follow_redirects=True, headers=headers) as client:
        resp = client.get("https://www.bing.com/search", params=params)
        resp.raise_for_status()
        page = resp.text
        out: list[dict] = []
        for block in re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', page, re.S)[:n]:
            m = re.search(r'<h2><a[^>]*href="([^"]+)"[^>]*>(.*?)</a></h2>', block, re.S)
            if not m:
                continue
            url = html_mod.unescape(m.group(1))
            title = html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
            snip = re.search(r'<div class="b_caption"[^>]*>\s*<p>(.*?)</p>', block, re.S)
            snippet = html_mod.unescape(re.sub(r"<[^>]+>", "", snip.group(1))).strip() if snip else ""
            if url.startswith("https://www.bing.com/ck/a"):
                try:
                    head = client.head(url, timeout=10, follow_redirects=True)
                    if str(head.url).startswith("http"):
                        url = str(head.url)
                except Exception:  # noqa: BLE001
                    pass
            out.append({"title": title, "url": url, "snippet": snippet})
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("query")
    p.add_argument("--n", type=int, default=8)
    p.add_argument("--timelimit", default=None, help="d, w, m or y (fresh results)")
    args = p.parse_args()
    try:
        results = search(args.query, n=args.n, timelimit=args.timelimit)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "query": args.query, "results": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
