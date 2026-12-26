import os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Use a clean isolated TEST database so the development database (genie.db) is never touched
TEST_DB_PATH = Path("./pytest_genie.db")
if TEST_DB_PATH.exists():
    TEST_DB_PATH.unlink()

os.environ["DATABASE_URL"] = "sqlite:///./pytest_genie.db"

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_database  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_database(db)
    finally:
        db.close()
    yield


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def get_token(client: TestClient, email: str = "demo@genie.food") -> str:
    res = client.post("/api/auth/test-token", json={"email": email})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]
