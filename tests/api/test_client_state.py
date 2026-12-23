from __future__ import annotations

from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import auth, settings
from deeptutor.multi_user import learning_access
from deeptutor.multi_user.context import get_current_user
from deeptutor.services.settings import client_state


def test_client_preferences_are_private_and_project_saved_interface(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "_install_request_workspace", lambda _: None)
    monkeypatch.setattr(
        auth,
        "decode_token",
        lambda token: auth.TokenPayload(username=token, user_id=token, role="user"),
    )

    def reject_learning_surface(surface):
        raise PermissionError(f"No grant for {surface}")

    def account_paths():
        root = tmp_path / get_current_user().id
        return SimpleNamespace(get_settings_file=lambda name: root / f"{name}.json")

    monkeypatch.setattr(learning_access, "assert_learning_surface", reject_learning_surface)
    monkeypatch.setattr(client_state, "get_path_service", account_paths)
    app = FastAPI()
    app.include_router(
        settings.router,
        prefix="/api/settings",
        dependencies=[Depends(auth.require_learning_surface)],
    )
    client = TestClient(app)
    url = "/api/settings/client-state"
    alice = {"Authorization": "Bearer alice"}
    bob = {"Authorization": "Bearer bob"}
    key = "deeptutor.sidebar.moreExpanded"

    assert client.get(url).status_code == 401
    response = client.patch(
        url,
        headers=alice,
        json={
            "principal": "user:alice",
            "entries": {key: "1", "deeptutor.failedSubmissions.owner.alice": "draft"},
            "desktop": {"zoom_level": 1.25, "window_bounds": {"width": 1234}},
        },
    )
    assert response.status_code == 200
    assert response.json()["entries"] == {key: "1"}
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json()["desktop"] == {"zoom_level": 1.25, "window_bounds": {"width": 1234}}

    response = client.patch(
        url, headers=bob, json={"principal": "user:alice", "entries": {key: "0"}}
    )
    assert response.status_code == 409
    assert client.get(url, headers=bob).json()["entries"] == {}

    (tmp_path / "alice" / "interface.json").write_text(
        '{"theme": "dark", "language": "zh", "content_font_scale": 125}', encoding="utf-8"
    )
    response = client.patch(
        url,
        headers=alice,
        json={
            "principal": "user:alice",
            "entries": {key: None, "deeptutor-theme": "light"},
            "desktop": {"window_bounds": {"height": 850}},
        },
    ).json()
    assert response["entries"] == {
        "deeptutor-theme": "dark",
        "deeptutor-language": "zh",
        "deeptutor-response-language": "zh",
    }
    assert response["desktop"]["window_bounds"] == {"width": 1234, "height": 850}
    assert response["display"]["content_font_scale"] == 125
    assert client.get(url, headers=alice).json() == response
