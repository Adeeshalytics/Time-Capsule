import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from capsule.lineage import Lineage


def test_a_run_is_reported_with_its_inputs_and_outputs() -> None:
    received: list[dict[str, Any]] = []

    class Marquez(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(201)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Marquez) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        lineage = Lineage.to(f"http://127.0.0.1:{server.server_port}")
        lineage.record("features", ["facts/devices"], ["feature/new_device"])
        server.shutdown()
    assert [event["eventType"] for event in received] == ["START", "COMPLETE"]
    assert len({event["run"]["runId"] for event in received}) == 1
    assert received[1]["inputs"][0]["name"] == "facts/devices"
    assert received[1]["outputs"][0]["name"] == "feature/new_device"


def test_lineage_never_stops_the_work() -> None:
    unreachable = Lineage.to("http://127.0.0.1:9")
    started = time.monotonic()
    for _ in range(20):
        unreachable.record("features", [], [])
    assert time.monotonic() - started < 5
    Lineage.to(None).record("features", [], [])
