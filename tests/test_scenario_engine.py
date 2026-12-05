from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier, Event

import pytest

from faultbox.engine import AssignedResponse, RequestContext, ScenarioEngine
from faultbox.scenario.models import ResponseStep, Route, RouteMatch, Scenario


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ([ResponseStep(201, repeat=2)], [(1, 201)] * 4),
        (
            [ResponseStep(503), ResponseStep(500, repeat=2), ResponseStep(200, repeat=2)],
            [(1, 503), (2, 500), (2, 500), (3, 200), (3, 200), (3, 200)],
        ),
        ([ResponseStep(500, repeat=10**12), ResponseStep(200)], [(1, 500)] * 3),
    ],
    ids=["single-step", "several-steps", "large-repeat"],
)
def test_engine_assigns_steps_in_order(
    steps: list[ResponseStep], expected: list[tuple[int, int]]
) -> None:
    engine = ScenarioEngine(Scenario(routes=[Route("items", "GET", "/items", steps)]))
    request = RequestContext("GET", "/items")

    for assignment_number, (step_number, status) in enumerate(expected, start=1):
        response = engine.next_response(request)
        assert response is not None
        assert (response.step_number, response.status) == (step_number, status)
        assert response.assignment_number == assignment_number


def test_concurrent_first_requests_share_one_sequence_per_route_and_test_case() -> None:
    steps = [ResponseStep(503), ResponseStep(502), ResponseStep(200)]
    scenario = Scenario(
        routes=[Route("read", "GET", "/items", steps), Route("write", "POST", "/items", steps)]
    )
    engine = ScenarioEngine(scenario)
    groups = [("read", "GET", "case-a"), ("read", "GET", "case-b"), ("write", "POST", "case-a")]
    start = Barrier(2 * len(groups), timeout=5)

    def assign(route_id: str, method: str, test_case: str) -> tuple[int, int, int]:
        request = RequestContext(method, "/items", {"X-Test-Case-ID": test_case})
        start.wait()
        response = engine.next_response(request)

        assert response is not None
        assert response.route_id == route_id
        return response.step_number, response.assignment_number, response.status

    with ThreadPoolExecutor(max_workers=start.parties) as workers:
        assignments = {
            group: [workers.submit(assign, *group) for _ in range(2)]
            for group in groups
        }

    for group, futures in assignments.items():
        assert sorted(future.result() for future in futures) == [(1, 1, 503), (2, 2, 502)], group


def test_response_sequences_and_counts_are_isolated_by_route_and_group() -> None:
    scenario = Scenario(
        routes=[
            Route(
                "priority",
                "GET",
                "/items",
                [ResponseStep(503, repeat=2), ResponseStep(200)],
                match=RouteMatch(query={"priority": "yes"}),
            ),
            Route("fallback", "GET", "/items", [ResponseStep(500), ResponseStep(204)]),
        ]
    )
    engine = ScenarioEngine(scenario)
    case_a = {"X-Test-Case-ID": "A"}
    case_b = {"X-Test-Case-ID": "B"}
    named_default = {"X-Test-Case-ID": "default"}
    priority = {"priority": ["yes"]}

    requests = [
        (case_a, priority, ("priority", 1, 503)),
        (case_b, priority, ("priority", 1, 503)),
        ({}, priority, ("priority", 1, 503)),
        (case_a, {}, ("fallback", 1, 500)),
        (case_b, {}, ("fallback", 1, 500)),
        (named_default, priority, ("priority", 1, 503)),
        ({}, {}, ("fallback", 1, 500)),
        ({"x-test-case-id": "\tA "}, priority, ("priority", 2, 503)),
        ({"X-Test-Case-ID": "a"}, priority, ("priority", 1, 503)),
        (case_b, priority, ("priority", 2, 503)),
        (case_a, priority, ("priority", 3, 200)),
        ({}, priority, ("priority", 2, 503)),
        (named_default, priority, ("priority", 2, 503)),
        ({}, {}, ("fallback", 2, 204)),
        (case_a, {}, ("fallback", 2, 204)),
        (case_a, priority, ("priority", 4, 200)),
    ]

    for headers, query, expected in requests:
        request = RequestContext("GET", "/items", headers, query)
        response = engine.next_response(request)

        assert response is not None, request
        assert (response.route_id, response.assignment_number, response.status) == expected, request


