import pytest
import respx
from app import VERSION
from app.releases import release_info


def test_latest_release(client):
    with respx.mock() as remote:
        remote.get("https://api.github.com/repos/azathrix/AniTrack/releases/latest").respond(
            200, json={"tag_name": "v0.10.0", "html_url": "https://untrusted.test"})
        info = client.get("/api/v1/version/latest").json()
        assert info["available"] and info["current"] == VERSION
        assert info["url"] == "https://github.com/azathrix/AniTrack/releases/tag/v0.10.0"
    assert not release_info({"tag_name": "v" + VERSION})["available"]


@pytest.mark.parametrize("data", [{"tag_name": "v2.0.0", "draft": True}, {"tag_name": "v9.0.0", "prerelease": True},
                                  {"tag_name": "../../foo"}, {"tag_name": "v3.0.0-rc1"}])
def test_reject_non_release(data):
    with pytest.raises(ValueError):
        release_info(data)


def test_desktop_header_does_not_bypass_docker_login(client):
    client.cookies.clear()
    assert client.get("/api/v1/settings", headers={"X-AniTrack-Desktop": "fake"}).status_code == 401
