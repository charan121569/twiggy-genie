import pytest
from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine
from app.main import app
from app.seed import seed_database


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
