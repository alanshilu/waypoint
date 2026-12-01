import pytest

from app.api.v1.endpoints import agent as agent_api
from app.main import app


class RecordingPlanStore:
    """Keeps saved plans in memory, so agent tests never reach a database."""

    def __init__(self):
        self.saved: list[tuple[int, dict]] = []

    def save(self, trip_id: int, snapshot: dict) -> None:
        self.saved.append((trip_id, snapshot))


class FakeTripContext:
    """The trips the app can have on screen, so agent tests never reach a database."""

    def __init__(self):
        self.trips: dict = {}
        self.asked: list = []

    def describe(self, public_id):
        self.asked.append(public_id)
        found = self.trips.get(public_id)
        if isinstance(found, Exception):
            raise found
        return found


@pytest.fixture(autouse=True)
def trip_context():
    trips = FakeTripContext()
    app.dependency_overrides[agent_api.get_trip_context] = lambda: trips
    yield trips
    app.dependency_overrides.pop(agent_api.get_trip_context, None)


@pytest.fixture(autouse=True)
def plan_store():
    store = RecordingPlanStore()
    app.dependency_overrides[agent_api.get_plan_store] = lambda: store
    yield store
    app.dependency_overrides.pop(agent_api.get_plan_store, None)
