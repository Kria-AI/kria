"""A phone Talking or Voiceover edit and a fake fal, driven through the real cutaway routes on real
Postgres (KRI-1817). Used by ``tests/services/test_cutaways_postgres.py`` and by
``app/cli/verify_cutaways.py``."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text

from app import storage
from app.config import settings
from app.database import sync_engine, sync_session
from app.kria import scene_backend
from app.models import GeneratedMediaOperation, Job, PlanItemAsset, User
from app.services import fal_transport
from app.services import fal_video_jobs as jobs
from app.services.client_protocol import clear_request_context
from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION
from tests.fixtures.fake_fal import FAKE_FAL_KEY, FakeFal
from tests.kria import scene_set_chain as chain

QUOTE = "I scored 12 goals"
# The cleanup cut takes a second out of the third sentence, so every later word is said a second
# earlier in the video than on the recording, where the captions already are.
KEEP = [(0.0, 6.1), (7.1, chain.TAKE_S)]
WINDOW = (8.8, 10.8)
TURKISH_QUOTE = "Bu sezon 12 gol attım"
TURKISH = [
    (start, end, said)
    for (start, end, _), said in zip(
        chain.SENTENCES,
        (
            "Merhaba arkadaşlar, bugün konumuz futbol.",
            "Bu ay üst üste 3 maç kazandık.",
            "Hocamız bizi 4-3-3 dizilişine geçirdi.",
            "Bu sezon 12 gol attım.",
            "Pazartesi, çarşamba ve cuma antrenman yapıyoruz.",
            "Haftaya görüşürüz.",
        ),
        strict=True,
    )
]

# A joke after a setup phrase (KRI-1826). The setup ends at 9.6 s on the recording, 8.6 s in the
# cut video; her next words, after a smile, start at 12.0 s on the recording.
JOKE_SETUP = "beyninin içinde ot olması"
JOKE = [
    (0.0, 2.4, "Merhaba arkadaşlar, bugün konumuz futbol."),
    (2.6, 6.0, "Bu ay üst üste 3 maç kazandık."),
    (6.2, 9.6, "Hocam dedi ki sorun beyninin içinde ot olması."),
    (12.0, 15.2, "Ama yine de bu sezon 12 gol attım."),
    (15.4, 16.8, "Pazartesi antrenman var."),
    (17.0, 19.0, "Haftaya görüşürüz."),
]
JOKE_WINDOW = (8.6, 10.6)
JOKE_PROMPT = (
    "Top down locked camera. A small anatomical brain sculpture covered in short green grass on a "
    "dark slate table; the blades sprout and thicken in a timelapse. Hard side light, object "
    "centered, vertical framing, no people, no text."
)


@dataclass
class Cutaways:
    edit: chain.World
    fake: FakeFal
    run_id: str
    queue: list[tuple[str, uuid.UUID, int]] = field(default_factory=list)
    protocol: int = 99
    features: str = "sceneSets,generatedCutaways"

    def http(self, method: str, path: str, *, user_id: uuid.UUID | None = None, **kwargs: Any):  # noqa: ANN201
        from app.auth import get_current_user, is_native_client, kria_client_protocol
        from app.main import app

        user = User(id=user_id or self.edit.user_id, email="creator@example.test")
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[is_native_client] = lambda: True
        app.dependency_overrides[kria_client_protocol] = lambda: self.protocol
        try:
            return TestClient(app, headers={"X-Kria-Client-Features": self.features}).request(
                method, path, **kwargs
            )
        finally:
            app.dependency_overrides.clear()

    def call(self, path: str = "", body: dict | None = None, method: str = "POST", **kwargs: Any):  # noqa: ANN201
        url = f"/plan-items/{self.edit.item_id}/cutaways{path}"
        return self.http(method, url, json=body, **kwargs)

    def ok(self, path: str = "", body: dict | None = None, method: str = "POST") -> dict[str, Any]:
        answer = self.call(path, body, method)
        assert answer.status_code == 200, (path, answer.status_code, answer.text)
        return answer.json()

    def refused(self, path: str = "", body: dict | None = None, method: str = "POST") -> str:
        answer = self.call(path, body, method)
        assert answer.status_code in (404, 409), (path, answer.status_code, answer.text)
        detail = answer.json()["detail"]
        assert detail["message"]
        return detail["code"]

    def quote(self, quote: str = QUOTE) -> dict[str, Any]:
        return self.ok("/quote", {"quote": quote})

    def tap(self, offer: dict[str, Any]) -> dict[str, Any]:
        return self.ok("", {"quote": offer["quote"], "digest": offer["digest"]})

    def work(self) -> None:
        """Everything the workers have queued."""
        while self.queue:
            kind, operation_id, attempt = self.queue.pop(0)
            if kind == "poll":
                jobs.poll_video_job(operation_id, attempt=attempt, client=self.fake.client())
            else:
                jobs.admit_video_job(operation_id)

    def make(self, quote: str = QUOTE) -> dict[str, Any]:
        """Make clip, up to the card in the draft."""
        card = self.tap(self.quote(quote))
        self.work()
        return self.ok(f"/{card['cutaway_id']}/poll")

    def another(self, cutaway_id: str) -> dict[str, Any]:
        offer = self.ok("/quote", {"cutaway_id": cutaway_id})
        self.ok(f"/{cutaway_id}/takes", {"digest": offer["digest"]})
        self.work()
        return self.ok(f"/{cutaway_id}/poll")

    def every_cutaway(self) -> list[dict[str, Any]]:
        return self.ok("", method="GET")["cutaways"]

    def cards(self) -> list[dict[str, Any]]:
        return chain.scene_cards(self.edit)

    def drafts(self) -> int:
        return chain.drafts(self.edit)

    def operations(self) -> list[GeneratedMediaOperation]:
        return chain.operations(self.edit)

    def visuals(self) -> list[PlanItemAsset]:
        with sync_session() as db:
            rows = db.scalars(
                select(PlanItemAsset).where(PlanItemAsset.plan_item_id == self.edit.item_id)
            ).all()
            db.expunge_all()
            return list(rows)

    def set_variant(self, **values: Any) -> None:
        """What a new render leaves on the edit."""
        with sync_session() as db:
            job = db.get(Job, self.edit.job_id, with_for_update=True)
            plan = dict(job.assembly_plan)
            plan["variants"] = [{**plan["variants"][0], **values}]
            job.assembly_plan = plan
            db.commit()

    def edit_draft(self, *ops: dict[str, Any]) -> None:
        """The creator's own edit, by the ops chat and the editor use."""
        from app.services import scene_placement

        with sync_session() as db:
            ed = scene_placement.editable(db, self.edit.user_id, self.edit.item_id, lock=True)
            head = scene_placement._head(db, ed, lock=True)
            base = scene_placement.projected(db, ed, head)
            payload = scene_placement._compile(ed, base, list(ops))
            scene_placement._write(db, ed, head, payload, "Creator edit")
            db.commit()

    def draft_payload(self) -> dict[str, Any]:
        return dict(chain.head(self.edit).snapshot_json["editor_payload"])

    def put_back(self, payload: dict[str, Any]) -> None:
        """The draft's own Undo: an earlier revision's payload as a new head."""
        from app.services import scene_placement

        with sync_session() as db:
            ed = scene_placement.editable(db, self.edit.user_id, self.edit.item_id, lock=True)
            head = scene_placement._head(db, ed, lock=True)
            scene_placement._write(db, ed, head, payload, "Undo")
            db.commit()

    def forget_visual(self, take: dict[str, Any]) -> None:
        with sync_session() as db:
            db.delete(db.get(PlanItemAsset, uuid.UUID(take["asset_id"])))
            db.commit()

    def undo(self, card: dict[str, Any]) -> dict[str, Any]:
        return self.ok(f"/{card['cutaway_id']}/changes/{card['undo_change_id']}/undo")

    def choose(self, card: dict[str, Any], number: int) -> dict[str, Any]:
        take = card["takes"][number]["take_id"]
        return self.ok(f"/{card['cutaway_id']}/takes/{take}/choose")

    def poll(self, card: dict[str, Any]) -> dict[str, Any]:
        return self.ok(f"/{card['cutaway_id']}/poll")

    def start_another(self, card: dict[str, Any]) -> dict[str, Any]:
        offer = self.ok("/quote", {"cutaway_id": card["cutaway_id"]})
        return self.ok(f"/{card['cutaway_id']}/takes", {"digest": offer["digest"]})

    def card_index(self, card_id: str) -> int:
        from app.services import scene_placement

        with sync_session() as db:
            ed = scene_placement.editable(db, self.edit.user_id, self.edit.item_id, lock=False)
            edit = scene_placement.projected(db, ed).projected
            return scene_placement._card_index(edit, card_id)

    def saved_recipe(self) -> Any:
        """The recipe the phone would render if the creator saved the edit now."""
        from app.services.device_render import device_status
        from tests.e2e_suggestions.test_r9_place_generated_image import commit, load_job

        draft = chain.head(self.edit)
        payload = (draft.snapshot_json or {}).get("editor_payload", {}) if draft else {}
        job = load_job(self.edit)
        variant_id = job.assembly_plan["variants"][0]["variant_id"]
        if "media_overlays" not in payload:
            pass
        elif variant_id == "narrated":
            from tests.routes.test_scene_voiceover import _save

            return _save(self.edit)[1]
        else:
            commit(job, self.edit, media_overlays=list(payload["media_overlays"]))
        return device_status(job, variant_id).request.recipe

    @staticmethod
    def full_screen(recipe: Any) -> list[list[float]]:
        return [
            [round(c.timeline_start, 3), round(c.timeline_start + c.source_duration, 3)]
            for track in recipe.tracks
            if track.id == "subtitled-fullscreen"
            for c in track.clips
        ]

    def ledger(self) -> list[tuple[str, float | None]]:
        with sync_engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT status, settled_cost_usd::float FROM ai_cost_reservations "
                    "WHERE test_run_id = :run ORDER BY created_at"
                ),
                {"run": self.run_id},
            )
            return [tuple(row) for row in rows]


