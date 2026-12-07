"""Placement from the library must survive recuts and never consume a decoy."""

from uuid import UUID

from app.services.visual_library_placement import match_visuals, project_speech

IDS = [str(UUID(int=n)) for n in (1, 2, 3)]


def cue(quote, start):
    words = [
        dict(quote=w, start_s=start + i * 0.3, end_s=start + (i + 1) * 0.3)
        for i, w in enumerate(quote.split())
    ]
    return dict(
        kind="speech",
        reference_id=f"speech-{start}",
        quote=quote,
        start_s=start,
        end_s=words[-1]["end_s"],
        words=words,
    )


def slot(source, start, length):
    return dict(
        clip_index=0,
        media_id="take",
        in_s=source,
        duration_s=length,
        output_start_s=start,
        output_end_s=start + length,
    )


def test_reuse_two_visuals_skip_decoy_then_recut():
    speech = [cue("fold in the butter", 2), cue("slice the red pepper", 7)]
    assets = [
        dict(id=id, kind=kind, duration_s=2, analysis={"subject": subject})
        for id, kind, subject in zip(
            IDS,
            ["image", "video", "image"],
            ["drawing", "red pepper", "pepper grinder"],
            strict=True,
        )
    ]

    def check(facts):
        return match_visuals(
            IDS,
            assets,
            facts,
            anchors={IDS[0]: "fold in the butter"},
            duration=12,
            occupied=[],
            capacity=20,
            semantic=None,
        )

    placed, reasons = check(speech)
    assert [(p.asset_id, p.start_s) for p in placed] == [(IDS[0], 2), (IDS[1], 7.6)]
    assert reasons == {IDS[2]: "no_match"}
    moved = project_speech(speech, [slot(0, 0, 12)], [slot(1, 0, 11)])
    assert [round(p.start_s, 1) for p in check(moved)[0]] == [1, 6.6]
    removed = project_speech(speech, [slot(0, 0, 12)], [slot(5, 0, 7)])
    assert [p.asset_id for p in check(removed)[0]] == [IDS[1]]
    assert check([])[1] == dict.fromkeys(IDS, "no_speech")


def test_native_request_matches_saved_assets_on_current_cut_without_generation(monkeypatch):
    """Exercise the native endpoint, snapshot projection, matching and JSON response together."""
    import contextlib
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.models import User
    from app.routes import generated_media as media_route
    from app.routes import overlay_generation as route
    from app.services import generated_media
    from tests.services.test_overlay_generation import _plain_edit, _slots

    words = [
        w
        for quote, start in [("fold in the butter", 2), ("slice the red pepper", 7)]
        for w in [
            dict(word=w["quote"], start_s=w["start_s"], end_s=w["end_s"])
            for w in cue(quote, start)["words"]
        ]
    ]
    job, _, item, body = _plain_edit(
        _slots(12), saved_slots=_slots(12), variant_changes=dict(overlay_transcript=words)
    )
    job.status = "ready"
    item.current_job_id = job.id
    db = Mock()
    db.get.return_value = job
    db.scalars.return_value.all.return_value = [
        SimpleNamespace(
            id=id,
            kind=kind,
            duration_s=3,
            user_context=None,
            source_filename=name,
            analysis={
                "subject": name,
                **({"spoken_anchor": "fold in the butter"} if i == 0 else {}),
            },
        )
        for i, (id, kind, name) in enumerate(
            zip(
                IDS,
                ["image", "video", "image"],
                ["butter drawing", "red pepper", "pepper grinder"],
                strict=True,
            )
        )
    ]
    monkeypatch.setattr(media_route, "sync_session", lambda: contextlib.nullcontext(db))
    monkeypatch.setattr(generated_media, "owned_item", lambda *_: item)
    monkeypatch.setattr(route, "generated_capabilities", lambda *_: {"generated_images": False})
    app = FastAPI()
    app.include_router(route.router, prefix="/plan-items")
    app.dependency_overrides[get_current_user] = lambda: User(
        id=job.user_id, email="test@local.test"
    )
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    url = f"/plan-items/{uuid4()}/visual-placement"
    client = TestClient(app)
    payload = dict(**body.model_dump(mode="json"), selected_asset_ids=IDS)
    sections = payload["editor_snapshot"]["editor_payload"]["sections"]

    def place():
        response = client.post(url, json=payload)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["document_fingerprint"] == payload["document_fingerprint"]
        return result

    first = place()
    assert [(r["asset_id"], r["start_s"]) for r in first["overlays"]] == [
        (IDS[0], 2),
        (IDS[1], 7.6),
    ]
    assert first["unplaced"] == {IDS[2]: "no_match"}
    assert first == place()
    sections["timeline_slots"][0].update(in_s=1, duration_s=11)
    assert [r["start_s"] for r in place()["overlays"]] == [1, 6.6]
    sections["timeline_slots"][0].update(in_s=5, duration_s=7)
    assert [r["asset_id"] for r in place()["overlays"]] == [IDS[1]]
    payload["base_generation"] = "superseded"
    assert client.post(url, json=payload).status_code == 409


