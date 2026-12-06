"""Real photos for a named person or place (KRI-1763), replayed against a hand-built Wikimedia.

Failure modes, written before the code. A wrong face is the worst one.

Matching
  1. A first name that is only an alias of an unrelated person returns their face.
  2. A single word equal to a little-known person's label returns that person.
  3. Search is prefix matching, so a partial or near name returns somebody else.
  4. A common name silently picks one human, or the humans cannot be told apart.
  5. A private name with no entry returns something anyway.
  6. A club or company asked as a person returns its photos.
  7. A person asked as a place (or a place with no coordinates) returns photos.
Photo sources
  8. The photo set holds files about other people (relatives of the subject).
  9. Commons is searched by name text.
Response
 10. URLs leave on thumb.wikimedia.org, carry tracking queries, or point elsewhere.
 11. A small original reports the requested width instead of its own.
 12. SVG, TIFF or video files are offered.
 13. The upload date is shown as the year.
 14. More than 8 options, or the main photo not first, or a file twice.
Failure and privacy
 15. 429, timeout, a 200 carrying an error, or a broken body is cached as "no photos" or is a 500.
 16. Redis being down fails the request.
 17. The name is readable in the cache key, or account data goes to Wikimedia.
Found against live Wikimedia
 19. Memorials, collages and renderings dated after a person's death count as their photos,
     and "newest first" puts them at the front.
 20. A scan or crop date is shown as the year a long-dead person was photographed.
 21. Searching every language at once trips Wikimedia's burst limit.
 22. A famous person whose label in one language is just their first name answers for
     anyone with that first name.
Route
 18. The route answers with the flag off, to a caller that is not a current iPhone app, or for
     another account's item.
"""

import asyncio
import contextlib
import json
import uuid
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.services import photo_options as service
from app.text_fold import loose_text

pytestmark = pytest.mark.journey("native-generated-overlay-review")


class Wiki:
    """The three Wikimedia calls the resolver makes, in the shapes the real API answers with."""

    def __init__(self):
        self.entities = {}
        self.files = {}
        self.depicts = {}
        self.categories = {}
        self.found_in = {}
        self.requests = []
        self.fail = None

    def entity(
        self,
        qid,
        label,
        *,
        aliases=(),
        human=True,
        coords=False,
        sitelinks=10,
        description="",
        main=None,
        main_year=None,
        category=None,
        born=None,
        died=None,
        found_in=None,
    ):
        claims = {"P31": [_item("Q5" if human else "Q476028")]}
        if coords:
            claims["P625"] = [_statement({"latitude": 1.0, "longitude": 2.0})]
        if main:
            statement = _statement(self.file(main))
            if main_year:
                statement["qualifiers"] = {
                    "P585": [{"datavalue": {"value": {"time": f"+{main_year}-00-00T00:00:00Z"}}}]
                }
            claims["P18"] = [statement]
        if category:
            claims["P373"] = [_statement(category)]
        for prop, year in (("P569", born), ("P570", died)):
            if year:
                claims[prop] = [_statement({"time": f"+{year}-01-01T00:00:00Z"})]
        if found_in:
            self.found_in[qid] = found_in
        self.entities[qid] = {
            "type": "item",
            "id": qid,
            "labels": {"mul": {"language": "mul", "value": label}},
            "aliases": {"en": [{"language": "en", "value": alias} for alias in aliases]},
            "descriptions": {"en": {"language": "en", "value": description}},
            "claims": claims,
            "sitelinks": {f"w{index}": {} for index in range(sitelinks)},
        }
        return qid

    def file(self, name, *, width=2000, height=3000, mime="image/jpeg", date=None):
        self.files.setdefault(f"File:{name}", (width, height, mime, date))
        return name

    def _page(self, title, wanted):
        width, height, mime, date = self.files[title]
        name = quote(title.removeprefix("File:").replace(" ", "_"))
        original = f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{name}"
        if width > wanted:
            thumb = (
                f"https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/{name}/{wanted}px-{name}"
            )
            thumb_height = round(height * wanted / width)
        else:
            # The real API reports the requested size even when it hands back the original.
            thumb, thumb_height = original, round(height * wanted / width)
        info = {
            "url": original + "?utm_source=commons.wikimedia.org",
            "thumburl": thumb + "?utm_source=commons.wikimedia.org",
            "thumbwidth": wanted,
            "thumbheight": thumb_height,
            "width": width,
            "height": height,
            "mime": mime,
            "timestamp": "2024-05-05T00:00:00Z",
        }
        # PHP writes an empty object as an empty list.
        info["extmetadata"] = {"DateTimeOriginal": {"value": date}} if date else []
        return {"ns": 6, "title": title, "imageinfo": [info]}

    def handler(self, request):
        self.requests.append(request)
        if self.fail is not None:
            return self.fail(request)
        query = dict(request.url.params)
        action = query["action"]
        if action == "wbsearchentities":
            asked = loose_text(query["search"])
            hits = [
                {"id": qid}
                for qid, entity in self.entities.items()
                if self.found_in.get(qid, query["language"]) == query["language"]
                and any(
                    loose_text(value).startswith(asked)
                    for value in [entity["labels"]["mul"]["value"]]
                    + [alias["value"] for alias in (entity["aliases"] or {}).get("en", [])]
                )
            ]
            return httpx.Response(200, json={"search": hits, "success": 1})
        if action == "wbgetentities":
            found = {qid: self.entities[qid] for qid in query["ids"].split("|")}
            return httpx.Response(200, json={"entities": found, "success": 1})
        wanted = int(query["iiurlwidth"])
        if "titles" in query:
            titles = [t for t in query["titles"].split("|") if t in self.files]
        elif query.get("generator") == "search":
            search = query["gsrsearch"]
            assert search.startswith("haswbstatement:P180=Q"), search
            titles = self.depicts.get(search.split("=")[1].split()[0], [])
        else:
            titles = self.categories.get(query["gcmtitle"].removeprefix("Category:"), [])
        if not titles:
            return httpx.Response(200, json={"batchcomplete": ""})
        pages = {str(index): self._page(title, wanted) for index, title in enumerate(titles)}
        return httpx.Response(200, json={"query": {"pages": pages}})

    def depict(self, qid, *names, **file):
        self.depicts[qid] = [f"File:{self.file(name, **file)}" for name in names]


