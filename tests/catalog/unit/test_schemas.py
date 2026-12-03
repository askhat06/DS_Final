import pytest
from pydantic import ValidationError

from app.catalog.schemas import RouteIn


def stops(*items):
    return [{"station_id": s, "segment_price": p, "minutes_from_start": m} for s, p, m in items]


def test_valid_route():
    r = RouteIn(code="R", name="x", stops=stops((1, 0, 0), (2, 5000, 120), (3, 3000, 240)))
    assert [s.station_id for s in r.stops] == [1, 2, 3]


@pytest.mark.parametrize("bad", [
    stops((1, 0, 0)),                              # one stop only
    stops((1, 100, 0), (2, 5000, 120)),            # first leg must cost 0
    stops((1, 0, 0), (1, 5000, 120)),              # same station twice
    stops((1, 0, 0), (2, 5000, 120), (3, 1, 120)), # time must increase
    stops((1, 0, 0), (2, -1, 120)),                # negative price
])
def test_invalid_routes(bad):
    with pytest.raises(ValidationError):
        RouteIn(code="R", name="x", stops=bad)
