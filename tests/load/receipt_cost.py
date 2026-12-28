"""What saving a signed receipt adds to reading the same facts. Needs the sample data loaded."""

import statistics
import time
from collections.abc import Callable

import psycopg

from capsule.database import app_url
from capsule.definitions import load
from capsule.features import register
from capsule.receipts import StoredValues, serve
from capsule.settings import Keys, context_file

ROUNDS = 300


def main() -> None:
    context, values, signer = load(context_file()), StoredValues(), Keys.load().signer
    with psycopg.connect(app_url(), autocommit=True) as connection:
        customers = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT customer_id FROM feature_values ORDER BY 1 LIMIT 90"
            )
        ]

        def read(customer: str) -> None:
            with connection.transaction():
                values.latest(connection, customer, register(connection, context))

        def read_with_receipt(customer: str) -> None:
            serve(
                connection,
                context,
                values,
                signer,
                caller="fraud-agent",
                case_id="cost",
                step="load",
                customer_id=customer,
            )

        ways: list[Callable[[str], None]] = [read, read_with_receipt]
        times: list[list[float]] = [[], []]
        for number in range(ROUNDS + 20):
            # Taking turns, so a busy moment on the machine hits both the same.
            for way, spent in zip(ways, times, strict=True):
                started = time.perf_counter()
                way(customers[number % len(customers)])
                spent.append((time.perf_counter() - started) * 1000)
    plain, signed = (sorted(spent[20:]) for spent in times)
    for name, spent in (("facts only", plain), ("with a receipt", signed)):
        middle, slow = statistics.median(spent), spent[ROUNDS * 95 // 100]
        print(f"{name:<15} median {middle:6.1f} ms   p95 {slow:6.1f} ms")
    added = statistics.median(signed) - statistics.median(plain)
    print(f"A receipt adds {added:.1f} ms at the median")


if __name__ == "__main__":
    main()