def _statement(value, rank="normal"):
    return {"mainsnak": {"snaktype": "value", "datavalue": {"value": value}}, "rank": rank}


def _item(qid):
    return _statement({"entity-type": "item", "id": qid})


class Cache:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ex=None):
        self.values[key] = value


@pytest.fixture
def wiki(monkeypatch):
    fake = Wiki()
    client = httpx.AsyncClient
    monkeypatch.setattr(
        service.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(fake.handler), **kwargs),
    )
    return fake


@pytest.fixture(autouse=True)
def cache(monkeypatch):
    fake = Cache()
    monkeypatch.setattr(service, "_redis", lambda: fake)
    return fake


def find(name, kind="person"):
    return asyncio.run(service.photo_options(name, kind))


def ids(options):
    return [option.id for option in options]


def test_a_first_name_that_is_only_an_alias_returns_nobody(wiki):
    wiki.entity(
        "Q1", "Quillon Marrowby", aliases=["Zorvik"], sitelinks=200, main="Quillon Marrowby.jpg"
    )
    assert find("Zorvik") == []


def test_a_single_word_label_needs_a_very_widely_covered_person(wiki):
    wiki.entity("Q1", "Zorvik", sitelinks=4, main="Obscure.jpg", description="rower")
    assert find("Zorvik") == []


def test_a_first_name_that_is_only_another_languages_label_returns_nobody(wiki):
    wiki.entity("Q1", "Quillon of Marrowby", sitelinks=60, main="Queen.jpg")
    wiki.entities["Q1"]["labels"]["tr"] = {"language": "tr", "value": "Zorvik"}
    wiki.entities["Q1"]["aliases"] = {"en": [{"language": "en", "value": "Zorvik"}]}
    assert find("Zorvik") == []


def test_a_famous_single_word_label_matches_and_its_little_known_namesake_does_not(wiki):
    wiki.entity("Q1", "Pelé", sitelinks=4, main="Other Pele.jpg", description="Cape Verdean player")
    wiki.entity("Q2", "Pelé", sitelinks=180, main="Pele 1970.jpg", description="Brazilian player")
    assert [(o.id, o.entity) for o in find("pele")] == [("File:Pele 1970.jpg", "Brazilian player")]


@pytest.mark.parametrize("asked", ["Marie Cur", "Marie", "Marie Curie Prize"])
def test_a_partial_or_longer_name_returns_nobody(wiki, asked):
    wiki.entity("Q7186", "Marie Curie", sitelinks=250, main="Curie.jpg")
    assert find(asked) == []


