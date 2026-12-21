from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.config import settings
from app.database import sync_session
from app.models import AiCostReservation, BillingReconciliation
from app.services import billing_reconciliation as reconciliation_service
from app.services.billing_reconciliation import BillingExportResult, ReconciliationResult
from app.tasks import billing_reconciliation
from tests.postgres_required import postgres_required

_REAL_RECONCILIATION_DATES = billing_reconciliation._reconciliation_dates


def _seed_matched_lookback(target: date, *, exclude: set[date]) -> None:
    oldest = target - timedelta(days=billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS)
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(
                BillingReconciliation.usage_date >= oldest,
                BillingReconciliation.usage_date <= target,
            )
        )
        for offset in range(1, billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS + 1):
            usage_date = target - timedelta(days=offset)
            if usage_date in exclude:
                continue
            db.add(
                BillingReconciliation(
                    usage_date=usage_date,
                    status="matched",
                    threshold_pct=settings.billing_reconciliation_threshold_pct,
                    cloud_costs_usd={},
                    ledger_costs_usd={},
                    differences={},
                    export_watermark=datetime.now(UTC),
                )
            )
        db.commit()


@pytest.fixture(autouse=True)
def _single_reconciliation_day(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        billing_reconciliation,
        "_reconciliation_dates",
        lambda target: [target],
    )


def test_actionable_incomplete_reconciliation_alerts() -> None:
    unmapped = ReconciliationResult(
        usage_date=datetime.now(UTC).date(),
        status="incomplete",
        cloud_costs_usd={"unmapped": 1.0},
        ledger_costs_usd={},
        differences={"unmapped": {"threshold_exceeded": True}},
        export_watermark=datetime.now(UTC),
    )
    missing_export = ReconciliationResult(
        usage_date=datetime.now(UTC).date(),
        status="incomplete",
        cloud_costs_usd={},
        ledger_costs_usd={},
        differences={},
        export_watermark=None,
    )

    assert billing_reconciliation._actionable_reconciliation(unmapped)
    assert billing_reconciliation._actionable_reconciliation(missing_export)


@pytest.fixture
def reconciliation_day(monkeypatch: pytest.MonkeyPatch):
    db_name = make_url(settings.database_url).database or ""
    if not db_name.endswith("_test"):
        pytest.skip(f"refusing to write to non-test database {db_name!r}")
    try:
        with sync_session() as probe:
            probe.execute(text("SELECT 1 FROM billing_reconciliations LIMIT 0"))
    except OperationalError as exc:
        pytest.skip(f"Postgres not reachable for billing integration test: {exc!r}")
    except ProgrammingError as exc:
        pytest.fail(f"nova_test was not migrated to the billing schema: {exc!r}")

    usage_date = (
        datetime.now(UTC) - timedelta(days=settings.billing_reconciliation_delay_days)
    ).date()
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(BillingReconciliation.usage_date == usage_date)
        )
        db.commit()
    monkeypatch.setattr(settings, "billing_reconciliation_enabled", True)
    yield usage_date
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(BillingReconciliation.usage_date == usage_date)
        )
        db.commit()


