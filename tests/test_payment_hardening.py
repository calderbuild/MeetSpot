"""Hardening regression tests for S-13, S-14, S-16, and S-17."""

import asyncio
import hashlib
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.routers import payment as payment_router
from app.db import payment_crud as payments
from app.db.database import get_db
from app.models import Base, CreditBalance, CreditTransaction, PaymentOrder
from app.payment import revenuecat
from app.payment.signature import SignatureValidator


_REAL_ASYNC_CLIENT = httpx.AsyncClient


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def mem_sessions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def file_sessions(tmp_path):
    db_file = tmp_path / "hardening.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 30},
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _make_payment_app(sessions):
    app = FastAPI()
    app.include_router(payment_router.router)

    async def override_get_db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    return app


def _signed_payload(secret: str, payload: dict) -> dict:
    signed = dict(payload)
    signed["signature"] = SignatureValidator(secret).generate_signature(signed)
    return signed


# --- S-13: /success redirect -------------------------------------------------


@pytest.mark.anyio
async def test_success_redirect_ignores_host_header_and_encodes_checkout_id(
    mem_sessions, monkeypatch
):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app = _make_payment_app(mem_sessions)
    checkout_id = "chk_1&evil=2/x y"
    expected_encoded = quote(checkout_id, safe="")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://evil.example",
        follow_redirects=False,
    ) as client:
        resp = await client.get(
            "/api/payment/success",
            params={"checkout_id": checkout_id},
            headers={"Host": "evil.example"},
        )

    assert resp.status_code in (302, 307)
    location = resp.headers["location"]
    assert "evil.example" not in location
    assert (
        location
        == f"/public/meetspot_finder.html?payment=success&checkout_id={expected_encoded}"
    )


@pytest.mark.anyio
async def test_success_redirect_uses_validated_public_base_url(
    mem_sessions, monkeypatch
):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://meetspot.example.com/")
    app = _make_payment_app(mem_sessions)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://evil.example",
        follow_redirects=False,
    ) as client:
        resp = await client.get(
            "/api/payment/success", params={"checkout_id": "chk_ok"}
        )

    assert resp.status_code in (302, 307)
    assert (
        resp.headers["location"]
        == "https://meetspot.example.com/public/meetspot_finder.html?payment=success&checkout_id=chk_ok"
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad_base",
    [
        "javascript:alert(1)",
        "ftp://example.com",
        "https://user:pass@example.com",
        "https://example.com/subpath",
        "https://example.com?x=1",
        "https://example.com#frag",
        "https://evil.com\r\nX-Test: 1",
    ],
)
async def test_success_redirect_rejects_invalid_public_base_url(
    mem_sessions, monkeypatch, bad_base
):
    monkeypatch.setenv("PUBLIC_BASE_URL", bad_base)
    app = _make_payment_app(mem_sessions)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://evil.example",
        follow_redirects=False,
    ) as client:
        resp = await client.get(
            "/api/payment/success", params={"checkout_id": "chk_1"}
        )

    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == "/public/meetspot_finder.html?payment=success&checkout_id=chk_1"


# --- S-13: /create hides upstream error details ------------------------------