def test_reuse_suggested_photos_keeps_the_original_spoken_line_across_a_recut():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.services.visual_library_placement import recover_photo_anchors

    uploaded = datetime.now(UTC)
    names = ["Aylin Güneş", "Deniz Kaya", "Elif Demir"]
    photos = [
        SimpleNamespace(
            id=id,
            kind="image",
            created_at=uploaded,
            source_filename=f"{name} abcdef123456.jpg",
            analysis={"subject": "player in jersey"},
        )
        for id, name in zip(IDS, names, strict=True)
    ]

    def photo(title, quote):
        return dict(
            kind="image",
            depicts="real_person",
            title=title,
            evidence=[dict(kind="speech", quote=quote)],
        )

    db = Mock()
    db.execute.return_value.all.return_value = [
        (uploaded + timedelta(minutes=1), {"overlays": [photo("Aylin Güneş", "next shot")]}),
        (
            uploaded - timedelta(minutes=1),
            {
                "overlays": [
                    photo("Aylin Güneş", "Aylin"),
                    photo("Deniz Kaya", "Deniz"),
                    photo("Elif Demir", "Elif"),
                    photo("Elif Demir", "another line"),
                ]
            },
        ),
    ]
    hints = recover_photo_anchors(db, UUID(int=5), UUID(int=6), photos, {})
    assert hints == {IDS[0]: "Aylin", IDS[1]: "Deniz"}
    assert (
        recover_photo_anchors(db, UUID(int=5), UUID(int=6), photos, {IDS[0]: "next shot"})[IDS[0]]
        == "next shot"
    )
    photos[0].source_filename = "Aylin Güneş.jpg"
    assert not recover_photo_anchors(db, UUID(int=5), UUID(int=6), photos[:1], {})
    assets = [dict(id=a.id, kind=a.kind, analysis=a.analysis) for a in photos]
    facts = [cue("Aylin passes", 2), cue("Deniz scores", 8)]

    def place(speech, occupied=()):
        return match_visuals(
            IDS,
            assets,
            speech,
            anchors=hints,
            duration=12,
            occupied=occupied,
            capacity=20,
            semantic=None,
        )

    rows, reasons = place(project_speech(facts, [slot(0, 0, 12)], [slot(1, 0, 11)]))
    assert [(row.asset_id, row.start_s) for row in rows] == [(IDS[0], 1), (IDS[1], 7)]
    assert reasons == {IDS[2]: "no_match"}
    # A title clears while the player name is still audible. Never move past the word.
    shifted, _ = place(facts, [(0, 2.06), (0, 2.06)])
    assert [(r.asset_id, r.start_s) for r in shifted] == [(IDS[0], 2.06), (IDS[1], 8)]
    assert place(facts, [(1, 2.3)])[1][IDS[0]] == "occupied"
    assert place(facts, [(1, 3)])[1][IDS[0]] == "occupied"
    assert place(facts + [cue("Aylin again", 9)])[1][IDS[0]] == "no_match"
    assert place(facts[1:])[1][IDS[0]] == "no_match"
