"""Real photos of a named person or place from Wikimedia (KRI-1763).

A wrong face is the worst outcome, so a name matches a Wikidata entry exactly or returns nothing,
and photos come only from files tied to that entry, never from a text search of Commons. Only the
name is sent to Wikimedia, and this module does not log it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import httpx
import structlog
from pydantic import BaseModel

from app.config import settings
from app.text_fold import loose_text, loose_words

log = structlog.get_logger()

USER_AGENT = "Kria/1.0 (https://usekria.com)"
WIKIDATA = "www.wikidata.org"
COMMONS = "commons.wikimedia.org"
DEADLINE_S = 8.0
CACHE_TTL_S = 24 * 3600
CACHE_PREFIX = "kria:photo-options:v1:"
MAX_OPTIONS = 8
MAX_ENTITIES = 3
# Wikimedia's standard thumbnail widths.
THUMB_WIDTH = 330
PHOTO_WIDTH = 1280
SEARCH_LANGUAGES = ("en", "de", "tr")
LABEL_LANGUAGES = "en|de|tr|mul"
SEARCH_LIMIT = 10
FILE_LIMIT = 30
# A single word is usually a first name; only someone covered this widely is known by one.
SINGLE_WORD_MIN_SITELINKS = 50
HUMAN = "Q5"
MIME_TYPES = frozenset({"image/jpeg", "image/png"})


class PhotoOption(BaseModel):
    id: str
    thumb_url: str
    photo_url: str
    width: int
    height: int
    year: int | None
    entity: str


class PhotoOptionsResponse(BaseModel):
    name: str
    options: list[PhotoOption]


class WikimediaError(Exception):
    """Wikimedia answered, but with an error."""


def _map(parent: dict, key: str) -> dict:
    """A nested object; PHP writes an empty one as an empty list."""
    return parent.get(key) or {}


async def _query(client: httpx.AsyncClient, host: str, **params) -> dict:
    reply = await client.get(f"https://{host}/w/api.php", params={**params, "format": "json"})
    reply.raise_for_status()
    body = reply.json()
    if not isinstance(body, dict) or "error" in body:
        raise WikimediaError
    return body


def _values(entity: dict, prop: str) -> list[tuple[object, dict]]:
    """(value, statement) for a property's current statements, preferred ones alone if any."""
    statements = [
        row for row in _map(entity, "claims").get(prop, []) if row.get("rank") != "deprecated"
    ]
    preferred = [row for row in statements if row.get("rank") == "preferred"]
    return [
        (row["mainsnak"]["datavalue"]["value"], row)
        for row in preferred or statements
        if "datavalue" in row.get("mainsnak", {})
    ]


ROLE_WORD = re.compile(
    r"player|footballer|manager|coach|singer|actor|actress|president|futbolcu|oyuncu|teknik",
    re.IGNORECASE,
)


def _matches(entity: dict, wanted: str, kind: str) -> bool:
    by_language = _map(entity, "labels")
    labels = {loose_text(row["value"]) for row in by_language.values()}
    # The name the entry goes by. A translated label can be just a first name.
    primary = {
        loose_text(by_language[code]["value"]) for code in ("en", "mul") if code in by_language
    }
    aliases = {
        loose_text(row["value"]) for rows in _map(entity, "aliases").values() for row in rows
    }
    human = any(
        isinstance(value, dict) and value.get("id") == HUMAN for value, _ in _values(entity, "P31")
    )
    if kind == "place":
        if human or not _values(entity, "P625"):
            return False
    elif not human:
        return False
    # One word is as likely a first name or a common noun as a name of its own.
    if len(wanted.split()) == 1:
        # A place is also asked for by its name in the speaker's language.
        names = labels | aliases if kind == "place" else primary
        return wanted in names and len(entity.get("sitelinks", {})) >= SINGLE_WORD_MIN_SITELINKS
    return wanted in labels | aliases