def test_mismatch_is_persisted_and_alerted_exactly_once(
    reconciliation_day, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = ReconciliationResult(
        usage_date=reconciliation_day,
        status="mismatch",
        cloud_costs_usd={"production": 1.0},
        ledger_costs_usd={"production": 0.5},
        differences={
            "production": {
                "cloud_usd": 1.0,
                "ledger_usd": 0.5,
                "relative_difference": 0.5,
                "threshold_exceeded": True,
            }
        },
        export_watermark=datetime.now(UTC),
    )
    publish = MagicMock()
    monkeypatch.setattr(billing_reconciliation, "reconcile_usage_date", lambda _date: result)
    monkeypatch.setattr(billing_reconciliation, "publish_reconciliation_alert", publish)

    first = billing_reconciliation.reconcile_ai_billing.run()
    second = billing_reconciliation.reconcile_ai_billing.run()

    assert first == {
        "usage_date": reconciliation_day.isoformat(),
        "status": "mismatch",
        "alerted": True,
    }
    assert second == {
        "usage_date": reconciliation_day.isoformat(),
        "status": "mismatch",
        "alerted": False,
    }
    publish.assert_called_once_with(result)
    with sync_session() as db:
        persisted = db.scalar(
            select(BillingReconciliation).where(
                BillingReconciliation.usage_date == reconciliation_day
            )
        )
        assert persisted is not None
        assert persisted.alerted_at is not None
        assert persisted.cloud_costs_usd == {"production": 1.0}


def test_alert_failure_leaves_row_retryable(
    reconciliation_day, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = ReconciliationResult(
        usage_date=reconciliation_day,
        status="mismatch",
        cloud_costs_usd={"lab": 0.2},
        ledger_costs_usd={"lab": 0.0},
        differences={"lab": {"threshold_exceeded": True}},
        export_watermark=datetime.now(UTC),
    )
    publish = MagicMock(side_effect=[RuntimeError("pubsub unavailable"), None])
    monkeypatch.setattr(billing_reconciliation, "reconcile_usage_date", lambda _date: result)
    monkeypatch.setattr(billing_reconciliation, "publish_reconciliation_alert", publish)

    first = billing_reconciliation.reconcile_ai_billing.run()
    second = billing_reconciliation.reconcile_ai_billing.run()

    assert first is not None and first["alerted"] is False
    assert second is not None and second["alerted"] is True
    assert publish.call_count == 2


def test_alert_claim_is_atomic_and_durable(
    reconciliation_day, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = ReconciliationResult(
        usage_date=reconciliation_day,
        status="mismatch",
        cloud_costs_usd={"development": 0.2},
        ledger_costs_usd={"development": 0.0},
        differences={"development": {"threshold_exceeded": True}},
        export_watermark=datetime.now(UTC),
    )

    row_id, first_claim = billing_reconciliation._persist(result)
    same_row_id, overlapping_claim = billing_reconciliation._persist(result)

    assert same_row_id == row_id
    assert first_claim is not None
    assert overlapping_claim is None
    with sync_session() as db:
        row = db.get(BillingReconciliation, row_id)
        assert row is not None
        assert row.alert_claim_id == first_claim
        assert row.alert_claim_expires_at is not None

    billing_reconciliation._release_alert_claim(row_id, first_claim)
    _, retry_claim = billing_reconciliation._persist(result)
    assert retry_claim is not None
    assert retry_claim != first_claim


def test_terminal_query_failure_is_persisted_alerted_and_not_raised(
    reconciliation_day, monkeypatch: pytest.MonkeyPatch
) -> None:
    query = MagicMock(side_effect=RuntimeError("billing export unavailable"))
    publish = MagicMock()
    monkeypatch.setattr(billing_reconciliation, "reconcile_usage_date", query)
    monkeypatch.setattr(billing_reconciliation, "publish_reconciliation_alert", publish)

    result = billing_reconciliation.reconcile_ai_billing.run()

    assert result == {
        "usage_date": reconciliation_day.isoformat(),
        "status": "failed",
        "alerted": True,
    }
    published = publish.call_args.args[0]
    assert published.status == "failed"
    assert published.error_detail == "RuntimeError: billing export unavailable"
    with sync_session() as db:
        row = db.scalar(
            select(BillingReconciliation).where(
                BillingReconciliation.usage_date == reconciliation_day
            )
        )
        assert row is not None
        assert row.status == "failed"
        assert row.alerted_at is not None
        assert row.error_detail == "RuntimeError: billing export unavailable"


def test_unsent_failure_alert_is_retried_before_reconciliation_is_overwritten(
    reconciliation_day, monkeypatch: pytest.MonkeyPatch
) -> None:
    query = MagicMock(side_effect=RuntimeError("billing export unavailable"))
    publish = MagicMock(side_effect=[RuntimeError("pubsub down"), None])
    monkeypatch.setattr(billing_reconciliation, "reconcile_usage_date", query)
    monkeypatch.setattr(billing_reconciliation, "publish_reconciliation_alert", publish)

    first = billing_reconciliation.reconcile_ai_billing.run()
    second = billing_reconciliation.reconcile_ai_billing.run()

    assert first is not None and first["alerted"] is False
    assert second is not None and second["alerted"] is True
    assert query.call_count == 1
    assert publish.call_count == 2


def test_reconciliation_dates_includes_bounded_recent_failed_backlog(
    reconciliation_day,
) -> None:
    # Exercise the real selector rather than the autouse single-day shim.
    older = reconciliation_day - timedelta(days=2)
    _seed_matched_lookback(reconciliation_day, exclude={older})
    with sync_session() as db:
        db.add(
            BillingReconciliation(
                usage_date=older,
                status="failed",
                threshold_pct=settings.billing_reconciliation_threshold_pct,
                cloud_costs_usd={},
                ledger_costs_usd={},
                differences={},
                error_detail="prior failure",
            )
        )
        db.commit()
    try:
        dates = _REAL_RECONCILIATION_DATES(reconciliation_day)
        assert older in dates
        assert reconciliation_day in dates
        assert len(dates) <= billing_reconciliation._RECONCILIATION_BATCH
    finally:
        with sync_session() as db:
            db.execute(
                delete(BillingReconciliation).where(BillingReconciliation.usage_date == older)
            )
            db.commit()


def test_reconciliation_dates_recovers_missing_prior_days(reconciliation_day) -> None:
    missing = reconciliation_day - timedelta(days=1)
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(
                BillingReconciliation.usage_date
                >= reconciliation_day
                - timedelta(days=billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS),
                BillingReconciliation.usage_date <= reconciliation_day,
            )
        )
        for offset in range(2, billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS + 1):
            usage_date = reconciliation_day - timedelta(days=offset)
            db.add(
                BillingReconciliation(
                    usage_date=usage_date,
                    status="matched",
                    threshold_pct=settings.billing_reconciliation_threshold_pct,
                    cloud_costs_usd={},
                    ledger_costs_usd={},
                    differences={},
                    export_watermark=datetime.now(UTC),
                )
            )
        db.commit()

    dates = _REAL_RECONCILIATION_DATES(reconciliation_day)

    assert missing in dates
    assert reconciliation_day in dates
    assert len(dates) <= billing_reconciliation._RECONCILIATION_BATCH

    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(
                BillingReconciliation.usage_date
                >= reconciliation_day
                - timedelta(days=billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS),
                BillingReconciliation.usage_date < reconciliation_day,
            )
        )
        db.commit()


def test_reconciliation_dates_drains_a_full_lookback_after_long_outage(
    reconciliation_day,
) -> None:
    oldest_missing = reconciliation_day - timedelta(
        days=billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS
    )
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(
                BillingReconciliation.usage_date >= oldest_missing,
                BillingReconciliation.usage_date <= reconciliation_day,
            )
        )
        db.commit()

    dates = _REAL_RECONCILIATION_DATES(reconciliation_day)

    assert oldest_missing in dates
    assert reconciliation_day in dates
    assert len(dates) == billing_reconciliation._RECONCILIATION_BATCH


