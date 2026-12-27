import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from capsule.agents.model import RulesModel
from capsule.database import Connection, app_url
from capsule.features import refresh
from capsule.impact import of_facts, positions_of
from capsule.notices import (
    AddressRefused,
    Courier,
    NoticeKey,
    NoticeRefused,
    check_notice,
    dead_notices,
    resend,
    subscribe,
    unsubscribe,
)
from capsule.notices.send import DELAYS
from capsule.replay import open_reviews, replay_impact, resolve
from capsule.signing import Signer
from tests.explain.test_explain import payment, phone
from tests.features.helpers import CONTEXT
from tests.history.helpers import add
from tests.impact.helpers import ALERTS, decide_alert

KEY = NoticeKey.from_secret(b"test")
BODY = b'{"a":1}'
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_a_signed_notice_is_accepted() -> None:
    sent = KEY.headers("n1", NOW, BODY)
    assert check_notice(KEY.public, sent, BODY, NOW + timedelta(minutes=4)) == "n1"
    several = sent | {"webhook-signature": f"v1,abc v1a,AAAA {sent['webhook-signature']}"}
    assert check_notice(KEY.public, several, BODY, NOW) == "n1"


@pytest.mark.parametrize(
    ("changes", "body", "late"),
    [
        ({}, b'{"a":2}', 0),
        ({"webhook-id": "n2"}, BODY, 0),
        ({"webhook-timestamp": str(int(NOW.timestamp()) + 60)}, BODY, 0),
        ({"webhook-timestamp": "soon"}, BODY, 0),
        ({"webhook-timestamp": "9" * 30}, BODY, 0),
        ({"webhook-signature": ""}, BODY, 0),
        ({"webhook-signature": "v1a,not base64"}, BODY, 0),
        ({}, BODY, 6),
        ({}, BODY, -6),
    ],
)
def test_a_forged_or_old_notice_is_refused(changes: dict[str, str], body: bytes, late: int) -> None:
    sent = KEY.headers("n1", NOW, BODY) | changes
    with pytest.raises(NoticeRefused):
        check_notice(KEY.public, sent, body, NOW + timedelta(minutes=late))


def test_another_key_is_refused() -> None:
    other = NoticeKey.from_secret(b"other")
    with pytest.raises(NoticeRefused):
        check_notice(KEY.public, other.headers("n1", NOW, BODY), BODY, NOW)
    with pytest.raises(NoticeRefused):
        check_notice(KEY.public, {}, BODY, NOW)


class Receiver:
    """A real HTTP server that answers with whatever status it is told to."""

    def __init__(self) -> None:
        self.status = 204
        self.got: list[tuple[dict[str, str], bytes]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["content-length"]))
                outer.got.append((dict(self.headers), body))
                self.send_response(outer.status)
                self.send_header("Location", "http://127.0.0.1:1/")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.url = f"http://{self.host}/notices"


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    found = Receiver()
    Thread(target=found.server.serve_forever, daemon=True).start()
    yield found
    found.server.shutdown()
    found.server.server_close()


@pytest.fixture
def courier(fresh_url: str, receiver: Receiver) -> Iterator[Courier]:
    with httpx.Client(timeout=5) as http:
        yield Courier(app_url(fresh_url), KEY, http, {receiver.host})


