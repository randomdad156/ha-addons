"""The ANAF OAuth connection (anaf.py), against a fake ANAF. No real tokens or ids (public repo)."""
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import anaf  # noqa: E402

DAY = 86400


def jwt(exp):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return enc({"alg": "none"}) + "." + enc({"exp": exp}) + ".sig"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeAnaf:
    def __init__(self, clock):
        self.clock = clock
        self.requests = []
        self.n = 0
        self.fail = None
        self.api = {"mesaje": [], "serial": "x"}

    def __call__(self, req, timeout=None):
        url = req.full_url
        body = urllib.parse.parse_qs(req.data.decode()) if req.data else {}
        self.requests.append((url, body, dict(req.header_items())))
        if self.fail:
            raise urllib.error.HTTPError(url, self.fail, "no", {}, io.BytesIO(b'{"error":"invalid_grant"}'))
        if url == anaf.TOKEN_URL:
            self.n += 1
            now = self.clock[0]
            return Resp(json.dumps({"access_token": jwt(now + 90 * DAY) + str(self.n),
                                    "refresh_token": jwt(now + 365 * DAY) + "r" + str(self.n),
                                    "expires_in": 90 * DAY, "token_type": "bearer"}).encode())
        return Resp(json.dumps(self.api).encode())


class Notes:
    def __init__(self):
        self.sent = []

    def send(self, title, message, tag=None):
        self.sent.append(message)


class AnafTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "anaf-token.json")
        self.clock = [1_800_000_000.0]
        self.fake = FakeAnaf(self.clock)
        self.notes = Notes()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, cid="id-1", secret="sec-1"):
        return anaf.Anaf(cid, secret, "", self.path, self.notes, urlopen=self.fake, clock=lambda: self.clock[0])

    def connect(self, a):
        url = a.authorize_url()["url"]
        q = urllib.parse.parse_qs(url.split("?", 1)[1])
        return a.connect(anaf.DEFAULT_REDIRECT + "?code=abc123&state=" + q["state"][0]), q

    def test_not_configured(self):
        a = self.make("", "")
        self.assertFalse(a.status()["configured"])
        with self.assertRaises(anaf.AnafError):
            a.authorize_url()

    def test_authorize_url_and_connect(self):
        a = self.make()
        st, q = self.connect(a)
        self.assertEqual(q["client_id"], ["id-1"])
        self.assertEqual(q["redirect_uri"], [anaf.DEFAULT_REDIRECT])
        self.assertEqual(q["response_type"], ["code"])
        self.assertTrue(st["connected"])
        url, body, _ = self.fake.requests[-1]
        self.assertEqual(url, anaf.TOKEN_URL)
        self.assertEqual(body["grant_type"], ["authorization_code"])
        self.assertEqual(body["code"], ["abc123"])
        self.assertEqual(body["redirect_uri"], [anaf.DEFAULT_REDIRECT])
        self.assertNotIn("client_secret", body)
        self.assertEqual(body["token_content_type"], ["jwt"])
        headers = self.fake.requests[-1][2]
        self.assertEqual(headers["Authorization"], "Basic " + base64.b64encode(b"id-1:sec-1").decode())
        # expiry comes from the JWTs; tokens never appear in the status
        self.assertAlmostEqual(st["refreshUntil"], self.clock[0] + 365 * DAY)
        self.assertNotIn("access_token", json.dumps(st))
        # the file survives a restart
        self.assertTrue(self.make().connected())

    def test_cloud_callback(self):
        a = self.make()
        cb = "https://home.example/abc_atelier/anaf/callback"
        r = a.authorize_url(cb)
        q = urllib.parse.parse_qs(r["url"].split("?", 1)[1])
        self.assertEqual(q["redirect_uri"], [cb])
        a.connect(cb + "?code=c1&state=" + q["state"][0])
        self.assertEqual(self.fake.requests[-1][1]["redirect_uri"], [cb])   # the same one at the token step
        # anything else falls back to the configured (localhost) address
        for bad in ("http://home.example/x/anaf/callback", "https://home.example/other", "javascript:x", ""):
            q = urllib.parse.parse_qs(a.authorize_url(bad)["url"].split("?", 1)[1])
            self.assertEqual(q["redirect_uri"], [anaf.DEFAULT_REDIRECT])

    def test_access_denied_explained(self):
        a = self.make()
        a.authorize_url()
        with self.assertRaises(anaf.AnafError) as e:
            a.connect("https://localhost/atelier-anaf?error=access_denied&state=x")
        self.assertIn("certificate", str(e.exception))

    def test_wrong_or_old_state_and_bad_paste(self):
        a = self.make()
        a.authorize_url()
        with self.assertRaises(anaf.AnafError):
            a.connect(anaf.DEFAULT_REDIRECT + "?code=abc&state=other")
        with self.assertRaises(anaf.AnafError):
            a.connect("https://localhost/atelier-anaf?error=access_denied&error_description=refused")
        with self.assertRaises(anaf.AnafError):
            a.connect("")
        self.clock[0] += 2 * 3600
        with self.assertRaises(anaf.AnafError):
            a.connect("abc")            # a bare code is accepted, but this Connect is too old

    def test_access_token_renews_near_its_end(self):
        a = self.make()
        self.connect(a)
        first = a.access_token()
        self.clock[0] += 50 * DAY
        self.assertEqual(a.access_token(), first)            # still 40 days left
        self.clock[0] += 35 * DAY
        renewed = a.access_token()                           # 5 days left: renewed
        self.assertNotEqual(renewed, first)
        self.assertEqual(self.fake.requests[-1][1]["grant_type"], ["refresh_token"])
        # the renewal brought a new refresh token: a year from now again
        self.assertAlmostEqual(a.st["refresh_until"], self.clock[0] + 365 * DAY)

    def test_warns_before_the_connection_ends_and_on_failed_renew(self):
        a = self.make()
        self.connect(a)
        self.fake.fail = 400
        self.clock[0] += 340 * DAY                           # access long expired: renew fails
        a.check()
        a.check()
        self.assertEqual(len(self.notes.sent), 1)
        self.assertIn("could not renew", self.notes.sent[0])
        self.fake.fail = None
        a.check()                                            # renews; 365-day refresh from now
        self.assertEqual(len(self.notes.sent), 1)

    def test_refresh_ending_warnings_once_each(self):
        a = self.make()
        self.connect(a)
        a.st["refresh_until"] = self.clock[0] + 20 * DAY
        a.check()
        a.check()
        a.st["refresh_until"] = self.clock[0] + 5 * DAY
        a.check()
        self.assertEqual(len(self.notes.sent), 2)
        self.assertIn("ends in 20 day", self.notes.sent[0])

    def test_check_connection_call(self):
        a = self.make()
        self.connect(a)
        self.fake.api = {"eroare": "Nu exista mesaje in ultimele 1 zile", "titlu": "Lista Mesaje"}
        r = a.test("RO 1234")
        self.assertTrue(r["lastTest"]["ok"])
        url, _, headers = self.fake.requests[-1]
        self.assertIn("/prod/FCTEL/rest/listaMesajeFactura?zile=1&cif=1234", url)
        self.assertTrue(headers["Authorization"].startswith("Bearer "))
        self.fake.api = {"eroare": "Nu aveti drept de inrolare in spatiul virtual pentru CIF=1234"}
        with self.assertRaises(anaf.AnafError):
            a.test("1234")
        with self.assertRaises(anaf.AnafError):
            a.test("")

    def test_disconnect(self):
        a = self.make()
        self.connect(a)
        self.assertFalse(a.disconnect()["connected"])
        self.assertFalse(self.make().connected())
        with self.assertRaises(anaf.AnafError):
            a.access_token()