def test_missing_dates_are_not_starved_by_persistent_failed_rows(
    reconciliation_day,
) -> None:
    missing = reconciliation_day - timedelta(days=1)
    oldest = reconciliation_day - timedelta(
        days=billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS
    )
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(
                BillingReconciliation.usage_date >= oldest,
                BillingReconciliation.usage_date <= reconciliation_day,
            )
        )
        for offset in range(2, 10):
            db.add(
                BillingReconciliation(
                    usage_date=reconciliation_day - timedelta(days=offset),
                    status="failed",
                    threshold_pct=settings.billing_reconciliation_threshold_pct,
                    cloud_costs_usd={},
                    ledger_costs_usd={},
                    differences={},
                    error_detail="persistent export failure",
                )
            )
        db.commit()

    dates = _REAL_RECONCILIATION_DATES(reconciliation_day)

    assert missing in dates
    assert reconciliation_day in dates


def test_oldest_actionable_row_keeps_a_slot_beside_missing_backlog(
    reconciliation_day,
) -> None:
    boundary = reconciliation_day - timedelta(
        days=billing_reconciliation._RECONCILIATION_LOOKBACK_DAYS
    )
    with sync_session() as db:
        db.execute(
            delete(BillingReconciliation).where(
                BillingReconciliation.usage_date >= boundary,
                BillingReconciliation.usage_date <= reconciliation_day,
            )
        )
        db.add(
            BillingReconciliation(
                usage_date=boundary,
                status="mismatch",
                threshold_pct=settings.billing_reconciliation_threshold_pct,
                cloud_costs_usd={"production": 1.0},
                ledger_costs_usd={"production": 0.0},
                differences={"production": {"threshold_exceeded": True}},
                export_watermark=datetime.now(UTC),
            )
        )
        db.commit()

    dates = _REAL_RECONCILIATION_DATES(reconciliation_day)

    assert boundary in dates
    assert reconciliation_day in dates
    assert len(dates) == billing_reconciliation._RECONCILIATION_BATCH


def test_reconciliation_dates_retries_prior_unsent_mismatch(reconciliation_day) -> None:
    older = reconciliation_day - timedelta(days=2)
    _seed_matched_lookback(reconciliation_day, exclude={older})
    with sync_session() as db:
        db.add(
            BillingReconciliation(
                usage_date=older,
                status="mismatch",
                threshold_pct=settings.billing_reconciliation_threshold_pct,
                cloud_costs_usd={"development": 1.0},
                ledger_costs_usd={"development": 0.0},
                differences={"development": {"threshold_exceeded": True}},
                export_watermark=datetime.now(UTC),
            )
        )
        db.commit()
    try:
        dates = _REAL_RECONCILIATION_DATES(reconciliation_day)
        assert older in dates
    finally:
        with sync_session() as db:
            db.execute(
                delete(BillingReconciliation).where(BillingReconciliation.usage_date == older)
            )
            db.commit()