@pytest.mark.parametrize("blank_id", ["", " \t "], ids=["empty", "whitespace"])
def test_blank_test_case_id_uses_the_same_group_as_missing_header(blank_id: str) -> None:
    scenario = Scenario(
        routes=[Route("items", "GET", "/items", [ResponseStep(503), ResponseStep(200)])]
    )
    engine = ScenarioEngine(scenario)
    first = engine.next_response(RequestContext("GET", "/items"))
    second = engine.next_response(RequestContext("GET", "/items", {"X-Test-Case-ID": blank_id}))

    assert first is not None
    assert second is not None
    assert (first.assignment_number, first.status) == (1, 503)
    assert (second.assignment_number, second.status) == (2, 200)


@pytest.mark.parametrize(
    ("test_case_id", "reset_groups"),
    [(None, {"A", "B", "", "default"}), ("\tA ", {"A"}), ("", {""})],
    ids=["all", "named", "unnamed"],
)
def test_reset_restarts_selected_groups_for_every_route(
    test_case_id: str | None, reset_groups: set[str]
) -> None:
    steps = [ResponseStep(503), ResponseStep(200)]
    scenario = Scenario(
        routes=[Route("read", "GET", "/items", steps), Route("write", "POST", "/items", steps)]
    )
    engine = ScenarioEngine(scenario)
    requests = [
        (group, RequestContext(method, "/items", {"X-Test-Case-ID": group} if group else {}))
        for group in ("A", "B", "", "default")
        for method in ("GET", "POST")
    ]

    for _, request in requests:
        engine.next_response(request)

    engine.reset(test_case_id)

    for group, request in requests:
        response = engine.next_response(request)

        assert response is not None
        expected = (1, 1, 503) if group in reset_groups else (2, 2, 200)
        assert (response.step_number, response.assignment_number, response.status) == expected


def test_reset_waits_for_assignment_and_restarts_sequence(monkeypatch: pytest.MonkeyPatch) -> None:
    steps = [ResponseStep(503), ResponseStep(200)]
    engine = ScenarioEngine(Scenario(routes=[Route("items", "GET", "/items", steps)]))
    request = RequestContext("GET", "/items", {"X-Test-Case-ID": "case-a"})
    step_selected = Event()
    finish_assignment = Event()
    reset_waiting = Event()
    state_lock = engine._state_lock
    generate_responses = engine._generate_numbered_responses

    class ObservedLock:
        def __enter__(self) -> None:
            if state_lock.acquire(blocking=False):
                return

            # Сброс дошёл до блокировки, которую ещё удерживает поток назначения.
            reset_waiting.set()
            assert state_lock.acquire(timeout=5), "reset could not acquire the state lock"

        def __exit__(self, *exc_info: object) -> None:
            state_lock.release()

    def pause_second_step(steps: list[ResponseStep]) -> Iterator[tuple[int, ResponseStep]]:
        for step_number, step in generate_responses(steps):
            if step_number == 2:
                step_selected.set()
                assert finish_assignment.wait(timeout=5), "test did not release assignment"

            yield step_number, step

    monkeypatch.setattr(engine, "_state_lock", ObservedLock())
    monkeypatch.setattr(engine, "_generate_numbered_responses", pause_second_step)
    engine.next_response(request)

    with ThreadPoolExecutor(max_workers=2) as workers:
        assignment = workers.submit(engine.next_response, request)
        try:
            assert step_selected.wait(timeout=5), "second step was not selected"
            reset = workers.submit(engine.reset, "case-a")
            assert reset_waiting.wait(timeout=5), "reset did not wait for the assignment"
        finally:
            finish_assignment.set()

        response = assignment.result(timeout=5)
        reset.result(timeout=5)

    assert response is not None
    assert (response.step_number, response.assignment_number, response.status) == (2, 2, 200)
    assert engine.count_assignments("items", "case-a") == 0

    restarted = engine.next_response(request)

    assert restarted is not None
    assert (restarted.step_number, restarted.assignment_number, restarted.status) == (1, 1, 503)


