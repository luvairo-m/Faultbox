from http import HTTPStatus

import pytest

from faultbox.engine import RequestContext, ScenarioEngine
from faultbox.scenario.models import ResponseStep, Route, Scenario
from faultbox.server.control_routes import ControlOperation, execute_control_route


@pytest.mark.parametrize(
    ("operation", "body"),
    [
        pytest.param("reset", b"[]", id="reset-json-array"),
        pytest.param(
            "reset", b'{"test_case_id":"case-a","extra":1}', id="reset-extra-field"
        ),
        pytest.param("verify", b'{"test_case_id":"case-a"}', id="verify-missing-route"),
        pytest.param("verify", b'{"route_id":7}', id="verify-non-string-route"),
        pytest.param("verify", b'{"route_id":"items","extra":1}', id="verify-extra-field"),
    ],
)
def test_control_routes_reject_invalid_json_shape_without_changing_state(
    operation: ControlOperation, body: bytes
) -> None:
    steps = [ResponseStep(503), ResponseStep(200)]
    engine = ScenarioEngine(Scenario(routes=[Route("items", "GET", "/items", steps)]))
    request = RequestContext("GET", "/items", {"X-Test-Case-ID": "case-a"})
    engine.next_response(request)

    response = execute_control_route(operation, body, engine)

    assert response.status == HTTPStatus.BAD_REQUEST
    assert response.payload == {"error": f"Invalid {operation} payload"}
    assert engine.count_assignments("items") == 1

    assigned = engine.next_response(request)

    assert assigned is not None
    assert (assigned.step_number, assigned.assignment_number, assigned.status) == (2, 2, 200)
