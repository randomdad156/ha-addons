"""The connection to ANAF (OAuth2), for e-Factura.

Setup (done once by the user, never by Atelier):
1. On anaf.ro, logged in with the qualified certificate, register an application ("Profil OAuth")
   for the e-Factura service with the callback address Atelier shows (default
   https://localhost/atelier-anaf). ANAF gives a client ID and a client secret.
2. Paste both into the add-on Configuration (anaf_client_id, anaf_client_secret) and restart.
3. In Atelier > Settings > Invoices & taxes: Connect to ANAF. That opens ANAF's login page; after
   the certificate login ANAF sends the browser to the callback address. Nothing listens there, so
   the page does not load: the user copies that address (it carries ?code=...) back into Atelier,
   which trades the code for tokens here, on the Home Assistant box. ANAF accepts the code for
   only about 60 seconds, so the paste has to be quick.
Registering the application (step 1) needs only an anaf.ro developer account (user + password,
www.anaf.ro/InregOauth); the certificate is used at the login in step 3, by someone with SPV rights
on the PFA's CIF.

Tokens are kept only in /data/anaf-token.json (never in the Atelier data, never sent to the app).
The access token (90 days) is renewed with the refresh token a week before it runs out; each renewal
also brings a new refresh token (365 days), so the connection keeps going on its own. A notification
asks for a new Connect if a renewal fails or the refresh token gets close to its end anyway.
Python stdlib only.
"""
import base64
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://logincert.anaf.ro/anaf-oauth2/v1/authorize"
TOKEN_URL = "https://logincert.anaf.ro/anaf-oauth2/v1/token"
API_URL = {"prod": "https://api.anaf.ro/prod/FCTEL/rest", "test": "https://api.anaf.ro/test/FCTEL/rest"}
DEFAULT_REDIRECT = "https://localhost/atelier-anaf"
DAY = 86400
RENEW_BEFORE = 7 * DAY            # renew the access token when it has less than this left
WARN_DAYS = (30, 7, 1)            # warn before the refresh token runs out
REFRESH_LIFE = 365 * DAY          # used when ANAF does not say how long the refresh token lasts
STATE_TTL = 3600                  # a Connect must be finished within an hour


def log(msg):
    print("[anaf] " + msg, flush=True)


class AnafError(Exception):
    pass


