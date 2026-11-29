"""Persistence contracts exercised with fresh sessions against one in-memory database."""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import crud, payment_crud as payments
from app.models import Base, CreditTransaction, FreeUsageLog


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def sessions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_user_lookup_and_last_login_persist(sessions):
    async with sessions() as db:
        assert await crud.get_user_by_phone(db, "0000001234") is None
        user = await crud.create_user(db, "0000001234")
        user_id = user.id
        assert user.nickname == "用户1234"
        await crud.touch_last_login(db, user)
    async with sessions() as db:
        by_id = await crud.get_user_by_id(db, user_id)
        by_phone = await crud.get_user_by_phone(db, "0000001234")
        assert by_id is by_phone
        assert by_phone.last_login is not None
        assert await crud.get_user_by_id(db, "missing") is None


async def test_payment_retries_and_late_timeout_only_credit_once(sessions):
    async with sessions() as db:
        order = await payments.create_order(db, "member", 300, 3, "checkout")
        assert order.status == "pending"
        order_id = order.id
    async with sessions() as db:
        paid = await payments.mark_order_paid_and_grant_credits(db, order_id, "receipt")
        paid_at = paid.paid_at
        assert paid_at is not None
    async with sessions.begin() as db:
        await payments.mark_order_paid_and_grant_credits(db, order_id, "second-receipt")
        await payments.mark_order_status_if_unpaid(db, order_id, "timeout")
    async with sessions() as db:
        paid = await payments.get_order_by_checkout_id(db, "checkout")
        assert (paid.id, paid.status, paid.pay302_payment_order, paid.paid_at) == (
            order_id,
            "paid",
            "receipt",
            paid_at,
        )
        balance = await payments.get_or_create_balance(db, "member")
        assert (balance.balance, balance.total_purchased) == (3, 3)
        ledger = (await db.scalars(select(CreditTransaction))).all()
        assert [(entry.order_id, entry.amount) for entry in ledger] == [(order_id, 3)]


async def test_rolled_back_callback_leaves_order_retryable(sessions):
    async with sessions() as db:
        order_id = (await payments.create_order(db, "member", 200, 2)).id
    async with sessions() as db:
        await db.begin()
        await payments.mark_order_paid_and_grant_credits(db, order_id, "receipt")
        await db.rollback()
    async with sessions() as db:
        assert (await payments.get_order_by_id(db, order_id)).status == "pending"
        assert not (await db.scalars(select(CreditTransaction))).all()
    async with sessions() as db:
        assert (
            await payments.mark_order_status_if_unpaid(db, order_id, "failed")
        ).status == "failed"
    async with sessions() as db:
        assert (await payments.get_order_by_id(db, order_id)).status == "failed"
        assert (
            await payments.mark_order_status_if_unpaid(db, "missing", "failed") is None
        )
        assert await payments.mark_order_paid_and_grant_credits(db, "missing") is None


async def test_credit_balance_and_ledger_survive_rejected_debit(sessions):
    async with sessions() as db:
        await payments.add_credits(db, "member", 4, description="opening credit")
        assert (await payments.consume_credit(db, "member", 3)).balance == 1
        assert await payments.consume_credit(db, "member", 2) is None
    async with sessions() as db:
        balance = await payments.get_or_create_balance(db, "member")
        assert (balance.balance, balance.total_purchased, balance.total_consumed) == (
            1,
            4,
            3,
        )
        amounts = (await db.scalars(select(CreditTransaction.amount))).all()
        assert sorted(amounts) == [-3, 4]


async def test_daily_free_usage_scopes_limits_by_day_and_ip(sessions, monkeypatch):
    # SQLite timestamps default to UTC. Use its day boundary on every runner.
    class DatabaseDate(date):
        @classmethod
        def today(cls):
            return datetime.now(timezone.utc).date()

    monkeypatch.setattr(payments, "date", DatabaseDate)
    yesterday = DatabaseDate.today() - timedelta(days=1)
    async with sessions.begin() as db:
        db.add(
            FreeUsageLog(
                ip_address="192.0.2.1",
                used_at=datetime.combine(yesterday, datetime.min.time()),
            )
        )
    async with sessions() as db:
        assert await payments.try_consume_free_use(db, "192.0.2.1", 1) == (True, 1)
    async with sessions() as db:
        assert await payments.try_consume_free_use(db, "192.0.2.1", 1) == (False, 1)
        assert await payments.try_consume_free_use(db, "192.0.2.2", 0) == (True, 0)
        assert await payments.get_free_usage_today(db, "192.0.2.2") == 0
    async with sessions() as db:
        await payments.record_free_use(db, "192.0.2.2")
    async with sessions() as db:
        assert await payments.get_free_usage_today(db, "192.0.2.1") == 1
        assert await payments.get_free_usage_today(db, "192.0.2.2") == 1