class AnafLightTests(unittest.TestCase):
    """The sidebar light (anafLight in the app), run in node."""

    def test_states(self):
        import re
        import shutil as sh
        import subprocess
        if not sh.which("node"):
            self.skipTest("node not installed")
        html = open(os.path.join(os.path.dirname(__file__), "..", "build", "app_template.html"), encoding="utf-8").read()
        fn = re.search(r"function anafLight\(an,now\)\{.*?\n\}", html, re.S).group(0)
        now = 1_800_000_000
        cases = {
            "none": None,
            "unset": {"ok": True, "configured": False},
            "notconn": {"ok": True, "configured": True, "connected": False},
            "ok": {"ok": True, "configured": True, "connected": True, "refreshUntil": now + 200 * DAY},
            "ending": {"ok": True, "configured": True, "connected": True, "refreshUntil": now + 12 * DAY},
            "renew": {"ok": True, "configured": True, "connected": True, "refreshUntil": now + 200 * DAY,
                      "lastError": "x"},
            "noaccess": {"ok": True, "configured": True, "connected": True, "refreshUntil": now + 200 * DAY,
                         "lastTest": {"at": now, "ok": False, "detail": "Nu aveti drept"}},
        }
        js = fn + "\nconst c=" + json.dumps(cases) + ";const o={};for(const k in c)o[k]=anafLight(c[k]," + str(now) + \
            ");console.log(JSON.stringify(o));"
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["none"]["state"], "off")
        self.assertEqual(out["unset"]["state"], "off")
        self.assertEqual((out["notconn"]["state"], out["notconn"]["label"]), ("warn", "not connected"))
        self.assertEqual(out["ok"]["state"], "ok")
        self.assertEqual((out["ending"]["state"], out["ending"]["label"]), ("warn", "ends in 12 d"))
        self.assertEqual(out["renew"]["state"], "error")
        self.assertEqual(out["noaccess"]["label"], "no access")


if __name__ == "__main__":
    unittest.main()
