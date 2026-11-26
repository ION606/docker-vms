from __future__ import annotations

from conftest import login

from test_user_dash import user_login
from test_user_instance_actions import _make_user_with_web_access


def test_user_dashboard_uses_user_facing_branding(client, fake_docker):
    _make_user_with_web_access(client)
    user_login(client)
    page = client.get("/u/").text
    assert "dvps Admin" not in page
    assert '<a class="brand" href="/">dvps</a>' in page


def test_user_login_page_uses_user_facing_branding(client, fake_docker):
    page = client.get("/u/login").text
    assert "dvps Admin" not in page
    assert '<a class="brand" href="/">dvps</a>' in page


def test_home_page_uses_user_facing_branding(client, fake_docker):
    page = client.get("/").text
    assert "dvps Admin" not in page
    assert '<a class="brand" href="/">dvps</a>' in page


def test_admin_pages_keep_admin_branding(client, fake_docker):
    login(client)
    assert '<a class="brand" href="/">dvps Admin</a>' in client.get("/").text
