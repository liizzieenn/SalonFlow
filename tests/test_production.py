"""Production configuration: proxy-aware client IPs and the static build."""

from pathlib import Path

import pytest
from django.conf import settings
from django.test import RequestFactory, override_settings

from apps.core.net import client_ip


def request(remote="10.0.0.2", xff=None):
    meta = {"REMOTE_ADDR": remote}
    if xff is not None:
        meta["HTTP_X_FORWARDED_FOR"] = xff
    return RequestFactory().get("/", **meta)


@override_settings(TRUSTED_PROXY_HOPS=0)
def test_without_proxy_uses_remote_addr_and_ignores_header():
    assert client_ip(request(xff="1.2.3.4")) == "10.0.0.2"


@override_settings(TRUSTED_PROXY_HOPS=1)
@pytest.mark.parametrize(
    ("xff", "expected"),
    [
        ("203.0.113.7", "203.0.113.7"),
        # A client forging the header can't choose its bucket: our proxy's entry wins.
        ("6.6.6.6, 203.0.113.7", "203.0.113.7"),
        (" 6.6.6.6 ,  203.0.113.7 ", "203.0.113.7"),
        ("", "10.0.0.2"),
        (None, "10.0.0.2"),
    ],
)
def test_behind_one_proxy_uses_rightmost_forwarded_address(xff, expected):
    assert client_ip(request(xff=xff)) == expected


def test_prod_settings(monkeypatch):
    """Import prod settings with a domain and check what's derived from it."""
    import importlib

    monkeypatch.setenv("DJANGO_SECRET_KEY", "x" * 50)
    monkeypatch.setenv("DOMAIN", "demo.example.com")
    monkeypatch.delenv("DJANGO_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("DJANGO_CSRF_TRUSTED_ORIGINS", raising=False)
    prod = importlib.import_module("config.settings.prod")
    prod = importlib.reload(prod)
    assert prod.ALLOWED_HOSTS == ["demo.example.com"]
    assert prod.CSRF_TRUSTED_ORIGINS == ["https://demo.example.com"]
    assert prod.TRUSTED_PROXY_HOPS == 1
    assert prod.SECURE_SSL_REDIRECT and prod.SESSION_COOKIE_SECURE
    assert prod.SECURE_REDIRECT_EXEMPT == [r"^health/$"]
    assert prod.DEBUG is False


@pytest.mark.django_db
def test_pages_use_compiled_css_not_play_cdn(client):
    html = client.get("/accounts/login/").content.decode()
    assert "cdn.tailwindcss.com" not in html
    assert 'href="/static/css/app.css"' in html


def test_tailwind_sources_cover_templates_and_python():
    css = (Path(settings.BASE_DIR) / "static/src/app.css").read_text()
    assert '@import "tailwindcss" source(none);' in css
    assert '@source "../../templates";' in css and '@source "../../apps";' in css


def _reload_prod(monkeypatch, **env):
    """Re-import prod settings with only the given deploy variables set."""
    import importlib

    monkeypatch.setenv("DJANGO_SECRET_KEY", "x" * 50)
    for name in (
        "DOMAIN",
        "RENDER",
        "RENDER_EXTERNAL_HOSTNAME",
        "DJANGO_ALLOWED_HOSTS",
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        "EMAIL_BACKEND",
        "RESEND_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return importlib.reload(importlib.import_module("config.settings.prod"))


def test_prod_settings_on_render_use_platform_hostname(monkeypatch):
    prod = _reload_prod(
        monkeypatch, RENDER="true", RENDER_EXTERNAL_HOSTNAME="salonflow.onrender.com"
    )
    # Render's health checks send ``Host: localhost:<port>``.
    assert prod.ALLOWED_HOSTS == ["salonflow.onrender.com", "localhost"]
    assert prod.CSRF_TRUSTED_ORIGINS == ["https://salonflow.onrender.com"]


def test_prod_settings_domain_wins_over_render_hostname(monkeypatch):
    prod = _reload_prod(
        monkeypatch,
        DOMAIN="book.example.com",
        RENDER="true",
        RENDER_EXTERNAL_HOSTNAME="salonflow.onrender.com",
    )
    assert prod.ALLOWED_HOSTS == ["book.example.com", "localhost"]


def test_prod_email_uses_smtp_without_resend_key(monkeypatch):
    prod = _reload_prod(monkeypatch, DOMAIN="demo.example.com")
    assert prod.EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend"
    assert "localhost" not in prod.ALLOWED_HOSTS


def test_prod_email_goes_through_resend_when_key_is_set(monkeypatch):
    from django.utils.module_loading import import_string

    prod = _reload_prod(monkeypatch, RESEND_API_KEY="re_test")
    assert prod.EMAIL_BACKEND == "anymail.backends.resend.EmailBackend"
    assert prod.ANYMAIL == {"RESEND_API_KEY": "re_test"}
    import_string(prod.EMAIL_BACKEND)  # the package is installed


def test_resend_backend_posts_the_email_to_resend():
    """Send one message through the real backend with the HTTP call stubbed."""
    from unittest import mock

    from django.core.mail import send_mail

    response = mock.Mock(status_code=200, text='{"id": "abc"}')
    response.json.return_value = {"id": "abc"}
    with (
        override_settings(
            EMAIL_BACKEND="anymail.backends.resend.EmailBackend",
            ANYMAIL={"RESEND_API_KEY": "re_test"},
        ),
        mock.patch("requests.Session.request", return_value=response) as request,
    ):
        send_mail("Hi", "Body", "SalonFlow <onboarding@resend.dev>", ["a@b.test"])
    params = request.call_args.kwargs
    assert (params["method"], params["url"]) == (
        "POST",
        "https://api.resend.com/emails",
    )
    assert params["headers"]["Authorization"] == "Bearer re_test"


def test_gunicorn_binds_to_platform_port(monkeypatch):
    import runpy

    conf = Path(settings.BASE_DIR) / "docker/gunicorn.conf.py"
    monkeypatch.setenv("PORT", "10000")
    assert runpy.run_path(str(conf))["bind"] == "0.0.0.0:10000"
    monkeypatch.delenv("PORT")
    assert runpy.run_path(str(conf))["bind"] == "0.0.0.0:8000"


def test_render_blueprint_runs_the_single_container_script():
    import os
    import subprocess

    base = Path(settings.BASE_DIR)
    blueprint = (base / "render.yaml").read_text()
    assert "dockerCommand: /app/docker/single-container.sh" in blueprint
    assert "plan: free" in blueprint
    script = base / "docker/single-container.sh"
    assert os.access(script, os.X_OK)
    subprocess.run(["bash", "-n", str(script)], check=True)