@pytest.mark.parametrize("asked", ["marie  curie", "MARIE CURIE", "Maria Sklodowska"])
def test_label_or_alias_matches_ignoring_case_and_diacritics(wiki, asked):
    wiki.entity(
        "Q7186",
        "Marie Curie",
        aliases=["Maria Sklodowska"],
        sitelinks=250,
        main="Curie.jpg",
    )
    assert ids(find(asked)) == ["File:Curie.jpg"]


def test_several_people_with_one_name_each_keep_their_description_capped_at_three(wiki):
    for index, links in enumerate([3, 40, 9, 22]):
        wiki.entity(
            f"Q{index}",
            "Tarnel Voskuijlen",
            sitelinks=links,
            description=f"person {index}",
            main=f"Tarnel {index}.jpg",
        )
    assert [(o.id, o.entity) for o in find("Tarnel Voskuijlen")] == [
        ("File:Tarnel 1.jpg", "person 1"),
        ("File:Tarnel 3.jpg", "person 3"),
        ("File:Tarnel 2.jpg", "person 2"),
    ]


def test_a_private_name_with_no_entry_returns_nothing(wiki):
    wiki.entity("Q1", "Marie Curie", main="Curie.jpg")
    assert find("Zorvik Quellmann") == []


def test_a_club_asked_as_a_person_returns_nothing(wiki):
    wiki.entity(
        "Q1", "Harbour Rovers", human=False, coords=True, sitelinks=90, main="Rovers badge.jpg"
    )
    assert find("Harbour Rovers") == []