def start(
    monkeypatch,  # noqa: ANN001
    clip: bytes | None = None,
    *,
    keep: Any = KEEP,
    sentences: list[tuple[float, float, str]] = chain.SENTENCES,
) -> Cutaways:
    """A finished Talking edit with a pause cut, and an account that may make clips."""
    edit = chain.seed(monkeypatch, sentences)
    if keep:
        chain.pin_cut(edit, keep, sentences)
    run_id = f"cutaways:{uuid.uuid4()}"
    for key, value in {
        "generated_cutaways_enabled": True,
        "generated_cutaways_user_ids": [str(edit.user_id)],
        "fal_key": SecretStr(FAKE_FAL_KEY),
        "ai_fal_monthly_budget_usd": 100,
        "ai_fal_video_budget_usd": 100,
        "ai_fal_max_request_usd": 1.0,
        "ai_development_monthly_budget_usd": 1000,
        "ai_manual_qa_reservation_approved": True,
        "ai_manual_qa_test_run_id": run_id,
        "ai_manual_qa_max_cost_usd": 2.0,
    }.items():
        monkeypatch.setattr(settings, key, value)
    with sync_session() as db:
        db.get(User, edit.user_id).generated_media_consent_version = GENERATED_MEDIA_CONSENT_VERSION
        db.commit()
    empty = storage.PrefixDeletionResult("verified_empty")
    monkeypatch.setattr(storage, "delete_prefix_verified", lambda _prefix, **_options: empty)
    world = Cutaways(edit, FakeFal(media=clip), run_id)
    monkeypatch.setattr(fal_transport, "_http_client", world.fake.client)
    monkeypatch.setattr(
        jobs,
        "enqueue_poll",
        lambda op, *, attempt, countdown: world.queue.append(("poll", op, attempt)),
    )
    monkeypatch.setattr(jobs, "enqueue_admission", lambda op: world.queue.append(("admit", op, 0)))
    monkeypatch.setattr(jobs, "enqueue_poster", lambda asset_id: None)
    return world


