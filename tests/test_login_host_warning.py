"""Login page warns when opened at a wildcard bind address (0.0.0.0 / ::)."""

import pytest
from starlette.requests import Request

from netlapse.auth.web import _LOGIN_HTML, _wildcard_host_warning


def req(host, query=b""):
    return Request({"type": "http", "method": "GET", "path": "/login", "scheme": "http",
                    "query_string": query, "server": ("x", 8888),
                    "headers": [(b"host", host.encode())]})


@pytest.mark.parametrize("host,url", [
    ("0.0.0.0:8888", "http://127.0.0.1:8888/login?next=/jobs"),
    ("[::]:8888", "http://[::1]:8888/login?next=/jobs"),
])
def test_wildcard_host_gets_warning_with_loopback_link(host, url):
    html = _wildcard_host_warning(req(host, b"next=/jobs"))
    assert 'class="warn"' in html and f'href="{url}"' in html


@pytest.mark.parametrize("host", ["localhost:8888", "127.0.0.1:8888", "[::1]:8888",
                                  "netlapse.lab:8888", "192.0.2.10:8888"])
def test_routable_host_gets_no_warning(host):
    assert _wildcard_host_warning(req(host)) == ""


def test_login_page_has_the_warning_slot():
    assert _LOGIN_HTML.count("<!--HOSTWARN-->") == 1
