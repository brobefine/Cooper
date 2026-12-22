#!/usr/bin/env python3
"""Static pre-generated AI insights builder for Cooper.

Fetches popular/top-rated/trending TMDB catalog entries (directly via
TMDB_API_KEY or via Cooper Cloudflare Worker COOPER_API_URL + COOPER_API_TOKEN),
grounds spoilers with the real Plot/Сюжет section from Wikipedia when available,
generates compact versioned JSON cards via any OpenAI-compatible Chat
Completions endpoint (default: Google Gemini), and writes sharded static files
suitable for serving over GitHub raw / jsDelivr CDN with zero user API keys and
zero client-side VPN requirements.

Output layout:
  <out-dir>/ai/{lang}/{movie|tv}/{id // 1000}/{id}.json
  <out-dir>/ai/moods.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
TMDB_API_BASE = "https://api.themoviedb.org/3"
DEFAULT_AI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_AI_MODEL = "gemini-3.5-flash-lite"

ALLOWED_MOODS = [
    "atmospheric",
    "bleak",
    "cozy",
    "cyberpunk",
    "dark",
    "emotional",
    "epic",
    "feel-good",
    "gritty",
    "heartwarming",
    "intense",
    "melancholic",
    "mind-bending",
    "mysterious",
    "nostalgic",
    "philosophical",
    "satirical",
    "slow-burn",
    "suspenseful",
    "visceral",
    "whimsical",
]

PLOT_SECTION_RE = re.compile(
    r"(?ms)^==\s*(?:Plot|Plot summary|Synopsis|Story|Сюжет|Содержание|Краткое содержание)\s*==\s*\n(.*?)(?=^==[^=]|\Z)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TmdbClient:
    api_key: str = ""
    worker_url: str = ""
    worker_token: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.api_key or (self.worker_url and self.worker_token))

    @property
    def mode(self) -> str:
        return "direct-tmdb" if self.api_key else "cooper-worker"

    def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        query: dict[str, str] = {}
        headers: dict[str, str] = {}
        if params:
            query.update(params)
        if self.api_key:
            query["api_key"] = self.api_key
            base = TMDB_API_BASE
        else:
            base = f"{self.worker_url.rstrip('/')}/tmdb"
            headers["X-Cooper-Token"] = self.worker_token
        qs = urllib.parse.urlencode(query)
        url = f"{base}{path}?{qs}" if qs else f"{base}{path}"
        return http_json(url, headers=headers, timeout=25.0)


def _read_error_snippet(exc: urllib.error.HTTPError, limit: int = 240) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="replace").strip()
        raw = " ".join(raw.split())
        return raw[:limit]
    except Exception:
        return ""


def http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
    retries: int = 2,
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"User-Agent": "Cooper-AI-Data-Bot/1.0 (https://github.com/brobefine/Cooper)"}
    if payload is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)

    attempt = 0
    while True:
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                backoff = 5.0 * (2**attempt) if exc.code == 429 else 2.0 * (attempt + 1)
                print(
                    f"[retry] HTTP {exc.code}, sleeping {backoff:.1f}s "
                    f"(attempt {attempt + 1}/{retries})...",
                    file=sys.stderr,
                )
                time.sleep(backoff)
                attempt += 1
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries:
                backoff = 2.0 * (attempt + 1)
                time.sleep(backoff)
                attempt += 1
                continue
            raise


def _query_wikipedia_plot(wiki_lang: str, query_title: str, year: str, kind: str) -> str:
    if not query_title:
        return ""
    api = f"https://{wiki_lang}.wikipedia.org/w/api.php"
    kind_word = (
        ("фильм" if kind == "movie" else "сериал")
        if wiki_lang == "ru"
        else ("film" if kind == "movie" else "TV series")
    )
    search_query = f'"{query_title}" {year} {kind_word}'.strip()
    try:
        search_url = f"{api}?{urllib.parse.urlencode({'action': 'query', 'list': 'search', 'srsearch': search_query, 'srlimit': '3', 'format': 'json'})}"
        search_res = http_json(search_url, timeout=10.0, retries=1)
        hits = (search_res.get("query") or {}).get("search") or []
        if not hits:
            return ""

        norm_target = re.sub(r"[^a-zа-яё0-9]+", "", query_title.lower())
        best_title = ""
        for hit in hits:
            page_title = str(hit.get("title") or "")
            norm_page = re.sub(r"[^a-zа-яё0-9]+", "", page_title.lower())
            if norm_target and (norm_target in norm_page or norm_page in norm_target):
                best_title = page_title
                break
        if not best_title:
            best_title = str(hits[0].get("title") or "")
        if not best_title:
            return ""

        extract_url = f"{api}?{urllib.parse.urlencode({'action': 'query', 'prop': 'extracts', 'explaintext': '1', 'redirects': '1', 'titles': best_title, 'format': 'json'})}"
        extract_res = http_json(extract_url, timeout=12.0, retries=1)
        pages = (extract_res.get("query") or {}).get("pages") or {}
        for page in pages.values():
            text = str(page.get("extract") or "")
            if not text:
                continue
            match = PLOT_SECTION_RE.search(text)
            if match:
                plot = re.sub(r"\n{3,}", "\n\n", match.group(1)).strip()
                if len(plot) >= 180:
                    return plot[:4200]
    except Exception:
        return ""
    return ""


def fetch_wikipedia_plot(
    *,
    title: str,
    original_title: str,
    year: str,
    kind: str,
    lang: str,
) -> str:
    """Fetch a factual Plot/Сюжет section from Wikipedia (ru/en fallback)."""
    attempts: list[tuple[str, str]] = []
    if lang == "ru":
        attempts.append(("ru", title))
        attempts.append(("en", original_title or title))
    else:
        attempts.append(("en", original_title or title))
        if title and title != original_title:
            attempts.append(("en", title))
    for wiki_lang, q in attempts:
        plot = _query_wikipedia_plot(wiki_lang, q, year, kind)
        if plot:
            return plot
    return ""


def collect_catalog_candidates(
    tmdb: TmdbClient,
    *,
    pages: int = 2,
    include_series: bool = True,
) -> list[tuple[str, int]]:
    """Collect deduplicated (kind, tmdb_id) tuples from TMDB discovery feeds."""
    endpoints = [
        ("movie", "/trending/movie/week"),
        ("movie", "/movie/popular"),
        ("movie", "/movie/top_rated"),
    ]
    if include_series:
        endpoints.extend(
            [
                ("tv", "/trending/tv/week"),
                ("tv", "/tv/popular"),
                ("tv", "/tv/top_rated"),
            ]
        )

    seen: set[tuple[str, int]] = set()
    ordered: list[tuple[str, int]] = []
    for kind, ep in endpoints:
        for page in range(1, pages + 1):
            try:
                body = tmdb.get(ep, {"page": str(page), "language": "en-US"})
            except Exception as exc:
                print(f"[warn] TMDB {ep} p{page} failed: {exc}", file=sys.stderr)
                continue
            for item in body.get("results", []):
                tid = item.get("id")
                if isinstance(tid, int) and (kind, tid) not in seen:
                    seen.add((kind, tid))
                    ordered.append((kind, tid))
    return ordered


def _is_released(release_date: str) -> bool:
    if len(release_date) < 10:
        return False
    try:
        rel = dt.date.fromisoformat(release_date[:10])
        return rel <= dt.date.today()
    except ValueError:
        return False


def fetch_title_context(
    tmdb: TmdbClient,
    kind: str,
    tmdb_id: int,
    lang: str,
) -> dict[str, Any]:
    locale = "ru-RU" if lang == "ru" else "en-US"
    details = tmdb.get(
        f"/{kind}/{tmdb_id}",
        {"language": locale, "append_to_response": "credits,recommendations,reviews"},
    )
    title = (details.get("title") or details.get("name") or "").strip()
    original_title = (
        details.get("original_title") or details.get("original_name") or title
    ).strip()
    release = details.get("release_date") or details.get("first_air_date") or ""
    year = release[:4] if len(release) >= 4 else ""
    genres = [g.get("name", "") for g in details.get("genres", []) if g.get("name")]
    overview = (details.get("overview") or "").strip()

    # Fallback to English overview if Russian TMDB overview is missing.
    if not overview and lang != "en":
        try:
            en_details = tmdb.get(f"/{kind}/{tmdb_id}", {"language": "en-US"})
            overview = (en_details.get("overview") or "").strip()
            if not title:
                title = (en_details.get("title") or en_details.get("name") or "").strip()
        except Exception:
            pass

    recs = []
    for r in (details.get("recommendations") or {}).get("results", [])[:8]:
        rid = r.get("id")
        if isinstance(rid, int):
            r_kind = "series" if kind == "tv" else "movie"
            recs.append(f"tmdb-{r_kind}-{rid}")

    reviews = []
    for rev in (details.get("reviews") or {}).get("results", [])[:4]:
        content = (rev.get("content") or "").strip()
        if content:
            reviews.append(content[:450])

    released = _is_released(release)
    wiki_plot = (
        fetch_wikipedia_plot(
            title=title,
            original_title=original_title,
            year=year,
            kind=kind,
            lang=lang,
        )
        if released
        else ""
    )

    return {
        "id": tmdb_id,
        "kind": kind,
        "title": title,
        "original_title": original_title,
        "release_date": release,
        "is_released": released,
        "year": year,
        "genres": genres,
        "overview": overview,
        "wikipedia_plot": wiki_plot,
        "vote_average": details.get("vote_average", 0.0),
        "reviews_sample": reviews,
        "tmdb_recommendations": recs,
    }


def _strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def generate_insight_card(
    *,
    ai_base_url: str,
    ai_api_key: str,
    ai_model: str,
    context: dict[str, Any],
    lang: str,
) -> dict[str, Any]:
    language_name = "Russian" if lang == "ru" else "English"
    system_prompt = (
        "You are an editorial cinema analyst for the Cooper media center. "
        "Return ONLY valid JSON matching the exact schema requested. "
        "Be concrete, factual, concise, and never include markdown fences. "
        "Never pad with vague filler or generic thematic clichés."
    )
    user_prompt = (
        f"Write editorial insights in {language_name} for:\n"
        f"{json.dumps(context, ensure_ascii=False)}\n\n"
        "Return a single JSON object with keys:\n"
        '- "hook": string (1-2 crisp spoiler-free sentences describing premise, tone, and appeal)\n'
        f'- "moods": array of 2-4 lowercase tags chosen strictly from {json.dumps(ALLOWED_MOODS)}\n'
        '- "audience_consensus": string (2-3 sentences summarizing real viewer & critic reception)\n'
        '- "pros": array of 2-3 short concrete strengths (<= 8 words each)\n'
        '- "cons": array of 1-2 short concrete caveats (<= 8 words each)\n'
        '- "breakdown_spoiler": string — a CONCRETE, chronological full-plot retelling WITH SPOILERS '
        "(5-8 sentences): name the main characters, retell what actually happens from beginning through "
        "the main twist/climax, and explicitly explain the EXACT ending (who wins, who dies/betrays, "
        "how the conflict resolves). Use `wikipedia_plot` when provided, or your factual knowledge if the "
        "film/series is already released and you know the real plot. STRICTLY FORBIDDEN: vague abstract "
        "fluff like 'explores themes of fate/humanity' or speculation. If `is_released` is false OR the "
        'actual plot & ending are genuinely unknown/unreleased, return an empty string "" for "breakdown_spoiler".\n'
    )

    endpoint = f"{ai_base_url.rstrip('/')}/chat/completions"
    body = http_json(
        endpoint,
        method="POST",
        headers={"Authorization": f"Bearer {ai_api_key}"},
        payload={
            "model": ai_model,
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        },
        timeout=60.0,
    )
    content = _strip_markdown_fences(body["choices"][0]["message"]["content"])
    parsed = json.loads(content)

    raw_moods = [
        str(m).strip().lower()
        for m in parsed.get("moods", [])
        if str(m).strip().lower() in ALLOWED_MOODS
    ]
    moods = list(dict.fromkeys(raw_moods))[:4]

    breakdown = str(parsed.get("breakdown_spoiler", "")).strip()
    if not context.get("is_released"):
        breakdown = ""

    card = {
        "v": SCHEMA_VERSION,
        "id": context["id"],
        "kind": context["kind"],
        "lang": lang,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hook": str(parsed.get("hook", "")).strip(),
        "moods": moods,
        "audience_consensus": str(parsed.get("audience_consensus", "")).strip(),
        "pros": [str(x).strip() for x in parsed.get("pros", []) if str(x).strip()][:3],
        "cons": [str(x).strip() for x in parsed.get("cons", []) if str(x).strip()][:2],
        "breakdown_spoiler": breakdown,
        "kindred_ids": context["tmdb_recommendations"][:6],
    }
    if not card["hook"] and not card["audience_consensus"]:
        raise ValueError("AI response missing both hook and audience_consensus")
    return card


def is_fresh(path: Path, max_age_days: int) -> bool:
    if max_age_days <= 0 or not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ts_raw = data.get("updated_at")
        if not ts_raw:
            return False
        updated = dt.datetime.strptime(ts_raw, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=dt.timezone.utc
        )
        age = dt.datetime.now(dt.timezone.utc) - updated
        return age.days < max_age_days and data.get("v") == SCHEMA_VERSION
    except Exception:
        return False


def rebuild_mood_index(ai_root: Path) -> None:
    """Aggregate normalized mood tags across all generated JSON cards."""
    by_id: dict[str, list[str]] = {}
    for lang in ("en", "ru"):
        lang_dir = ai_root / lang
        if not lang_dir.exists():
            continue
        for json_file in lang_dir.rglob("*.json"):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            tid = data.get("id")
            kind = data.get("kind")
            moods = data.get("moods") or []
            if not isinstance(tid, int) or kind not in ("movie", "tv") or not moods:
                continue
            media_id = f"tmdb-{'series' if kind == 'tv' else 'movie'}-{tid}"
            existing = by_id.setdefault(media_id, [])
            for tag in moods:
                clean = str(tag).strip().lower()
                if clean and clean not in existing:
                    existing.append(clean)

    index_payload = {
        "v": SCHEMA_VERSION,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "by_id": dict(sorted(by_id.items())),
    }
    out_file = ai_root / "moods.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(
        json.dumps(index_payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"[ok] Rebuilt {out_file} ({len(by_id)} titles)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Cooper static AI insights JSON.")
    parser.add_argument("--out-dir", default="ai_output", help="Root output directory")
    parser.add_argument("--langs", default="en,ru", help="Comma-separated languages (en,ru)")
    parser.add_argument("--limit", type=int, default=40, help="Max new cards per run")
    parser.add_argument("--pages", type=int, default=3, help="TMDB discovery pages per feed")
    parser.add_argument("--max-age-days", type=int, default=90, help="Refresh interval")
    parser.add_argument("--delay", type=float, default=1.5, help="Seconds between AI calls")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate existing cards even if they are fresh",
    )
    parser.add_argument(
        "--rebuild-index-only",
        action="store_true",
        help="Only rebuild ai/moods.json from existing cards",
    )
    args = parser.parse_args()

    ai_root = Path(args.out_dir) / "ai"
    if args.rebuild_index_only:
        rebuild_mood_index(ai_root)
        return 0

    tmdb = TmdbClient(
        api_key=os.environ.get("TMDB_API_KEY", "").strip(),
        worker_url=os.environ.get("COOPER_API_URL", "").strip(),
        worker_token=os.environ.get("COOPER_API_TOKEN", "").strip(),
    )
    ai_key = os.environ.get("AI_API_KEY", "").strip()
    ai_base = os.environ.get("AI_API_BASE_URL", "").strip() or DEFAULT_AI_BASE
    ai_model = os.environ.get("AI_MODEL", "").strip() or DEFAULT_AI_MODEL

    if not tmdb.configured:
        print(
            "Error: set TMDB_API_KEY or both COOPER_API_URL and COOPER_API_TOKEN.",
            file=sys.stderr,
        )
        return 2
    if not ai_key:
        print("Error: AI_API_KEY environment variable is required.", file=sys.stderr)
        return 2

    langs = [x.strip().lower() for x in args.langs.split(",") if x.strip() in ("en", "ru")]
    if not langs:
        print("Error: --langs must include at least one of en,ru.", file=sys.stderr)
        return 2

    max_age = 0 if args.force else args.max_age_days
    print(
        f"[info] TMDB source={tmdb.mode}; AI model={ai_model}; "
        f"langs={','.join(langs)}; limit={args.limit}; pages={args.pages}; force={args.force}"
    )

    candidates = collect_catalog_candidates(tmdb, pages=args.pages)
    print(f"[info] Discovered {len(candidates)} candidate titles")
    if not candidates:
        print("[error] No candidate titles fetched from TMDB.", file=sys.stderr)
        return 1

    generated = 0
    skipped_fresh = 0
    failed = 0
    consecutive_errors = 0

    for kind, tmdb_id in candidates:
        if generated >= args.limit:
            break
        for lang in langs:
            if generated >= args.limit:
                break
            shard = tmdb_id // 1000
            target = ai_root / lang / kind / str(shard) / f"{tmdb_id}.json"
            if is_fresh(target, max_age):
                skipped_fresh += 1
                continue
            try:
                ctx = fetch_title_context(tmdb, kind, tmdb_id, lang)
                if not ctx["title"] or not ctx["overview"]:
                    continue
                card = generate_insight_card(
                    ai_base_url=ai_base,
                    ai_api_key=ai_key,
                    ai_model=ai_model,
                    context=ctx,
                    lang=lang,
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    json.dumps(card, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
                generated += 1
                consecutive_errors = 0
                wiki_tag = "wiki" if ctx["wikipedia_plot"] else "no-wiki"
                spoiler_tag = "spoiler" if card["breakdown_spoiler"] else "no-spoiler"
                print(
                    f"[ok] ({generated}/{args.limit}) {lang}/{kind}/{tmdb_id} "
                    f"[{wiki_tag},{spoiler_tag}]: {ctx['title']}"
                )
                if args.delay > 0:
                    time.sleep(args.delay)
            except urllib.error.HTTPError as exc:
                failed += 1
                consecutive_errors += 1
                snippet = _read_error_snippet(exc)
                print(
                    f"[warn] HTTP {exc.code} for {lang}/{kind}/{tmdb_id}: {snippet}",
                    file=sys.stderr,
                )
                if exc.code == 429:
                    print("[warn] Rate limited — stopping batch cleanly.", file=sys.stderr)
                    rebuild_mood_index(ai_root)
                    return 0
                if exc.code in (401, 403):
                    print("[error] Authentication/permission error — aborting.", file=sys.stderr)
                    if generated > 0:
                        rebuild_mood_index(ai_root)
                    return 1
            except Exception as exc:
                failed += 1
                consecutive_errors += 1
                print(f"[warn] Failed {lang}/{kind}/{tmdb_id}: {exc}", file=sys.stderr)

            if consecutive_errors >= 8:
                print("[error] Too many consecutive errors — aborting batch.", file=sys.stderr)
                if generated > 0:
                    rebuild_mood_index(ai_root)
                return 1

    rebuild_mood_index(ai_root)
    print(
        f"[done] generated={generated}, skipped_fresh={skipped_fresh}, failed={failed}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
