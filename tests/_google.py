"""Shared by test_google.py and test_signup.py: a fake Google token endpoint and one sign-in round trip."""
import base64
import json
import re
import time
from urllib.parse import urlsplit, parse_qs
from app import google, config

config.GOOGLE_ALLOWED_EMAILS = config._allowed_emails("Philipp@Gmail.com=philipp, guest@gmail.com, @family.example")
NEXT_CLAIMS = {}
def fake_exchange(request, code, verifier):
    cl = dict(NEXT_CLAIMS)
    tok = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return {"id_token": "x." + tok(cl) + ".sig", "scope": "openid https://www.googleapis.com/auth/userinfo.email"}
google.exchange = fake_exchange

def csrf(c, path):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)

def google_round(c, start_url, email, sub, method="get", data=None, tamper=None):
    r = (c.post(start_url, data=data, follow_redirects=False) if method == "post" else c.get(start_url, follow_redirects=False))
    assert r.status_code == 303 and r.headers["location"].startswith(google.AUTH_URL), (r.status_code, r.headers.get("location"))
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and "openid" in q["scope"][0] and q["redirect_uri"][0].endswith("/auth/google/callback")
    NEXT_CLAIMS.clear()
    NEXT_CLAIMS.update(iss="https://accounts.google.com", aud=config.GOOGLE_CLIENT_ID, exp=time.time() + 600,
                       nonce=q["nonce"][0], sub=sub, email=email, email_verified=True, given_name="Gee")
    state = q["state"][0]
    if tamper: tamper(NEXT_CLAIMS); state = state if tamper.__name__ != "badstate" else "nope"
    return c.get("/auth/google/callback?state=%s&code=abc" % state, follow_redirects=False)