@pytest.mark.anyio
async def test_create_order_returns_generic_502_on_http_error(
    mem_sessions, monkeypatch
):
    monkeypatch.setattr(payment_router, "PAY302_SECRET", "test-secret")
    monkeypatch.setattr(payment_router, "PAY302_APP_ID", "test-app")

    class BoomClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            raise httpx.ConnectError("internal-upstream-host:5432 secret-detail")

    monkeypatch.setattr(payment_router.httpx, "AsyncClient", BoomClient)
    app = _make_payment_app(mem_sessions)

    async with _REAL_ASYNC_CLIENT(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.post("/api/payment/create", json={"credits": 10})

    assert resp.status_code == 502
    assert "internal-upstream-host" not in resp.text
    assert "secret-detail" not in resp.text


@pytest.mark.anyio
async def test_create_order_returns_generic_502_on_upstream_msg_and_bad_json(
    mem_sessions, monkeypatch
):
    monkeypatch.setattr(payment_router, "PAY302_SECRET", "test-secret")
    monkeypatch.setattr(payment_router, "PAY302_APP_ID", "test-app")

    req = httpx.Request("POST", payment_router.PAY302_API_URL)
    responses = [
        httpx.Response(200, json={"code": 4001, "msg": "leaked-upstream-token"}, request=req),
        httpx.Response(200, content=b"not-json", request=req),
    ]

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            return responses.pop(0)

    monkeypatch.setattr(payment_router.httpx, "AsyncClient", FakeClient)
    app = _make_payment_app(mem_sessions)

    async with _REAL_ASYNC_CLIENT(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r1 = await client.post("/api/payment/create", json={"credits": 10})
        r2 = await client.post("/api/payment/create", json={"credits": 10})

    assert r1.status_code == 502
    assert "leaked-upstream-token" not in r1.text
    assert r2.status_code == 502


# --- S-13: /webhook validation -----------------------------------------------


@pytest.mark.anyio
async def test_webhook_rejects_malformed_json_and_non_dict(mem_sessions, monkeypatch):
    monkeypatch.setattr(payment_router, "PAY302_SECRET", "test-secret")
    monkeypatch.setattr(payment_router, "PAY302_APP_ID", "test-app")
    app = _make_payment_app(mem_sessions)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        bad_json = await client.post(
            "/api/payment/webhook",
            content=b"{broken",
            headers={"content-type": "application/json"},
        )
        non_dict = await client.post("/api/payment/webhook", json=["not", "a", "dict"])

    assert bad_json.status_code == 400
    assert non_dict.status_code == 400


@pytest.mark.anyio
@pytest.mark.parametrize("bad_sig", [123, False, ["abc"], {"sig": "x"}])
async def test_webhook_rejects_non_string_signature(mem_sessions, monkeypatch, bad_sig):
    monkeypatch.setattr(payment_router, "PAY302_SECRET", "test-secret")
    monkeypatch.setattr(payment_router, "PAY302_APP_ID", "test-app")
    app = _make_payment_app(mem_sessions)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.post(
            "/api/payment/webhook",
            json={"app_id": "test-app", "signature": bad_sig},
            headers={"302_signature": "fallback-header-sig"},
        )

    assert resp.status_code == 400


@pytest.mark.anyio
async def test_webhook_rejects_bool_status_amount_mismatch_and_reused_payment_order(
    mem_sessions, monkeypatch
):
    secret = "wh-secret"
    monkeypatch.setattr(payment_router, "PAY302_SECRET", secret)
    monkeypatch.setattr(payment_router, "PAY302_APP_ID", "test-app")

    async with mem_sessions() as db:
        order1 = await payments.create_order(db, "user-a", 100, 10, "chk-1")
        order2 = await payments.create_order(db, "user-b", 100, 10, "chk-2")
        order1_id, order2_id = order1.id, order2.id

    app = _make_payment_app(mem_sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # payment_status=True must not equal 1
        r_bool_status = await client.post(
            "/api/payment/webhook",
            json=_signed_payload(
                secret,
                {
                    "app_id": "test-app",
                    "payment_status": True,
                    "payment_amount": 100,
                    "payment_order": "po-bool",
                    "metadata": {"order_id": order1_id},
                },
            ),
        )
        assert r_bool_status.status_code == 400

        # Missing payment_amount
        r_no_amount = await client.post(
            "/api/payment/webhook",
            json=_signed_payload(
                secret,
                {
                    "app_id": "test-app",
                    "payment_status": 1,
                    "payment_order": "po-noamt",
                    "metadata": {"order_id": order1_id},
                },
            ),
        )
        assert r_no_amount.status_code == 400

        # Boolean payment_amount
        r_bool_amount = await client.post(
            "/api/payment/webhook",
            json=_signed_payload(
                secret,
                {
                    "app_id": "test-app",
                    "payment_status": 1,
                    "payment_amount": True,
                    "payment_order": "po-boolamt",
                    "metadata": {"order_id": order1_id},
                },
            ),
        )
        assert r_bool_amount.status_code == 400

        # Amount mismatch
        r_mismatch = await client.post(
            "/api/payment/webhook",
            json=_signed_payload(
                secret,
                {
                    "app_id": "test-app",
                    "payment_status": 1,
                    "payment_amount": 1,
                    "payment_order": "po-mismatch",
                    "metadata": {"order_id": order1_id},
                },
            ),
        )
        assert r_mismatch.status_code == 400

        # Valid webhook marks order1 paid and grants credits once
        valid_body = _signed_payload(
            secret,
            {
                "app_id": "test-app",
                "payment_status": 1,
                "payment_amount": 100,
                "payment_order": "po-shared",
                "metadata": {"order_id": order1_id},
            },
        )
        r_ok = await client.post("/api/payment/webhook", json=valid_body)
        assert r_ok.status_code == 200
        # Idempotent retry for same order with same payment_order
        r_retry = await client.post("/api/payment/webhook", json=valid_body)
        assert r_retry.status_code == 200

        # Reusing po-shared on order2 must be rejected
        r_reuse = await client.post(
            "/api/payment/webhook",
            json=_signed_payload(
                secret,
                {
                    "app_id": "test-app",
                    "payment_status": 1,
                    "payment_amount": 100,
                    "payment_order": "po-shared",
                    "metadata": {"order_id": order2_id},
                },
            ),
        )
        assert r_reuse.status_code == 409

    async with mem_sessions() as db:
        o1 = await payments.get_order_by_id(db, order1_id)
        o2 = await payments.get_order_by_id(db, order2_id)
        assert o1.status == "paid"
        assert o2.status == "pending"
        b1 = await payments.get_or_create_balance(db, "user-a")
        assert b1.balance == 10
        txns = (await db.scalars(select(CreditTransaction))).all()
        assert len(txns) == 1


# --- S-14: signature validator hardening -------------------------------------


def test_signature_fails_closed_on_missing_or_bool_timestamp(monkeypatch):
    monkeypatch.setattr("app.payment.signature.time.time", lambda: 1000)
    validator = SignatureValidator("sig-secret")

    params_no_ts = {"order": "o-1"}
    sig_no_ts = validator.generate_signature(params_no_ts)
    assert validator.validate(params_no_ts, sig_no_ts, timestamp_tolerance=60) is False

    monkeypatch.setattr("app.payment.signature.time.time", lambda: 1)
    params_bool_ts = {"order": "o-1", "timestamp": True}
    sig_bool_ts = validator.generate_signature(params_bool_ts)
    assert (
        validator.validate(params_bool_ts, sig_bool_ts, timestamp_tolerance=60) is False
    )


@pytest.mark.parametrize("bad_sig", [None, 123, b"abc", "签名非ascii"])
def test_signature_rejects_non_str_and_non_ascii_without_error(bad_sig):
    validator = SignatureValidator("sig-secret")
    assert validator.validate({"order": "o-1"}, bad_sig) is False


# --- S-16: revenuecat logs hashed user id ------------------------------------


def test_revenuecat_logs_hashed_user_id(monkeypatch):
    monkeypatch.setenv("REVENUECAT_SECRET_KEY", "sk_test_dummy")
    revenuecat._cache.clear()
    raw_user_id = "alice-secret-id-999"
    expected_hash = hashlib.sha256(raw_user_id.encode("utf-8")).hexdigest()[:12]
    logged: list[str] = []

    monkeypatch.setattr(revenuecat.logger, "info", lambda msg: logged.append(str(msg)))

    real_client = httpx.AsyncClient

    def handler(request):
        return httpx.Response(
            200, json={"subscriber": {"entitlements": {"meetspot_pro": {"expires_date": None}}}}
        )

    monkeypatch.setattr(
        revenuecat.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )

    assert asyncio.run(revenuecat.has_pro(raw_user_id)) is True
    assert len(logged) == 1
    assert raw_user_id not in logged[0]
    assert expected_hash in logged[0]


# --- S-17: unique constraints and atomic credits -----------------------------


@pytest.mark.anyio
async def test_unique_constraints_enforce_non_null_uniqueness_and_allow_nulls(mem_sessions):
    async with mem_sessions() as db:
        db.add(CreditTransaction(user_identifier="u1", amount=-1, order_id=None))
        db.add(CreditTransaction(user_identifier="u1", amount=-1, order_id=None))
        db.add(
            PaymentOrder(
                user_identifier="u1",
                amount_cents=100,
                credits=1,
                pay302_payment_order=None,
            )
        )
        db.add(
            PaymentOrder(
                user_identifier="u1",
                amount_cents=100,
                credits=1,
                pay302_payment_order=None,
            )
        )
        await db.commit()

    async with mem_sessions() as db:
        db.add(CreditTransaction(user_identifier="u1", amount=1, order_id="dup-order"))
        await db.commit()
    async with mem_sessions() as db:
        db.add(CreditTransaction(user_identifier="u2", amount=1, order_id="dup-order"))
        with pytest.raises(IntegrityError):
            await db.commit()

    async with mem_sessions() as db:
        db.add(
            PaymentOrder(
                user_identifier="u1",
                amount_cents=100,
                credits=1,
                pay302_payment_order="dup-po",
            )
        )
        await db.commit()
    async with mem_sessions() as db:
        db.add(
            PaymentOrder(
                user_identifier="u2",
                amount_cents=100,
                credits=1,
                pay302_payment_order="dup-po",
            )
        )
        with pytest.raises(IntegrityError):
            await db.commit()


@pytest.mark.anyio
async def test_get_or_create_balance_handles_integrity_error(mem_sessions, monkeypatch):
    async with mem_sessions() as db:
        db.add(CreditBalance(user_identifier="race-user", balance=7, total_purchased=7))
        await db.commit()

    async with mem_sessions() as db:
        original_execute = db.execute
        select_calls = {"n": 0}

        async def racing_execute(stmt, *args, **kwargs):
            # Simulate initial SELECT missing the row, then concurrent insert winning.
            if "credit_balances" in str(stmt) and select_calls["n"] == 0:
                select_calls["n"] += 1
                return await original_execute(
                    select(CreditBalance).where(CreditBalance.user_identifier == "__missing__")
                )
            return await original_execute(stmt, *args, **kwargs)

        monkeypatch.setattr(db, "execute", racing_execute)
        bal = await payments._get_or_create_balance_no_commit(db, "race-user")
        assert bal.user_identifier == "race-user"
        assert bal.balance == 7


@pytest.mark.anyio
async def test_concurrent_credit_grants_consumes_and_order_payment(file_sessions):
    async def grant_once(i: int):
        async with file_sessions() as db:
            return await payments.add_credits(db, "conc-user", 5, description=f"g-{i}")

    await asyncio.gather(*(grant_once(i) for i in range(10)))
    async with file_sessions() as db:
        bal = await payments.get_or_create_balance(db, "conc-user")
        assert (bal.balance, bal.total_purchased) == (50, 50)

    # Set up balance=3 and fire 8 concurrent consumes of 1 each.
    async with file_sessions() as db:
        await payments.add_credits(db, "spend-user", 3, description="seed")

    async def consume_once():
        async with file_sessions() as db:
            return await payments.consume_credit(db, "spend-user", 1, description="use")

    results = await asyncio.gather(*(consume_once() for _ in range(8)))
    succeeded = [r for r in results if r is not None]
    assert len(succeeded) == 3
    async with file_sessions() as db:
        bal = await payments.get_or_create_balance(db, "spend-user")
        assert (bal.balance, bal.total_consumed) == (0, 3)
        debits = (
            await db.scalars(
                select(CreditTransaction).where(
                    CreditTransaction.user_identifier == "spend-user",
                    CreditTransaction.amount < 0,
                )
            )
        ).all()
        assert len(debits) == 3

    # Concurrent webhook callbacks for the same order credit exactly once.
    async with file_sessions() as db:
        order = await payments.create_order(db, "buyer", 200, 10, "chk-conc")
        order_id = order.id

    async def mark_paid():
        async with file_sessions() as db:
            return await payments.mark_order_paid_and_grant_credits(
                db, order_id, "po-conc", expected_amount_cents=200
            )

    await asyncio.gather(*(mark_paid() for _ in range(6)))
    async with file_sessions() as db:
        bal = await payments.get_or_create_balance(db, "buyer")
        assert (bal.balance, bal.total_purchased) == (10, 10)
        txns = (
            await db.scalars(
                select(CreditTransaction).where(CreditTransaction.order_id == order_id)
            )
        ).all()
        assert len(txns) == 1
