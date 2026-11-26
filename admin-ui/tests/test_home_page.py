from __future__ import annotations

from conftest import authed_csrf, login

from test_user_dash import WEB_PW, user_login
from test_user_instance_actions import KEY, _make_user_with_web_access


def test_home_page_for_logged_out_visitor(client, fake_docker):
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/login"' in resp.text
    assert 'href="/u/login"' in resp.text


def test_home_page_shows_admin_dashboard_for_admin(client, fake_docker):
    login(client)
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/login"' not in resp.text
    assert 'href="/u/login"' not in resp.text


def test_home_page_redirects_logged_in_user_to_their_dashboard(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    resp = client.get("/")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/u/"


def test_home_page_back_after_logout(client, fake_docker):
    login(client)
    client.post("/logout", data={"csrf": authed_csrf(client)})
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/u/login"' in resp.text
