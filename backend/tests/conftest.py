import os

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")
os.environ.setdefault("VAULT_MASTER_KEY", "test-vault-master-key-for-unit-tests-2026")
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-key-for-unit-tests-2026")
os.environ.setdefault("ENABLE_METRIC_SAMPLER", "false")
os.environ.setdefault("ENABLE_SCHEDULER", "false")

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_session_factory
from app.core.security import hash_password
from app.main import create_app
from app.models import User, UserRole


@pytest.fixture
async def test_session_factory(tmp_path):
    db_file = tmp_path / "test_aiops.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as db:
        db.add_all(
            [
                User(
                    username="admin",
                    password_hash=hash_password("Admin!2026"),
                    display_name="Admin User",
                    role=UserRole.ADMIN.value,
                    is_active=True,
                ),
                User(
                    username="operator",
                    password_hash=hash_password("Operator!2026"),
                    display_name="Operator User",
                    role=UserRole.OPERATOR.value,
                    is_active=True,
                ),
                User(
                    username="reviewer",
                    password_hash=hash_password("Reviewer!2026"),
                    display_name="Reviewer User",
                    role=UserRole.REVIEWER.value,
                    is_active=True,
                ),
                User(
                    username="auditor",
                    password_hash=hash_password("Auditor!2026"),
                    display_name="Auditor User",
                    role=UserRole.AUDITOR.value,
                    is_active=True,
                ),
            ]
        )
        await db.commit()

    yield factory
    await engine.dispose()


@pytest.fixture
async def client(test_session_factory):
    app = create_app()

    async def override_get_db():
        async with test_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = lambda: test_session_factory

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
