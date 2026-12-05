from contextlib import nullcontext
from http import HTTPStatus
from http.client import HTTPResponse
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from faultbox.commands.reset import reset_state
from faultbox.commands.verify import verify_count


SERVER_URL = "http://127.0.0.1:8080"


@pytest.mark.parametrize(
    "body",
    [b'{"count":', b'{"count": false}', b'{"count": -1}'],
    ids=["invalid-json", "boolean-count", "negative-count"],
)
def test_verify_rejects_invalid_response_body(
    body: bytes, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    response = Mock(spec=HTTPResponse, status=HTTPStatus.OK)
    response.read.return_value = body
    monkeypatch.setattr(
        "faultbox.commands.verify.verify.post_control", Mock(return_value=nullcontext(response))
    )

    result = verify_count(urlsplit(SERVER_URL), "payments", expected_count=0, test_case_id=None)

    output = capsys.readouterr()
    assert result == 1
    assert output.out == ""
    assert output.err == f"faultbox: invalid verify response from {SERVER_URL}\n"


def test_reset_rejects_http_ok_instead_of_no_content(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    response = Mock(spec=HTTPResponse, status=HTTPStatus.OK)
    monkeypatch.setattr(
        "faultbox.commands.reset.reset.post_control", Mock(return_value=nullcontext(response))
    )

    result = reset_state(urlsplit(SERVER_URL), test_case_id=None)

    output = capsys.readouterr()
    assert result == 1
    assert output.out == ""
    assert output.err == f"faultbox: reset failed at {SERVER_URL}: HTTP 200\n"
