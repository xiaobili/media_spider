from pathlib import Path

from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_spa_fallback_serves_index_and_keeps_api_404(tmp_path: Path) -> None:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>spa</html>")
    (static / "assets" / "app.js").write_text("console.log('spa')")
    app = create_app(
        Settings(
            data_dir=tmp_path,
            static_dir=static,
            secret_key="static-test-secret",
            log_level="ERROR",
        )
    )

    with TestClient(app) as client:
        assert client.get("/").text == "<html>spa</html>"
        assert client.get("/libraries/abc").text == "<html>spa</html>"
        assert client.get("/assets/app.js").text == "console.log('spa')"
        assert client.get("/api/health").status_code == 200
        response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