def finish(world: Cutaways) -> None:
    """Leave no takes for another test's sweep and no spend on this database's month."""
    with sync_engine.begin() as connection:
        for table, column, value in (
            ("generated_media_operations", "user_id", world.edit.user_id),
            ("ai_cost_reservations", "test_run_id", world.run_id),
        ):
            connection.execute(text(f"DELETE FROM {table} WHERE {column} = :v"), {"v": value})
    scene_backend.register_backend(None)
    clear_request_context()


def make_it_a_voiceover(
    world: Cutaways, monkeypatch: Any, sentences: list[tuple[float, float, str]] = chain.SENTENCES
) -> None:
    from tests.routes import test_scene_voiceover as voiceover

    voiceover.allow_voiceover(monkeypatch)
    voiceover._pin(world.edit, sentences=sentences)


def offer_joke(
    world: Cutaways, quote: str = JOKE_SETUP, prompt: str = JOKE_PROMPT, mode: str = "punchline"
) -> dict[str, Any]:
    """What chat stores when it offers a clip for ``quote`` (`cutaway_chat.run`). Returns what the
    phone's card sends: the words, the second and the card's own cutaway id."""
    from app.agents.cutaway_prompt import PROMPT_VERSION
    from app.models import CreationThread
    from app.services import cutaways

    with sync_session() as db:
        offer = cutaways.quote_cutaway(
            db, world.edit.user_id, world.edit.item_id, quote=quote, mode=mode
        )
        thread = db.get(CreationThread, world.edit.thread_id, with_for_update=True)
        state = dict(thread.state or {})
        rec = {
            "offer_id": str(uuid.uuid4()),
            "cutaway_id": str(offer.cutaway_id),
            "item_id": str(world.edit.item_id),
            "quote": offer.quote,
            "said_at_s": offer.said_at_s,
            "start_s": offer.start_s,
            "prompt": prompt,
            "prompt_version": PROMPT_VERSION,
            **({"mode": mode, "pitch": "Çimenli bir beyin."} if mode != "cover" else {}),
        }
        offers = dict(state.get("cutaway_offers") or {})
        offers[rec["offer_id"]] = offers[rec["cutaway_id"]] = rec
        state["cutaway_offers"] = offers
        state["cutaway_offer_ids"] = [*(state.get("cutaway_offer_ids") or []), rec["offer_id"]]
        thread.state = state
        db.commit()
    return {"quote": offer.quote, "said_at_s": offer.said_at_s, "cutaway_id": str(offer.cutaway_id)}