def question(connection: Connection, signer: Signer) -> UUID:
    """Make a decision that a late fact then calls into question."""
    add(connection, signer, payment("t1", 60), phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    alert = ALERTS[0].model_copy(update={"customer_id": "c1", "amount_lkr": "500.00"})
    decision_id = decide_alert(connection, signer, alert)
    late = add(connection, signer, phone("d2", 30, "b")).facts[0]
    impact = of_facts(connection, positions_of(connection, str(late.fact_id)))
    replay_impact(connection, impact.run_id, RulesModel(), signer.verifier)
    return decision_id


def make_due(connection: Connection) -> None:
    connection.execute("UPDATE notices SET next_attempt_at = '-infinity'")


def states(connection: Connection) -> list[tuple[str, int]]:
    return connection.execute("SELECT status, attempts FROM notices ORDER BY created_at").fetchall()


@pytest.mark.database
def test_subscribers_hear_about_the_question_and_the_review(
    connection: Connection, signer: Signer, receiver: Receiver, courier: Courier
) -> None:
    subscribe(connection, "reviewer", receiver.url, {receiver.host})
    decision_id = question(connection, signer)
    assert courier.send_one() and not courier.send_one()
    (review,) = open_reviews(connection)
    resolve(connection, signer, review.id, "reopened", by="asha", reason="a new phone")
    assert courier.send_one() and not courier.send_one()

    ids = [check_notice(KEY.public, headers, body) for headers, body in receiver.got]
    assert len(set(ids)) == 2
    first, second = (json.loads(body) for _, body in receiver.got)
    assert (first["type"], second["type"]) == ("decision.questioned", "decision.reviewed")
    assert first["data"]["decision_id"] == second["data"]["decision_id"] == str(decision_id)
    assert second["data"]["resolution"] == "reopened"
    assert first["data"].keys() == {"decision_id", "case_id", "outcome", "decided_at", "review_id"}
    assert states(connection) == [("delivered", 1), ("delivered", 1)]


@pytest.mark.database
def test_a_failing_receiver_is_retried_then_given_up_and_can_be_resent(
    connection: Connection, signer: Signer, receiver: Receiver, courier: Courier
) -> None:
    subscribe(connection, "reviewer", receiver.url, {receiver.host})
    question(connection, signer)
    receiver.status = 500
    waits = []
    for _ in range(len(DELAYS)):
        assert courier.send_one()
        assert not courier.send_one(), "the next try must wait"
        row = connection.execute(
            "SELECT extract(epoch FROM next_attempt_at - clock_timestamp())::int FROM notices"
        ).fetchone()
        assert row is not None
        waits.append(row[0])
        make_due(connection)
    assert waits == sorted(waits) and waits[-1] >= 6 * 3600 - 30
    assert courier.send_one()
    assert states(connection) == [("dead", len(DELAYS) + 1)]
    make_due(connection)
    assert not courier.send_one()
    (dead,) = dead_notices(connection)
    assert (dead.url, dead.last_error) == (receiver.url, "answered 500")

    receiver.status = 200
    assert resend(connection, uuid4()) == 0
    assert resend(connection, dead.id) == 1
    assert courier.send_one()
    assert states(connection) == [("delivered", 1)]
    ids = {check_notice(KEY.public, headers, body) for headers, body in receiver.got}
    assert ids == {str(dead.id)}, "every try has the same ID"


@pytest.mark.database
def test_a_redirect_is_not_followed(
    connection: Connection, signer: Signer, receiver: Receiver, courier: Courier
) -> None:
    subscribe(connection, "reviewer", receiver.url, {receiver.host})
    question(connection, signer)
    receiver.status = 307
    assert courier.send_one()
    assert len(receiver.got) == 1
    assert states(connection) == [("waiting", 1)]


@pytest.mark.database
def test_an_ended_subscription_gets_nothing(
    connection: Connection, signer: Signer, receiver: Receiver, courier: Courier
) -> None:
    found = subscribe(connection, "reviewer", receiver.url, {receiver.host})
    assert subscribe(connection, "reviewer", receiver.url, {receiver.host}) == found
    question(connection, signer)
    assert not unsubscribe(connection, "someone-else", found)
    assert unsubscribe(connection, "reviewer", found)
    assert not unsubscribe(connection, "reviewer", found)
    assert courier.send_one() and not courier.send_one()
    assert receiver.got == []


@pytest.mark.database
def test_a_host_that_is_no_longer_allowed_is_not_called(
    connection: Connection, signer: Signer, receiver: Receiver, courier: Courier
) -> None:
    subscribe(connection, "reviewer", receiver.url, {receiver.host})
    question(connection, signer)
    assert Courier(courier.database, KEY, courier.http, ()).send_one()
    assert receiver.got == []


@pytest.mark.database
@pytest.mark.parametrize(
    "url",
    [
        "http://ok.example/a",
        "https://other.example/a",
        "https://ok.example.other.example/a",
        "https://ok.example@other.example/a",
        "https://user:pw@ok.example/a",
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:5432/",
        "file:///etc/passwd",
        "https://ok.example:99999/",
        "https://[ok.example/",
        "ok.example",
    ],
)
def test_other_addresses_are_refused(connection: Connection, url: str) -> None:
    with pytest.raises(AddressRefused):
        subscribe(connection, "reviewer", url, {"ok.example"})