def test_a_place_needs_coordinates_and_is_never_a_person(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    wiki.entity("Q2", "Ada Lovelace", human=False, main="Ada book.jpg")
    assert find("Ada Lovelace", "place") == []
    wiki.entity("Q3", "Galata Tower", human=False, coords=True, main="Galata.jpg")
    assert ids(find("Galata Tower", "place")) == ["File:Galata.jpg"]


# Failure modes: a generic one-word "place" matching a little-known village of that name; a role
# word after a full name hiding the person; a surname that is also a role word being cut off;
# the cut leaving a lone first name.
def test_a_generic_word_does_not_become_a_little_known_place_of_that_name(wiki):
    wiki.entity("Q1", "Zorvik", human=False, coords=True, sitelinks=3, main="Village.jpg")
    assert find("Zorvik", "place") == []
    wiki.entity("Q2", "Marrowby", human=False, coords=True, sitelinks=200, main="City.jpg")
    assert ids(find("Marrowby", "place")) == ["File:City.jpg"]


def test_a_role_word_after_a_full_name_still_finds_the_person(wiki):
    wiki.entity("Q1", "Quillon Marrowby", main="Quillon.jpg")
    assert ids(find("Quillon Marrowby Player")) == ["File:Quillon.jpg"]


def test_a_surname_that_is_a_role_word_is_matched_whole_and_never_cut_to_one_word(wiki):
    wiki.entity("Q1", "Quillon Singer", main="Singer.jpg")
    wiki.entity("Q2", "Quillon", sitelinks=200, main="Other.jpg")
    assert ids(find("Quillon Singer")) == ["File:Singer.jpg"]
    assert find("Quillon Coach") == []


def test_category_files_about_someone_else_are_left_out(wiki):
    wiki.entity("Q7186", "Marie Curie", main="Curie.jpg", category="Marie Curie")
    wiki.categories["Marie Curie"] = [
        f"File:{wiki.file(name)}"
        for name in ("Parents of Maria (ca 1870).jpg", "Marie Curie in the laboratory.jpg")
    ]
    assert ids(find("Marie Curie")) == ["File:Curie.jpg", "File:Marie Curie in the laboratory.jpg"]


def test_main_photo_leads_then_newest_with_no_file_twice_and_at_most_eight(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada main.jpg", main_year=1840, category="Ada Lovelace")
    wiki.depict("Q1", "Ada main.jpg")
    for year in range(1990, 2000):
        wiki.file(f"Ada {year}.jpg", date=f"{year}-03-01 10:00:00")
    wiki.file("Ada undated.jpg")
    wiki.depicts["Q1"] += [f"File:Ada {year}.jpg" for year in range(1990, 2000)]
    wiki.depicts["Q1"].append("File:Ada undated.jpg")
    options = find("Ada Lovelace")
    assert [o.year for o in options] == [1840, 1999, 1998, 1997, 1996, 1995, 1994, 1993]
    assert len(set(ids(options))) == 8


def test_year_comes_from_the_taken_date_markup_and_never_the_upload_date(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada main.jpg")
    wiki.file(
        "Ada old.jpg",
        date='circa 1843<div style="display: none;">date QS:P,+1843-00-00T00:00:00Z/9</div>',
    )
    wiki.file("Ada undated.jpg")
    wiki.depicts["Q1"] = ["File:Ada old.jpg", "File:Ada undated.jpg"]
    assert {o.id: o.year for o in find("Ada Lovelace")} == {
        "File:Ada main.jpg": None,
        "File:Ada old.jpg": 1843,
        "File:Ada undated.jpg": None,
    }


def test_urls_are_upload_wikimedia_thumbnails_at_standard_widths(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada big.jpg")
    [option] = find("Ada Lovelace")
    base = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Ada_big.jpg/"
    assert option.thumb_url == base + "330px-Ada_big.jpg"
    assert option.photo_url == base + "1280px-Ada_big.jpg"
    assert (option.width, option.height) == (1280, 1920)


def test_a_small_original_is_offered_as_it_is_with_its_own_size(wiki):
    wiki.file("Ada small.jpg", width=300, height=450)
    wiki.entity("Q1", "Ada Lovelace", main="Ada small.jpg")
    [option] = find("Ada Lovelace")
    original = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Ada_small.jpg"
    assert option.thumb_url == option.photo_url == original
    assert (option.width, option.height) == (300, 450)


def test_only_jpeg_and_png_are_offered(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    wiki.file("Signature.svg", mime="image/svg+xml")
    wiki.file("Scan.tif", mime="image/tiff")
    wiki.file("Drawing.png", mime="image/png")
    wiki.depicts["Q1"] = ["File:Signature.svg", "File:Scan.tif", "File:Drawing.png"]
    assert ids(find("Ada Lovelace")) == ["File:Ada.jpg", "File:Drawing.png"]


def _status_429(request):
    return httpx.Response(429)


def _error_body(request):
    return httpx.Response(200, json={"error": {"code": "ratelimited"}})


def _not_json(request):
    return httpx.Response(200, text="<html>busy</html>")


def _timeout(request):
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize("failure", [_status_429, _error_body, _not_json, _timeout])
def test_a_failed_lookup_is_empty_and_not_cached(wiki, cache, failure):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    wiki.fail = failure
    assert find("Ada Lovelace") == []
    assert cache.values == {}
    wiki.fail = None
    assert ids(find("Ada Lovelace")) == ["File:Ada.jpg"]


def test_a_lookup_past_the_deadline_is_empty_and_not_cached(wiki, cache, monkeypatch):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")

    async def stall(request):
        await asyncio.sleep(5)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        service.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(stall), **kwargs),
    )
    monkeypatch.setattr(service, "DEADLINE_S", 0.05)
    assert find("Ada Lovelace") == [] and cache.values == {}


def test_answers_are_cached_under_a_key_that_does_not_spell_the_name(wiki, cache):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    first = find("Ada Lovelace")
    assert find("Nobody Atall") == []
    seen = len(wiki.requests)
    assert find("ada  lovelace") == first and find("Nobody Atall") == []
    assert len(wiki.requests) == seen
    assert len(cache.values) == 2
    assert not any("ada" in key.lower() or "nobody" in key.lower() for key in cache.values)


def test_empty_maps_sent_as_lists_do_not_fail_the_lookup(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    wiki.entity("Q2", "Ada Lovelace")
    wiki.entities["Q2"].update(aliases=[], descriptions=[], claims=[], sitelinks=[])
    assert ids(find("Ada Lovelace")) == ["File:Ada.jpg"]


def test_a_dead_cache_does_not_fail_the_lookup(wiki, monkeypatch):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")

    def down():
        raise ConnectionError("redis down")

    monkeypatch.setattr(service, "_redis", down)
    assert ids(find("Ada Lovelace")) == ["File:Ada.jpg"]


def test_only_the_name_and_the_kria_user_agent_reach_wikimedia(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    find("Ada Lovelace")
    for request in wiki.requests:
        assert request.headers["user-agent"] == "Kria/1.0 (https://usekria.com)"
        assert "cookie" not in request.headers and "authorization" not in request.headers
        assert request.url.host in {"www.wikidata.org", "commons.wikimedia.org"}


def test_files_dated_outside_a_persons_life_are_not_offered_as_their_photos(wiki):
    wiki.entity("Q7186", "Marie Curie", main="Curie.jpg", born=1867, died=1934)
    wiki.depict("Q7186", "Plaque.jpg", date="2025-01-01")
    wiki.file("Portrait of her grandmother.jpg", date="1850")
    wiki.file("In the laboratory.jpg", date="1921")
    wiki.depicts["Q7186"] += [
        "File:Portrait of her grandmother.jpg",
        "File:In the laboratory.jpg",
    ]
    assert ids(find("Marie Curie")) == ["File:Curie.jpg", "File:In the laboratory.jpg"]


def test_a_main_photo_dated_after_death_is_kept_without_the_year(wiki):
    wiki.file("Ada daguerreotype.jpg", date="2019-07-01")
    wiki.entity("Q1", "Ada Lovelace", main="Ada daguerreotype.jpg", born=1815, died=1852)
    assert [(o.id, o.year) for o in find("Ada Lovelace")] == [("File:Ada daguerreotype.jpg", None)]


def test_a_name_found_by_the_first_search_is_not_searched_again(wiki):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg")
    find("Ada Lovelace")
    searches = [r for r in wiki.requests if r.url.params["action"] == "wbsearchentities"]
    assert len(searches) == 1


@pytest.mark.parametrize("language", ["de", "tr"])
def test_a_name_only_another_languages_search_knows_is_still_found(wiki, language):
    wiki.entity(
        "Q1",
        "Eiffelturm",
        human=False,
        coords=True,
        sitelinks=200,
        main="Tower.jpg",
        found_in=language,
    )
    assert ids(find("Eiffelturm", "place")) == ["File:Tower.jpg"]


def _api(monkeypatch, *, enabled=True, owned=True, native=True, protocol=99):
    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.models import User
    from app.routes import overlay_generation as route
    from app.services import generated_media

    monkeypatch.setattr(settings, "photo_overlays_enabled", enabled)
    monkeypatch.setattr(route, "sync_session", lambda: contextlib.nullcontext(object()))

    def owned_item(db, owner_id, item_id):
        if not owned:
            raise ValueError("Plan item not found")

    monkeypatch.setattr(generated_media, "owned_item", owned_item)
    app = FastAPI()
    app.include_router(route.router, prefix="/plan-items")
    app.dependency_overrides[get_current_user] = lambda: User(id=uuid.uuid4(), email="a@b.test")
    app.dependency_overrides[is_native_client] = lambda: native
    app.dependency_overrides[kria_client_protocol] = lambda: protocol
    return TestClient(app)


def _get(client, **params):
    query = {"name": "Ada Lovelace", "kind": "person", **params}
    return client.get(f"/plan-items/{uuid.uuid4()}/photo-options", params=query)


def test_the_route_answers_with_the_documented_shape(wiki, monkeypatch):
    wiki.entity("Q1", "Ada Lovelace", main="Ada.jpg", description="English mathematician")
    reply = _get(_api(monkeypatch))
    assert reply.status_code == 200, reply.text
    body = json.loads(reply.text)
    assert body["name"] == "Ada Lovelace"
    [option] = body["options"]
    assert set(option) == {"id", "thumb_url", "photo_url", "width", "height", "year", "entity"}
    assert option["entity"] == "English mathematician" and option["year"] is None


def test_the_route_is_missing_when_the_flag_is_off(wiki, monkeypatch):
    assert _get(_api(monkeypatch, enabled=False)).status_code == 404
    assert wiki.requests == []


@pytest.mark.parametrize(
    "caller, status", [({"native": False}, 404), ({"protocol": 1}, 426), ({"protocol": None}, 426)]
)
def test_the_route_serves_only_a_current_iphone_app_like_its_siblings(
    wiki, monkeypatch, caller, status
):
    assert _get(_api(monkeypatch, **caller)).status_code == status
    assert wiki.requests == []


def test_another_accounts_item_is_not_found_and_asks_wikimedia_nothing(wiki, monkeypatch):
    assert _get(_api(monkeypatch, owned=False)).status_code == 404
    assert wiki.requests == []


@pytest.mark.parametrize("params", [{"kind": "club"}, {"name": ""}, {"name": "x" * 101}])
def test_the_route_refuses_a_bad_question(wiki, monkeypatch, params):
    assert _get(_api(monkeypatch), **params).status_code == 422
    assert wiki.requests == []
