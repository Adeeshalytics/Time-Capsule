import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from capsule.database import Connection
from capsule.history import latest_position, position_at, verify_facts
from capsule.signing import Signer
from tests.history.helpers import add, fact

pytestmark = pytest.mark.database


def database_now(connection: Connection) -> datetime:
    row = connection.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    moment: datetime = row[0]
    return moment


def test_a_position_covers_everything_learned_by_then(
    connection: Connection, signer: Signer
) -> None:
    before = database_now(connection)
    first = add(connection, signer, fact("t1")).facts[0]
    second = add(connection, signer, fact("t2")).facts[0]
    assert position_at(connection, before) == 0
    assert position_at(connection, first.learned_at) == 1
    assert position_at(connection, second.learned_at) == 2


def test_a_lookup_waits_for_a_slow_write(fresh_url: str, signer: Signer) -> None:
    with (
        psycopg.connect(fresh_url) as writer,
        psycopg.connect(fresh_url, autocommit=True) as reader,
        ThreadPoolExecutor(1) as pool,
    ):
        writer.execute("SELECT 1")  # opens a transaction, so adding does not commit
        slow = add(writer, signer, fact()).facts[0]
        asked = database_now(reader)
        answer = pool.submit(position_at, reader, asked)
        with pytest.raises(TimeoutError):
            answer.result(timeout=0.5)
        writer.commit()
        assert slow.learned_at <= asked
        assert answer.result(timeout=5) == 1


def test_a_future_moment_is_refused(connection: Connection) -> None:
    with pytest.raises(psycopg.errors.InvalidParameterValue, match="future"):
        position_at(connection, datetime.now(UTC) + timedelta(hours=1))


def test_an_answer_survives_the_clock_moving_back(connection: Connection, signer: Signer) -> None:
    ahead = database_now(connection) + timedelta(hours=1)
    connection.execute("UPDATE history_watermark SET asked_at = %s", [ahead])
    assert position_at(connection, ahead) == 0
    learned = add(connection, signer, fact("t1"), fact("t2")).facts
    assert ahead < learned[0].learned_at < learned[1].learned_at
    assert position_at(connection, ahead) == 0


def test_answers_hold_while_many_writers_overlap(fresh_url: str, signer: Signer) -> None:
    writers, batches = 4, 15
    done = threading.Event()

    def write(writer: int) -> None:
        with psycopg.connect(fresh_url) as connection:
            for batch in range(batches):
                connection.execute("SELECT 1")
                add(connection, signer, fact(f"{writer}-{batch}-a"), fact(f"{writer}-{batch}-b"))
                connection.execute("SELECT pg_sleep(random() * 0.01)")
                if batch % 5 == 4:
                    connection.rollback()
                else:
                    connection.commit()

    def read() -> list[tuple[datetime, int]]:
        answers = []
        with psycopg.connect(fresh_url, autocommit=True) as connection:
            while not done.is_set():
                asked = database_now(connection)
                answers.append((asked, position_at(connection, asked)))
        return answers

    with ThreadPoolExecutor(writers + 1) as pool:
        reader = pool.submit(read)
        try:
            for job in [pool.submit(write, number) for number in range(writers)]:
                job.result(timeout=60)
        finally:
            done.set()
        answers = reader.result(timeout=10)

    with psycopg.connect(fresh_url, autocommit=True) as connection:
        assert len({position for _, position in answers}) > 5
        assert [position_at(connection, asked) for asked, _ in answers] == [
            position for _, position in answers
        ]
        assert latest_position(connection) == writers * batches * 2 * 4 // 5
        assert verify_facts(connection, signer.verifier) == []