# KRI-1867. The bill fetched is Google Cloud Billing for the mapped Gemini projects, while the
# ledger also holds OpenAI, Anthropic, fal and Cloud Vision spend. Each test below runs one closed
# day through the real per-day task step on Postgres: ledger query, comparison, persisted row and
# alert claim. Only the BigQuery download and the Pub/Sub send are replaced. Every test owns a
# distinct day in 2001, which no other test writes, because the ledger query sums every settled
# row of its day.
_GEMINI_PROD_PROJECT = "nova-gemini-prod"
_LEDGER_TEST_KEY = "kri1867-ledger-test"


def _ledger_database_problem() -> str | None:
    name = make_url(settings.database_url).database or ""
    if not name.endswith("_test"):
        return f"refusing to write to non-test database {name!r}"
    try:
        with sync_session() as probe:
            probe.execute(
                text("SELECT 1 FROM ai_cost_reservations, billing_reconciliations LIMIT 0")
            )
    except (OperationalError, ProgrammingError) as exc:
        return f"Postgres not reachable or not migrated for the ledger tests: {exc!r}"
    return None


def _day_bounds(usage_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(usage_date, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def _clear_ledger_day(usage_date: date) -> None:
    start, end = _day_bounds(usage_date)
    with sync_session() as db:
        db.execute(
            delete(AiCostReservation).where(
                AiCostReservation.idempotency_key.like(f"{_LEDGER_TEST_KEY}:%"),
                AiCostReservation.provider_started_at >= start,
                AiCostReservation.provider_started_at < end,
            )
        )
        db.execute(
            delete(BillingReconciliation).where(BillingReconciliation.usage_date == usage_date)
        )
        db.commit()


class _LedgerDay:
    def __init__(self, usage_date: date, bills: dict[date, float], publish: MagicMock) -> None:
        self.usage_date = usage_date
        self._bills = bills
        self.publish = publish

    def settle(
        self,
        provider: str,
        cost_usd: float,
        *,
        purpose: str = "production",
        principal: str = "customer",
    ) -> None:
        started = datetime.combine(self.usage_date, time(12), tzinfo=UTC)
        with sync_session() as db:
            db.add(
                AiCostReservation(
                    idempotency_key=f"{_LEDGER_TEST_KEY}:{uuid.uuid4()}",
                    environment="production",
                    usage_purpose=purpose,
                    feature="kri1867_ledger_test",
                    provider=provider,
                    requested_model="test-model",
                    principal_type=principal,
                    status="settled",
                    estimated_cost_usd=cost_usd,
                    settled_cost_usd=cost_usd,
                    price_version="test",
                    period_start=started,
                    expires_at=started + timedelta(hours=1),
                    provider_started_at=started,
                    settled_at=started + timedelta(minutes=1),
                )
            )
            db.commit()

    def reconcile(self, *, google_bill_usd: float) -> dict[str, object]:
        self._bills[self.usage_date] = google_bill_usd
        return billing_reconciliation._process_usage_date(self.usage_date)

    def persisted(self) -> BillingReconciliation:
        with sync_session() as db:
            row = db.scalar(
                select(BillingReconciliation).where(
                    BillingReconciliation.usage_date == self.usage_date
                )
            )
        assert row is not None
        return row


@pytest.fixture
def ledger_day(monkeypatch: pytest.MonkeyPatch):
    problem = _ledger_database_problem()
    if problem and postgres_required():
        pytest.fail(problem, pytrace=False)
    if problem:
        pytest.skip(problem)

    bills: dict[date, float] = {}
    publish = MagicMock()

    def bigquery_export(_targets, usage_date: date, **_kwargs) -> BillingExportResult:
        return BillingExportResult(
            project_costs_usd={_GEMINI_PROD_PROJECT: bills[usage_date]},
            export_watermark=datetime.now(UTC),
        )

    account = "AAAAAA-BBBBBB-CCCCCC"
    monkeypatch.setattr(
        settings,
        "billing_export_targets_json",
        json.dumps(
            [
                {
                    "billing_account_id": account,
                    "project_id": "nova-finops",
                    "dataset_id": "all_billing_data",
                    "table_id": f"gcp_billing_export_v1_{account.replace('-', '_')}",
                    "location": "EU",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        settings,
        "billing_project_environment_map_json",
        json.dumps({_GEMINI_PROD_PROJECT: "production"}),
    )
    monkeypatch.setattr(reconciliation_service, "_query_export", bigquery_export)
    monkeypatch.setattr(billing_reconciliation, "publish_reconciliation_alert", publish)

    opened: list[date] = []

    def open_day(usage_date: date) -> _LedgerDay:
        _clear_ledger_day(usage_date)
        opened.append(usage_date)
        return _LedgerDay(usage_date, bills, publish)

    yield open_day
    for usage_date in opened:
        _clear_ledger_day(usage_date)


def test_other_providers_do_not_count_against_the_google_bill(ledger_day) -> None:
    day = ledger_day(date(2001, 1, 2))
    day.settle("google", 1.0)
    day.settle("openai", 0.4)
    day.settle("anthropic", 0.3)
    day.settle("fal", 2.0)
    # Which project bills Cloud Vision is the owner's open question (KRI-1867 U1). Until it is
    # answered, its spend is listed beside the comparison, never inside it.
    day.settle("google-cloud-vision", 0.05)

    outcome = day.reconcile(google_bill_usd=1.0)

    assert outcome == {"usage_date": "2001-01-02", "status": "matched", "alerted": False}
    day.publish.assert_not_called()
    row = day.persisted()
    assert row.differences["production"]["cloud_cost_usd"] == 1.0
    assert row.differences["production"]["ledger_cost_usd"] == 1.0
    assert row.differences["production"]["threshold_exceeded"] is False
    assert row.ledger_costs_usd["production"] == 1.0
    assert row.ledger_costs_usd["production:no_bill_source:openai"] == 0.4
    assert row.ledger_costs_usd["production:no_bill_source:anthropic"] == 0.3
    assert row.ledger_costs_usd["production:no_bill_source:fal"] == 2.0
    assert row.ledger_costs_usd["production:no_bill_source:google-cloud-vision"] == 0.05


def test_a_real_google_difference_still_alerts_beside_fal_rows(ledger_day) -> None:
    # Gemini billed $2 but the ledger recorded $1 of Gemini calls. Mixed in, the $1 of fal spend
    # would make the totals agree and hide the missing Gemini dollar.
    day = ledger_day(date(2001, 1, 3))
    day.settle("google", 1.0)
    day.settle("fal", 1.0)

    outcome = day.reconcile(google_bill_usd=2.0)

    assert outcome == {"usage_date": "2001-01-03", "status": "mismatch", "alerted": True}
    day.publish.assert_called_once()
    published = day.publish.call_args.args[0]
    assert published.status == "mismatch"
    assert published.differences["production"] == {
        "cloud_cost_usd": 2.0,
        "ledger_cost_usd": 1.0,
        "absolute_usd": 1.0,
        "relative": 0.5,
        "threshold_exceeded": True,
    }
    assert published.ledger_costs_usd["production:no_bill_source:fal"] == 1.0
    assert day.persisted().alerted_at is not None


def test_breakdowns_add_up_to_the_compared_total(ledger_day) -> None:
    day = ledger_day(date(2001, 1, 4))
    day.settle("google", 1.0, purpose="production", principal="customer")
    day.settle("google", 0.5, purpose="live_eval", principal="internal")
    day.settle("fal", 2.0, purpose="production", principal="customer")
    day.settle("openai", 0.25, purpose="release_canary", principal="system")

    outcome = day.reconcile(google_bill_usd=1.5)

    assert outcome["status"] == "matched"
    ledger = day.persisted().ledger_costs_usd
    assert ledger["production"] == 1.5
    purposes = {k: v for k, v in ledger.items() if k.startswith("production:purpose:")}
    principals = {k: v for k, v in ledger.items() if k.startswith("production:principal:")}
    assert purposes == {"production:purpose:production": 1.0, "production:purpose:live_eval": 0.5}
    assert principals == {
        "production:principal:customer": 1.0,
        "production:principal:internal": 0.5,
    }
    assert sum(purposes.values()) == pytest.approx(ledger["production"])
    assert sum(principals.values()) == pytest.approx(ledger["production"])


def test_an_unlisted_provider_is_reported_not_compared(ledger_day) -> None:
    # A provider nobody has decided a bill source for must never be compared with Google's bill.
    day = ledger_day(date(2001, 1, 5))
    day.settle("google", 1.0)
    day.settle("newco", 3.0)

    outcome = day.reconcile(google_bill_usd=1.0)

    assert outcome["status"] == "matched"
    day.publish.assert_not_called()
    ledger = day.persisted().ledger_costs_usd
    assert ledger["production:no_bill_source:newco"] == 3.0
    assert ledger["production"] == 1.0
    assert ledger["production:purpose:production"] == 1.0
    assert ledger["production:principal:customer"] == 1.0