def test_reset_logs_each_operation(caplog: pytest.LogCaptureFixture) -> None:
    engine = ScenarioEngine(Scenario(routes=[]))

    with caplog.at_level("INFO", logger="faultbox.engine.runtime"):
        engine.reset("A")
        engine.reset()

    assert caplog.messages == [
        "reset scope=test_case test_case_id='A'",
        "reset scope=all test_case_id=None",
    ]


def test_unknown_request_does_not_consume_a_step() -> None:
    scenario = Scenario(
        routes=[
            Route(
                "items",
                "GET",
                "/items",
                [ResponseStep(200), ResponseStep(204)],
                match=RouteMatch(
                    headers={"X-Client": "backend", "X-Mode": ""},
                    query={"tag": "python", "label": ""},
                ),
            )
        ]
    )
    engine = ScenarioEngine(scenario)
    headers = {"X-Client": "backend", "X-Mode": ""}
    query = {"tag": ["python"], "label": [""]}
    missing_header = RequestContext("GET", "/items", {"X-Client": "backend"}, query)
    missing_query = RequestContext("GET", "/items", headers, {"tag": ["python"]})

    assert engine.next_response(RequestContext("GET", "/items/", headers, query)) is None
    assert engine.next_response(RequestContext("POST", "/items", headers, query)) is None
    assert engine.next_response(missing_header) is None
    assert engine.next_response(missing_query) is None
    assert engine.next_response(RequestContext("GET", "/items", headers, query)) == AssignedResponse(
        route_id="items",
        step_number=1,
        assignment_number=1,
        status=200,
        headers={},
        body="",
        delay_ms=0,
    )


@pytest.mark.parametrize(
    ("headers", "query", "route_id", "status"),
    [
        ({}, {"role": ["guest"]}, "users-guest", 200),
        ({}, {"role": ["admin"]}, "users-fallback", 400),
        ({}, {}, "users-fallback", 400),
        (
            {"x-cLiEnT": "backend", "X-Test-Case-ID": "case-a"},
            {"role": ["other", "admin"], "extra": ["1"]},
            "users-admin",
            200,
        ),
        ({"X-Client": "Backend"}, {"role": ["admin"]}, "users-fallback", 400),
        ({"X-Client": "backend"}, {"Role": ["admin"]}, "users-fallback", 400),
        ({"X-Client": "backend"}, {"role": ["Admin"]}, "users-fallback", 400),
        ({"X-Client": "backend"}, {"role": ["admin", "guest"]}, "users-guest", 200),
    ],
)
def test_route_variants_match_in_scenario_order(
    headers: dict[str, str], query: dict[str, list[str]], route_id: str, status: int
) -> None:
    scenario = Scenario(
        routes=[
            Route(
                "users-guest",
                "GET",
                "/users",
                [ResponseStep(200)],
                match=RouteMatch(query={"role": "guest"}),
            ),
            Route(
                "users-admin",
                "GET",
                "/users",
                [ResponseStep(200)],
                match=RouteMatch(headers={"X-Client": "backend"}, query={"role": "admin"}),
            ),
            Route("users-fallback", "GET", "/users", [ResponseStep(400)]),
        ]
    )
    engine = ScenarioEngine(scenario)
    request = RequestContext("GET", "/users", headers, query)

    response = engine.next_response(request)

    assert response is not None
    assert (response.route_id, response.status) == (route_id, status)


def test_new_engine_starts_over_and_preserves_configuration() -> None:
    first_step = ResponseStep(503, headers={"Retry-After": "1"}, body="retry", delay_ms=150)
    scenario = Scenario(
        routes=[Route("items", "GET", "/items", [first_step, ResponseStep(200)])]
    )
    original = deepcopy(scenario)
    engine = ScenarioEngine(scenario)
    request = RequestContext("GET", "/items", {"X-Test-Case-ID": "A"})

    expected = AssignedResponse(
        route_id="items",
        step_number=1,
        assignment_number=1,
        status=503,
        headers={"Retry-After": "1"},
        body="retry",
        delay_ms=150,
        test_case_id="A",
    )
    response = engine.next_response(request)

    assert response is not None
    assert response == expected
    response.headers["Retry-After"] = "2"
    restarted = ScenarioEngine(scenario).next_response(request)
    continued = engine.next_response(request)

    assert restarted == expected
    assert continued is not None
    assert (continued.step_number, continued.assignment_number, continued.status) == (2, 2, 200)
    assert scenario == original