def jwt_exp(token):
    """The 'exp' (seconds) of a JWT, or None when the token is not a readable JWT."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        exp = json.loads(base64.urlsafe_b64decode(part.encode()).decode()).get("exp")
        return float(exp) if exp else None
    except Exception:
        return None


def parse_reply(text):
    """(code, state) from what the user pasted: the whole address, its query, or the code alone."""
    text = (text or "").strip()
    if not text:
        raise AnafError("Paste the address ANAF sent you to (it contains code=...).")
    q = text.split("?", 1)[1] if "?" in text else text
    if "=" in q:
        params = urllib.parse.parse_qs(q.split("#", 1)[0])
        if params.get("error"):
            if params["error"][0] == "access_denied" and not params.get("error_description"):
                raise AnafError(ACCESS_DENIED)
            raise AnafError("ANAF said: %s" % (params.get("error_description") or params["error"])[0])
        code = (params.get("code") or [""])[0]
        state = (params.get("state") or [""])[0]
    else:
        code, state = q, ""
    if not code:
        raise AnafError("No code in that address. Copy the whole address from the browser's address bar.")
    return code, state


def valid_redirect(url):
    """A callback Atelier may ask ANAF for: https, ending in /anaf/callback (the Home Assistant
    panel address, where the app picks up the code). None when not acceptable."""
    url = (url or "").strip()
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if u.scheme != "https" or not u.netloc or u.query or u.fragment or not u.path.endswith("/anaf/callback"):
        return None
    return url


ACCESS_DENIED = ("ANAF refused the login (access_denied), so it sent no code. Possible reasons: the login "
                 "was cancelled, the certificate picked is not the one of your SPV account, or that SPV "
                 "account has no API rights yet (Adaugare utilizator pentru API-uri). Check that vToken "
                 "shows your certificate, then click Connect to ANAF again.")


class Anaf:
    def __init__(self, client_id, client_secret, redirect_uri, state_path, notifier=None,
                 urlopen=None, clock=time.time, env="prod"):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.redirect_uri = (redirect_uri or "").strip() or DEFAULT_REDIRECT
        self.state_path = state_path
        self.notifier = notifier
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self.env = env
        self._lock = threading.RLock()
        self.st = self._load()

    # ---------- state file ----------
    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        return st if isinstance(st, dict) else {}

    def _save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.st, f)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.state_path)

    def configured(self):
        return bool(self.client_id and self.client_secret)

    def connected(self):
        return bool(self.st.get("refresh_token")) and (self.st.get("refresh_until") or 0) > self.clock()

    def status(self):
        st = self.st
        return {"ok": True, "configured": self.configured(), "connected": self.connected(),
                "redirect": self.redirect_uri, "env": self.env,
                "accessUntil": st.get("access_until"), "refreshUntil": st.get("refresh_until"),
                "connectedAt": st.get("connected_at"), "lastRenew": st.get("last_renew"),
                "lastTest": st.get("last_test"), "lastError": st.get("last_error")}

    # ---------- connect ----------
    def authorize_url(self, redirect=None):
        """The ANAF login address for Connect (a fresh state each time).

        redirect: the callback to use this time, e.g. the Home Assistant address
        https://<home>/<panel>/anaf/callback, where Atelier finishes by itself. It must be one of
        the callback URLs registered with the application on anaf.ro. Default: the localhost one."""
        if not self.configured():
            raise AnafError("Add the ANAF client ID and client secret in the add-on Configuration first.")
        redirect = valid_redirect(redirect) or self.redirect_uri
        with self._lock:
            state = secrets.token_urlsafe(16)
            self.st["pending"] = {"state": state, "at": self.clock(), "redirect": redirect}
            self._save()
        q = urllib.parse.urlencode({"response_type": "code", "client_id": self.client_id,
                                    "redirect_uri": redirect, "token_content_type": "jwt",
                                    "state": state})
        return {"ok": True, "url": AUTH_URL + "?" + q, "redirect": redirect}

    def connect(self, pasted):
        if not self.configured():
            raise AnafError("Add the ANAF client ID and client secret in the add-on Configuration first.")
        code, state = parse_reply(pasted)
        with self._lock:
            pend = self.st.get("pending") or {}
            if state and state != pend.get("state"):
                raise AnafError("That address is from an older Connect. Click Connect to ANAF again and use the new one.")
            if pend and self.clock() - (pend.get("at") or 0) > STATE_TTL:
                raise AnafError("This Connect is more than an hour old. Click Connect to ANAF again.")
            tok = self._token({"grant_type": "authorization_code", "code": code,
                               "redirect_uri": pend.get("redirect") or self.redirect_uri})
            self._store(tok)
            self.st.pop("pending", None)
            self.st["connected_at"] = self.clock()
            self.st["warned"] = []
            self.st.pop("last_error", None)
            self._save()
        log("connected")
        return self.status()

    def disconnect(self):
        with self._lock:
            self.st = {}
            self._save()
        log("disconnected")
        return self.status()

    # ---------- tokens ----------
    def _token(self, form):
        # ANAF's procedure: client credentials as HTTP Basic, the rest form-urlencoded, always with
        # token_content_type=jwt (no certificate needed here, only at the browser login)
        form = dict(form, token_content_type="jwt")
        basic = base64.b64encode(("%s:%s" % (self.client_id, self.client_secret)).encode()).decode()
        req = urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode(form).encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded",
                                              "Accept": "application/json", "Authorization": "Basic " + basic})
        try:
            with self._urlopen(req, timeout=30) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                j = json.loads(e.read() or b"{}")
                detail = j.get("error_description") or j.get("error") or ""
            except Exception:
                pass
            raise AnafError("ANAF refused the token request (HTTP %s%s)." % (e.code, ": " + detail if detail else ""))
        except (urllib.error.URLError, OSError) as e:
            raise AnafError("Could not reach ANAF: %s" % getattr(e, "reason", e))
        try:
            tok = json.loads(body)
        except ValueError:
            raise AnafError("ANAF answered with something that is not a token.")
        if not tok.get("access_token"):
            raise AnafError("ANAF did not return a token%s." % (": " + str(tok.get("error_description") or tok.get("error"))
                                                               if tok.get("error") else ""))
        return tok

    def _store(self, tok):
        now = self.clock()
        self.st["access_token"] = tok["access_token"]
        self.st["access_until"] = jwt_exp(tok["access_token"]) or now + float(tok.get("expires_in") or 90 * DAY)
        if tok.get("refresh_token"):
            # every renewal brings a new refresh token (ANAF: "trebuiesc salvate"), good for a year again
            self.st["refresh_token"] = tok["refresh_token"]
            self.st["refresh_until"] = jwt_exp(tok["refresh_token"]) or now + REFRESH_LIFE
            self.st["warned"] = [w for w in self.st.get("warned") or [] if not w.startswith("end-")]

    def renew(self, force=False):
        """Renew the access token with the refresh token when it is close to its end."""
        with self._lock:
            if not self.st.get("refresh_token"):
                return False
            if not force and (self.st.get("access_until") or 0) - self.clock() > RENEW_BEFORE:
                return False
            try:
                tok = self._token({"grant_type": "refresh_token", "refresh_token": self.st["refresh_token"]})
            except AnafError as e:
                self.st["last_error"] = str(e)
                self._save()
                raise
            self._store(tok)
            self.st["last_renew"] = self.clock()
            self.st.pop("last_error", None)
            self.st["warned"] = [w for w in self.st.get("warned") or [] if w != "renew-failed"]
            self._save()
            log("access token renewed")
            return True

    def access_token(self):
        if not self.connected():
            raise AnafError("Atelier is not connected to ANAF (Settings > Invoices & taxes > Connect to ANAF).")
        self.renew()
        return self.st["access_token"]

    # ---------- API ----------
    def get(self, path, params):
        url = API_URL[self.env] + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.access_token(),
                                                   "Accept": "application/json"})
        try:
            with self._urlopen(req, timeout=60) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise AnafError("ANAF answered HTTP %s for %s." % (e.code, path))
        except (urllib.error.URLError, OSError) as e:
            raise AnafError("Could not reach ANAF: %s" % getattr(e, "reason", e))
        try:
            return json.loads(raw)
        except ValueError:
            raise AnafError("ANAF answered with something that is not JSON for %s." % path)

    def test(self, cif):
        """A read-only call: the e-Factura messages of the last day for this CIF."""
        cif = "".join(ch for ch in str(cif or "") if ch.isdigit())
        if not cif:
            raise AnafError("Set your CIF (Settings > Invoices & taxes) first.")
        j = self.get("/listaMesajeFactura", {"zile": 1, "cif": cif})
        err = j.get("eroare") if isinstance(j, dict) else None
        # "Nu exista mesaje ..." only means there were no messages: the access itself works
        ok = not err or "nu exista mesaje" in err.lower() or "nu există mesaje" in err.lower()
        n = len(j.get("mesaje") or []) if isinstance(j, dict) else 0
        with self._lock:
            self.st["last_test"] = {"at": self.clock(), "ok": ok, "cif": cif,
                                    "detail": err or ("%d message(s) in the last day" % n)}
            self._save()
        if not ok:
            raise AnafError("ANAF: %s" % err)
        return dict(self.status(), messages=n, detail=self.st["last_test"]["detail"])

    # ---------- background ----------
    def check(self):
        """Daily: renew the access token when due, warn before the refresh token runs out."""
        if not self.st.get("refresh_token"):
            return None
        try:
            self.renew()
        except AnafError as e:
            self._notify("Atelier could not renew its ANAF access: %s Connect to ANAF again in Settings." % e,
                         "renew-failed")
            return None
        left = ((self.st.get("refresh_until") or 0) - self.clock()) / DAY
        for d in sorted(WARN_DAYS):           # the closest threshold first
            if left <= d:
                self._notify("Atelier's ANAF connection ends in %d day(s). Connect to ANAF again in Settings > "
                             "Invoices & taxes (one certificate login)." % max(0, int(left)), "end-%d" % d)
                break
        return left

    def _notify(self, text, key):
        with self._lock:
            warned = self.st.setdefault("warned", [])
            if key in warned:
                return
            warned.append(key)
            self._save()
        if self.notifier:
            self.notifier.send("Atelier: ANAF connection", text, tag="atelier-anaf")

    def loop(self, every=6 * 3600):
        while True:
            try:
                self.check()
            except Exception as e:          # never let the thread die
                log("check failed: %s" % e)
            time.sleep(every)
