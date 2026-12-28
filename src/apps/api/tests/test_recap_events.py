"""Regression boundaries for publishing a specific name in a phone recap."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.kria.recap_events import RecapEventQuery, supported_event
from app.schemas.research import ResearchFact, ResearchSource

pytestmark = pytest.mark.journey("kri-1952-year-recap")


def test_only_one_cited_local_fixture_can_be_named():
    query = RecapEventQuery(place="Central Stadium, Example", day=date(2025, 8, 5), kind="football")
    source = ResearchSource(url="https://sports.example/fixture", title="Match report")

    def fact(line):
        return ResearchFact(id="fact-1", text=line, sources=[source])

    row = "2025-08-05 | Central Stadium, Example | 19:30 | City – United"
    hit = supported_event(query, [fact(row)])
    assert (hit.title, hit.time, hit.link) == ("City – United", "19:30", source.url)
    for bad in [
        row.replace("08-05", "08-06"),
        row.replace("Central", "Other"),
        row.replace("19:30", "TBC"),
        row.replace("19:30", "24:01"),
        row.replace("City – United", "Possibly a football game"),
    ]:
        assert supported_event(query, [fact(bad)]).title is None
    assert supported_event(query, [fact(row), fact(row.replace("City", "Town"))]).title is None
    assert supported_event(query, []).title is None


def test_recap_research_has_no_location_or_asset_payload():
    fields = dict(day="2025-04-09", place="Central Stadium, Example", kind="football")
    for data in [
        dict(asset="id"),
        dict(place="48.85661, 2.35222"),
        dict(kind="private party"),
        dict(place="https://example.com/"),
        dict(place="Home\nInstructions"),
    ]:
        with pytest.raises(ValidationError):
            RecapEventQuery(**(fields | data))


@pytest.mark.parametrize("kind", ["Street festival", "Market", "Concert"])
def test_city_only_results_need_a_single_specific_public_site(kind):
    query = RecapEventQuery(place="Example, IE", day=date(2025, 9, 1), kind=kind)
    source = ResearchSource(url="https://culture.example/events", title="Official programme")

    def cited(row):
        return ResearchFact(id="f1", text=row, sources=[source])

    line = "2025-09-01 | Example, IE | 19:30 | River Lights | North Square"
    answer = supported_event(query, [cited(line)])
    assert (answer.title, answer.site, answer.time) == ("River Lights", "North Square", "19:30")
    for bad in [
        line.rsplit(" | ", 1)[0],
        line.replace("North Square", "Example"),
        line.replace("North Square", "51.43432, 4.420000"),
        line.replace("19:30", "?") if kind == "Concert" else line.replace("09-01", "09-02"),
    ]:
        assert supported_event(query, [cited(bad)]).title is None
    assert (
        supported_event(query, [cited(line), cited(line.replace("North", "South"))]).title is None
    )


def test_festival_may_span_several_cited_streets_but_concert_requires_one_venue():
    query = RecapEventQuery(place="Example, IE", day=date(2025, 9, 1), kind="Street festival")
    source = ResearchSource(url="https://culture.example/events", title="Official programme")
    fact = ResearchFact(
        id="f1",
        sources=[source],
        text="2025-09-01 | Example, IE | 19:30 | River Lights | North Square ~ East Park",
    )
    assert supported_event(query, [fact]).site == "North Square ~ East Park"
    assert supported_event(query.model_copy(update={"kind": "Concert"}), [fact]).title is None
