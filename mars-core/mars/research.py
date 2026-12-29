"""Policy-guarded literature search, cached full text and verifiable evidence quotes."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from mars.model_errors import account_failure

HEADERS = {"User-Agent": "MARS-research/0.1 (mailto:research-tooling@localhost)"}
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCES = {
    "engines": {"arxiv": {}, "openalex": {}, "crossref": {}, "web": {}},
    "fulltext": [],
    "on_unavailable": "continue",
}


class SearchAccountError(RuntimeError):
    """An optional search engine needs billing/account action, not retries."""


def _check_account(error):
    body = None
    if getattr(error, 'code', None) in (402, 403, 429) and hasattr(error, 'read'):
        body = error.read().decode('utf-8', 'replace')
    if account_failure(error, body=body):
        raise SearchAccountError(
            '检索服务账户余额不足、额度已用完或账户已停用：' + str(body or error)[:1000]
        ) from error


def _authorize(operation: str) -> None:
    from mars.tools import ACTIVE, Registry
    from mars import jobs

    registry = ACTIVE.get()
    directory = jobs.current_directory()
    if registry is None and directory:
        registry = Registry(json.loads((directory / 'job.json').read_text(encoding='utf-8'))['project_root'])
    if registry:
        registry.require_external(operation)


def load_sources(path: Path | None = None) -> dict[str, Any]:
    """configs/sources.yaml or MARS_SOURCES_CONFIG; without a file the four public engines are used."""
    import yaml

    path = path or Path(os.environ.get("MARS_SOURCES_CONFIG") or ROOT / "configs/sources.yaml")
    return (
        {**DEFAULT_SOURCES, **(yaml.safe_load(path.read_text(encoding="utf-8")) or {})}
        if path.is_file()
        else DEFAULT_SOURCES
    )


@functools.lru_cache(maxsize=1)
def _https_context() -> ssl.SSLContext:
    # Keep site-installed intranet roots and the public roots bundled with the Python distribution.
    context = ssl.create_default_context()
    if not os.environ.get('SSL_CERT_FILE') and not os.environ.get('SSL_CERT_DIR'):
        import certifi

        context.load_verify_locations(cafile=certifi.where())
    return context


def _get(url: str, timeout: float = 30, attempts: int = 4, *, authorize=None) -> bytes:
    """GET with backoff on rate limits and transient TLS/proxy failures."""
    for attempt in range(attempts):
        (authorize or _authorize)('http_get')
        try:
            request = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(request, timeout=timeout, context=_https_context()) as response:
                return response.read()
        except Exception as error:  # noqa: BLE001 - retried, then re-raised
            _check_account(error)
            if attempt == attempts - 1 or (getattr(error, "code", None) not in (None, 429, 500, 502, 503, 504)):
                raise
            time.sleep(3 * 2**attempt)
    raise AssertionError("unreachable")


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def arxiv(
    query: str, limit: int = 6, base_url: str = "https://export.arxiv.org/api/query", *, authorize=None
) -> list[dict[str, Any]]:
    words = [w for w in re.findall(r"[A-Za-z0-9\-]+", query) if len(w) > 2][:6]
    terms = " AND ".join(f"all:{w}" for w in words)
    data = _get(
        base_url + "?" + urllib.parse.urlencode({"search_query": terms, "max_results": limit}), authorize=authorize
    )
    ns = {"a": "http://www.w3.org/2005/Atom"}
    items = []
    for entry in ET.fromstring(data).findall("a:entry", ns):
        link = entry.findtext("a:id", "", ns)
        items.append(
            {
                "source": "arxiv",
                "title": " ".join(entry.findtext("a:title", "", ns).split()),
                "abstract": " ".join(entry.findtext("a:summary", "", ns).split()),
                "year": entry.findtext("a:published", "", ns)[:4],
                "url": link,
                "pdf_url": link.replace("/abs/", "/pdf/"),
            }
        )
    return items


def openalex(
    query: str, limit: int = 6, base_url: str = "https://api.openalex.org/works", *, authorize=None
) -> list[dict[str, Any]]:
    params = {"search": query, "per-page": limit, "mailto": "research-tooling@localhost"}  # polite pool
    data = json.loads(_get(base_url + "?" + urllib.parse.urlencode(params), authorize=authorize))
    items = []
    for work in data.get("results", []):
        inverted = work.get("abstract_inverted_index") or {}
        words = sorted(((pos, word) for word, positions in inverted.items() for pos in positions))
        location = work.get("best_oa_location") or {}
        items.append(
            {
                "source": "openalex",
                "title": work.get("display_name") or "",
                "abstract": " ".join(w for _, w in words),
                "year": str(work.get("publication_year") or ""),
                "url": work.get("doi") or work.get("id"),
                "pdf_url": location.get("pdf_url") or "",
            }
        )
    return items


def crossref(
    query: str, limit: int = 5, base_url: str = "https://api.crossref.org/works", *, authorize=None
) -> list[dict[str, Any]]:
    data = json.loads(
        _get(base_url + "?" + urllib.parse.urlencode({"query": query, "rows": limit}), authorize=authorize)
    )
    items = []
    for item in data["message"]["items"]:
        abstract = re.sub(r"<[^>]+>", " ", item.get("abstract", ""))
        items.append(
            {
                "source": "crossref",
                "title": (item.get("title") or [""])[0],
                "abstract": " ".join(abstract.split()),
                "year": str((item.get("issued", {}).get("date-parts") or [[""]])[0][0]),
                "url": "https://doi.org/" + item["DOI"],
                "pdf_url": next(
                    (link["URL"] for link in item.get("link") or []
                     if link.get("URL") and link.get("content-type") == "application/pdf"
                     and link.get("intended-application") != "similarity-checking"),
                    "",
                ),
            }
        )
    return items


def web(query: str, limit: int = 5, attempts: int = 3, *, authorize=None) -> list[dict[str, Any]]:
    """Scraping-based metasearch; unstable by nature, so retried and treated as supplementary."""
    from ddgs import DDGS

    for attempt in range(attempts):
        (authorize or _authorize)('web_search')
        try:
            results = DDGS(timeout=20).text(query, max_results=limit)
            return [
                {
                    "source": "web",
                    "title": r.get("title", ""),
                    "abstract": r.get("body", ""),
                    "year": "",
                    "url": r.get("href", ""),
                    "pdf_url": "",
                }
                for r in results
            ]
        except Exception as error:  # noqa: BLE001 - ddgs raises on blocked/empty pages; retry with backoff
            _check_account(error)
            if attempt == attempts - 1:
                raise
            time.sleep(2 * (attempt + 1))


def json_api(
    query: str, limit: int = 6, *, url: str, items: str, fields: dict[str, str], source: str, authorize=None
) -> list[dict[str, Any]]:
    """Search a configured JSON API using its URL template and dotted field mappings."""

    def pick(record: Any, path: str) -> Any:
        return (
            functools.reduce(lambda v, k: v.get(k) if isinstance(v, dict) else None, path.split("."), record)
            if path
            else record
        )

    data = json.loads(_get(url.format(query=urllib.parse.quote(query), limit=limit), authorize=authorize))
    if isinstance(data, dict) and data.get('error') and account_failure(body=data):
        raise SearchAccountError('检索服务账户不可用：' + json.dumps(data, ensure_ascii=False)[:1000])
    records = pick(data, items) or []
    return [
        {
            "source": source,
            **{
                k: str(pick(r, fields[k]) or "") if k in fields else ""
                for k in ("title", "abstract", "year", "url", "pdf_url")
            },
        }
        for r in records[:limit]
    ]


class Library:
    """Search, fetch and cache sources for one run."""

    def __init__(self, cache: Path, sources: dict[str, Any] | None = None, *, authorize=None) -> None:
        self.cache = cache
        self.cache.mkdir(parents=True, exist_ok=True)
        self.log: list[dict[str, Any]] = []
        self.sources = sources or load_sources()
        if authorize is None:
            from mars.tools import ACTIVE, Registry

            root = next((p for p in cache.parents if (p / '.mars/project.yaml').is_file()), None)
            run_dir = next((p for p in cache.parents if (p / 'contract.yaml').is_file()), None)
            registry = ACTIVE.get()
            if root and (registry is None or registry.scope.root != root):
                registry = Registry(root, params={'run_id': run_dir.name} if run_dir else None)
            authorize = registry.require_external if registry else None
        self.authorize = authorize or (lambda operation: None)

    def engines(self) -> list[tuple[str, bool, Any]]:
        """(name, is_web, search function) for every enabled engine in the source registry."""
        builtin, found = {"arxiv": arxiv, "openalex": openalex, "crossref": crossref, "web": web}, []
        for name, spec in self.sources["engines"].items():
            spec = spec or {}
            if spec.get("enabled", True) is False:
                continue
            kind = spec.get("kind", name)
            fn = (
                functools.partial(
                    json_api, url=spec["url"], items=spec.get("items", ""), fields=spec["fields"], source=name
                )
                if kind == "json"
                else functools.partial(
                    builtin[kind], **({"base_url": spec["base_url"]} if spec.get("base_url") else {})
                )
            )
            found.append((name, kind == "web", functools.partial(fn, authorize=self.authorize)))
        return found

    def search(
        self, paper_queries: list[str], web_queries: list[str], *, per_query: int | None = None
    ) -> list[dict[str, Any]]:
        self.authorize('search_papers')
        failures = {}

        def run(name: str, fn: Any, query: str) -> list[dict[str, Any]]:
            from mars.activity import Action, current

            path = next((p for p in self.cache.parents if (p / 'contract.yaml').is_file()), current())
            activity = Action(
                path,
                {'zh': f'在 {name} 检索 {query}', 'en': f'Searching {name} for {query}'},
                inputs={'query': query, 'engine': name},
                tag='step1.sources',
            )
            try:
                self.authorize(name)
                found = fn(query, limit=min(per_query, 100)) if per_query else fn(query)
                activity.finish(found)
                failures[name] = 0
                self.log.append({"engine": name, "query": query, "hits": len(found)})
                return [{**item, "query": query} for item in found]
            except PermissionError:
                activity.finish(error='外部调研已关闭')
                raise
            except Exception as error:  # noqa: BLE001 - one engine failing must not stop research
                activity.finish(error=str(error))
                account = isinstance(error, SearchAccountError)
                failures[name] = (
                    int(self.sources.get('max_failed_queries', 1)) if account else failures.get(name, 0) + 1
                )
                code = getattr(error, 'code', None)
                self.log.append(
                    {
                        "engine": name,
                        "query": query,
                        "error": f"{type(error).__name__}: {error}"[:300],
                        'cause': 'account_error'
                        if account
                        else 'rate_limit'
                        if code == 429
                        else 'unreachable'
                        if code is None
                        else 'http_error',
                    }
                )
                return []

        def engine_queue(
            engine: tuple[str, bool, Any],
        ) -> list[dict[str, Any]]:  # one engine at a time, politely spaced
            name, is_web, fn = engine
            found = []
            for query in web_queries if is_web else paper_queries:
                if failures.get(name, 0) >= int(self.sources.get('max_failed_queries', 1)):
                    self.log.append(
                        {'engine': name, 'query': query, 'skipped': True, 'reason': '该引擎连续失败，本次检索停用'}
                    )
                    continue
                found += run(name, fn, query)
                if failures.get(name, 0) < int(self.sources.get('max_failed_queries', 1)):
                    time.sleep(1.0)
            return found

        engines = self.engines()
        with ThreadPoolExecutor(max_workers=max(1, len(engines))) as pool:
            results = [item for batch in pool.map(engine_queue, engines) for item in batch]
        unique: dict[str, dict[str, Any]] = {}
        for item in results:
            key = _norm_title(item["title"])
            if not key:
                continue
            previous = unique.get(key, {})
            best = item if len(item.get("abstract", "")) > len(previous.get("abstract", "")) or not previous else previous
            unique[key] = {**best, "pdf_url": best.get("pdf_url") or item.get("pdf_url") or previous.get("pdf_url") or ""}
        items = list(unique.values())
        for index, item in enumerate(items):
            item["id"] = f"S{index:03d}"
        return items

    def fetch(self, item: dict[str, Any], *, require_full_text: bool = False) -> str:
        """Full text when reachable (arXiv/OA PDF or web page); otherwise the abstract only."""
        self.authorize('read_pdf')
        url = item.get("url") or item.get("pdf_url") or ""
        key = hashlib.sha256(url.encode()).hexdigest()[:16]
        cached = self.cache / f"{key}.txt"
        fulltext_marker = cached.with_suffix(".fulltext")
        # Earlier caches used the download URL. A DOI should also find a paper supplied from an author's repository.
        for address in dict.fromkeys([url, item.get("pdf_url") or url]):
            prior = self.cache / (hashlib.sha256(address.encode()).hexdigest()[:16] + ".txt")
            if prior.is_file() and (prior.with_suffix(".fulltext").is_file() or not require_full_text):
                text = prior.read_text(encoding="utf-8")
                item["full_text"] = prior.with_suffix(".fulltext").is_file() or (
                    not require_full_text and len(text) > len(item.get("title", "")) + len(item.get("abstract", "")) + 200
                )
                return text
        text = ""
        try:
            item["pdf_url"] = item.get("pdf_url") or self.fulltext_url(item)
            if item.get("pdf_url"):
                import fitz  # PyMuPDF

                data = _get(item["pdf_url"], timeout=60, authorize=self.authorize)
                with fitz.open(stream=data, filetype="pdf") as doc:
                    text = "\n".join(page.get_text() for page in doc)
            elif item.get("source") == "web" and url:
                import trafilatura

                text = (
                    trafilatura.extract(_get(url, timeout=30, authorize=self.authorize).decode("utf-8", "replace"))
                    or ""
                )
        except PermissionError:
            raise
        except Exception as error:  # noqa: BLE001 - unreachable full text falls back to the abstract
            self.log.append({"fetch": url, "error": f"{type(error).__name__}: {error}"[:300]})
        if len(text) < 500:
            text = f"{item.get('title', '')}\n\n{item.get('abstract', '')}"
            item["full_text"] = False
        else:
            item["full_text"] = True
        cached.write_text(text, encoding="utf-8")
        if item["full_text"]:
            fulltext_marker.touch()
        return text

    def fulltext_url(self, item: dict[str, Any]) -> str:
        """Resolve a DOI to a configured subscription PDF URL using the landing URL's regex groups."""
        self.authorize('fulltext_resolve')
        doi = re.search(r"10\.\d{4,9}/[^\s?#]+", item.get("url") or "")
        for rule in self.sources.get("fulltext") or []:
            if doi and doi.group(0).lower().startswith(rule["doi_prefix"].lower()):
                request = urllib.request.Request(rule["resolve"].format(doi=doi.group(0)), headers=HEADERS)
                self.authorize('fulltext_resolve')
                with urllib.request.urlopen(request, timeout=30, context=_https_context()) as response:
                    found = re.search(rule["match"], response.url)
                if found:
                    return rule["pdf_url"].format(*found.groups(), doi=doi.group(0))
        return ""


LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}


def _normalize(text: str) -> str:
    """PDF-robust form: NFKC, ligatures expanded, hyphenated line breaks joined, only lowercase letters/digits kept."""
    import unicodedata

    text = unicodedata.normalize("NFKC", text)
    for key, value in LIGATURES.items():
        text = text.replace(key, value)
    text = re.sub(r"-\s*\n\s*", "", text)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text.lower())


def quote_found(quote: str, text: str, coverage: float = 0.9) -> bool:
    """Require a contiguous normalized verbatim match, allowing PDF extraction loss up to 1-coverage."""
    from difflib import SequenceMatcher

    q, t = _normalize(quote), _normalize(text)
    if len(q) < 25:
        return False
    if q in t:
        return True
    match = SequenceMatcher(None, q, t, autojunk=False).find_longest_match(0, len(q), 0, len(t))
    return match.size >= coverage * len(q)
