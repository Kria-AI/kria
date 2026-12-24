"""Reviewed camera-roll wording is a creative commitment, not a privacy check."""

import pytest
from fastapi import HTTPException

from app.kria.reply_language import reply_language_for
from app.services.creator_render_contract import creator_contract_deviation_notes
from app.services.media_collection_preparation import note_unpreserved_wording

pytestmark = pytest.mark.journey("kri-492-length-ownership")


def test_enforce_refuses_wording_the_compiler_dropped():
    with pytest.raises(HTTPException) as exc:
        note_unpreserved_wording(["Shown"], ["Reviewed"], mode="enforce", receipts=[])
    assert exc.value.status_code == 422
    assert exc.value.detail == "This project cannot preserve the reviewed on-screen wording"


def test_log_only_notes_dropped_wording_in_both_languages():
    receipts: list[dict] = []
    note_unpreserved_wording(["Shown"], ["Reviewed"], mode="log_only", receipts=receipts)
    assert receipts[0]["check"] == "exact_texts_missing"
    assert receipts[0]["blocking"] is False
    assert receipts[0]["mode"] == "log_only"
    english = creator_contract_deviation_notes(receipts)
    with reply_language_for("tr"):
        turkish = creator_contract_deviation_notes(receipts)
    assert english and turkish and english != turkish
    note_unpreserved_wording(["Same"], ["Same"], mode="log_only", receipts=receipts)
    assert len(receipts) == 1


def test_unknown_mode_still_refuses_dropped_wording():
    with pytest.raises(HTTPException) as exc:
        note_unpreserved_wording(["Shown"], ["Reviewed"], mode="maybe", receipts=[])
    assert exc.value.status_code == 422
