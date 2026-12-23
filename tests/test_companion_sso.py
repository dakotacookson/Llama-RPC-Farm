"""Companion single sign-on hand-off: /companion/sso-done turns the browser's
signed-in session into a one-time pairing link for the app."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from starlette.requests import Request

from routes import assistant as A


def _req(headers=None):
    scope = {"type": "http", "method": "GET", "path": "/companion/sso-done",
             "scheme": "https", "server": ("farm.test", 443),
             "query_string": b"", "root_path": "",
             "headers": [(k.lower().encode(), v.encode())
                         for k, v in (headers or {}).items()]}
    return Request(scope)


def test_signed_in_browser_gets_a_pairing_link():
    A._PAIR_CODES.clear()
    r = asyncio.run(A.companion_sso_done(
        _req({"Authorization": "Bearer sk-sso-user-0000000000000000"})))
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/companion/pair?code=")
    code = loc.split("code=", 1)[1]
    assert A._PAIR_CODES[code]["key"] == "sk-sso-user-0000000000000000"
    assert r.headers["cache-control"] == "no-store"
    # the code works once, like any pairing code
    out = asyncio.run(A.companion_pair_exchange(A.PairExchangeIn(code=code)))
    assert out["key"] == "sk-sso-user-0000000000000000"
    assert code not in A._PAIR_CODES


def test_no_identity_goes_home_without_a_code():
    A._PAIR_CODES.clear()
    r = asyncio.run(A.companion_sso_done(_req()))
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert not A._PAIR_CODES


def test_pair_create_still_returns_the_code():
    A._PAIR_CODES.clear()
    out = asyncio.run(A.companion_pair_create(
        _req({"X-Api-Key": "sk-key-user-00000000000000000000"})))
    assert out["pair_url"].endswith("/companion/pair?code=" + out["code"])