async def _entities(client: httpx.AsyncClient, name: str, kind: str) -> list[dict]:
    """The entries this exact name means, most widely covered first.

    One language at a time: Wikimedia refuses bursts, and the first usually answers."""
    wanted = loose_text(name)
    seen: set[str] = set()
    for language in SEARCH_LANGUAGES:
        found = await _query(
            client,
            WIKIDATA,
            action="wbsearchentities",
            search=name,
            language=language,
            type="item",
            limit=SEARCH_LIMIT,
        )
        ids = [hit["id"] for hit in found.get("search", []) if hit["id"] not in seen]
        if not ids:
            continue
        seen.update(ids)
        body = await _query(
            client,
            WIKIDATA,
            action="wbgetentities",
            ids="|".join(ids),
            props="labels|aliases|descriptions|claims|sitelinks",
            languages=LABEL_LANGUAGES,
        )
        entities = (body["entities"].get(qid) for qid in ids)
        matched = [entity for entity in entities if entity and _matches(entity, wanted, kind)]
        if matched:
            matched.sort(key=lambda entity: len(entity.get("sitelinks", {})), reverse=True)
            return matched[:MAX_ENTITIES]
    return []


async def _files(client: httpx.AsyncClient, width: int, **selector) -> list[dict]:
    body = await _query(
        client,
        COMMONS,
        action="query",
        prop="imageinfo",
        iiprop="url|size|mime|extmetadata",
        iiextmetadatafilter="DateTimeOriginal",
        iiurlwidth=width,
        **selector,
    )
    pages = body.get("query", {}).get("pages", {}).values()
    ordered = sorted(pages, key=lambda page: page.get("index", 0))
    return [page for page in ordered if page.get("imageinfo")]


def _upload_url(url: object) -> str | None:
    """The same file on upload.wikimedia.org, without tracking parameters."""
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {
        "upload.wikimedia.org",
        "thumb.wikimedia.org",
    }:
        return None
    return urlunsplit(("https", "upload.wikimedia.org", parts.path, "", ""))


def _sized(info: dict, width: int) -> tuple[str | None, int, int]:
    """URL and real size of a file at `width`, or of the original when it is no wider."""
    if info["width"] <= width:
        # The API reports the requested size here, not the original's.
        return _upload_url(info["url"]), info["width"], info["height"]
    return _upload_url(info["thumburl"]), info["thumbwidth"], info["thumbheight"]


def _year(text: object) -> int | None:
    plain = re.sub(r"<[^>]*>", " ", str(text or ""))
    found = re.search(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)", plain)
    year = int(found[1]) if found else None
    return year if year and year <= datetime.now(UTC).year else None


def _claim_year(entity: dict, prop: str) -> int | None:
    for value, _ in _values(entity, prop):
        found = re.match(r"[+-]\d+(?=-)", str(value.get("time", "")))
        if found:
            return int(found[0])
    return None


def _lifetime(entity: dict, kind: str) -> tuple[int, int]:
    """The years a photo of this entry can have been taken in."""
    born = died = None
    if kind == "person":
        born, died = _claim_year(entity, "P569"), _claim_year(entity, "P570")
    return (-10_000 if born is None else born, 10_000 if died is None else died)


def _during(option: PhotoOption, years: tuple[int, int]) -> bool:
    return option.year is None or years[0] <= option.year <= years[1]


def _option(page: dict, entity: str, year: int | None = None) -> PhotoOption | None:
    info = page["imageinfo"][0]
    if info.get("mime") not in MIME_TYPES:
        return None
    url, width, height = _sized(info, PHOTO_WIDTH)
    if not url or width <= 0 or height <= 0:
        return None
    taken = _map(_map(info, "extmetadata"), "DateTimeOriginal").get("value")
    return PhotoOption(
        id=page["title"],
        thumb_url="",
        photo_url=url,
        width=width,
        height=height,
        year=year or _year(taken),
        entity=entity,
    )


