from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from capsule.api.app import Services, create_app

pytestmark = pytest.mark.database


def test_the_screen_is_served_with_a_strict_policy(services: Services, tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<p>review</p>")
    (tmp_path.parent / "secret.txt").write_text("secret")
    with TestClient(create_app(replace(services, screen=tmp_path))) as client:
        page = client.get("/review/")
        assert page.text == "<p>review</p>"
        policy = page.headers["content-security-policy"]
        assert "default-src 'none'" in policy and "unsafe" not in policy
        assert client.get("/review/%2e%2e/secret.txt").status_code == 404


def test_without_a_build_there_is_no_screen(client: TestClient) -> None:
    assert client.get("/review/").status_code == 404