async def _entity_photos(
    client: httpx.AsyncClient, entity: dict, name: str, kind: str
) -> tuple[PhotoOption | None, list[PhotoOption]]:
    """This entry's main photo, and its other photos."""
    description = _map(_map(entity, "descriptions"), "en").get("value", "")
    years = _lifetime(entity, kind)

    def lived(pages: list[dict]) -> list[PhotoOption]:
        # A file dated outside a person's life is a memorial, a collage or a mis-dated scan.
        return [
            option
            for page in pages
            if (option := _option(page, description)) and _during(option, years)
        ]

    main = None
    if main_files := _values(entity, "P18"):
        file_name, statement = main_files[0]
        taken = next(
            (
                row["datavalue"]["value"]["time"]
                for row in statement.get("qualifiers", {}).get("P585", [])
                if "datavalue" in row
            ),
            None,
        )
        for page in await _files(client, PHOTO_WIDTH, titles=f"File:{file_name}"):
            main = _option(page, description, _year(taken))
    if main and not _during(main, years):
        main = main.model_copy(update={"year": None})
    others = lived(
        await _files(
            client,
            PHOTO_WIDTH,
            generator="search",
            gsrsearch=f"haswbstatement:P180={entity['id']} filetype:bitmap",
            gsrnamespace=6,
            gsrlimit=FILE_LIMIT,
        )
    )
    categories = _values(entity, "P373")
    if categories and len(others) < MAX_OPTIONS:
        members = await _files(
            client,
            PHOTO_WIDTH,
            generator="categorymembers",
            gcmtitle=f"Category:{categories[0][0]}",
            gcmtype="file",
            gcmlimit=FILE_LIMIT,
        )
        if kind == "person":
            # A person's category also holds relatives, homes and graves.
            names = set(loose_words(name))
            members = [page for page in members if names <= set(loose_words(page["title"]))]
        others += lived(members)
    return main, others


async def _find(client: httpx.AsyncClient, name: str, kind: str) -> list[PhotoOption]:
    entities = await _entities(client, name, kind)
    *rest_of_name, last = name.split()
    # A row title can end in a role ("<name> player"). Only after the whole name found nobody,
    # and never down to a single word.
    if not entities and kind == "person" and len(rest_of_name) >= 2 and ROLE_WORD.fullmatch(last):
        name = " ".join(rest_of_name)
        entities = await _entities(client, name, kind)
    leads: dict[str, PhotoOption] = {}
    rest: dict[str, PhotoOption] = {}
    for entity in entities:
        main, others = await _entity_photos(client, entity, name, kind)
        others.sort(key=lambda option: option.year or 0, reverse=True)
        # Each person of a shared name keeps one place at the front.
        lead = main or next(iter(others), None)
        if lead:
            leads.setdefault(lead.id, lead)
        for option in others:
            rest.setdefault(option.id, option)
    newest = sorted(
        (option for key, option in rest.items() if key not in leads),
        key=lambda option: option.year or 0,
        reverse=True,
    )
    chosen = [*leads.values(), *newest][:MAX_OPTIONS]
    if not chosen:
        return []
    thumbs = {
        page["title"]: _sized(page["imageinfo"][0], THUMB_WIDTH)[0]
        for page in await _files(
            client, THUMB_WIDTH, titles="|".join(option.id for option in chosen)
        )
    }
    return [
        option.model_copy(update={"thumb_url": thumbs[option.id]})
        for option in chosen
        if thumbs.get(option.id)
    ]


def _redis():  # noqa: ANN202
    import redis  # noqa: PLC0415

    return redis.from_url(settings.redis_url, socket_timeout=1, socket_connect_timeout=1)


def _cache_get(key: str) -> list[PhotoOption] | None:
    try:
        raw = _redis().get(key)
        return None if raw is None else [PhotoOption.model_validate(row) for row in json.loads(raw)]
    except Exception:  # noqa: BLE001 - the cache only saves a lookup
        return None


def _cache_put(key: str, options: list[PhotoOption]) -> None:
    try:
        _redis().set(key, json.dumps([row.model_dump() for row in options]), ex=CACHE_TTL_S)
    except Exception:  # noqa: BLE001
        log.info("photo_options_cache_unavailable")


async def photo_options(name: str, kind: str) -> list[PhotoOption]:
    """Up to eight photos; empty when nobody matches and when Wikimedia cannot be asked.

    Only answers are cached, "no photos" included, never failures."""
    name = " ".join(name.split())
    if not name:
        return []
    digest = hashlib.sha256(f"{kind}\0{name.casefold()}".encode()).hexdigest()
    key = CACHE_PREFIX + digest
    cached = await asyncio.to_thread(_cache_get, key)
    if cached is not None:
        return cached
    try:
        async with asyncio.timeout(DEADLINE_S):
            async with httpx.AsyncClient(
                headers={"User-Agent": USER_AGENT}, timeout=DEADLINE_S
            ) as client:
                found = await _find(client, name, kind)
    except Exception as exc:  # noqa: BLE001 - the creator still has the AI picture
        # The exception text carries the request URL, and so the name.
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        log.warning("photo_options_failed", kind=kind, error=type(exc).__name__, status=status)
        return []
    await asyncio.to_thread(_cache_put, key, found)
    return found
