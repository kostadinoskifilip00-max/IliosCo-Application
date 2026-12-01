"""Service account најава кон Google (OAuth 2.0 JWT bearer, RFC 7523).

Се користат само опсези за читање. Клучот доаѓа од Render Secret File
или од променлива на околина — никогаш не се зачувува во базата.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time

import jwt
import requests

SCOPES_READONLY = (
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
)
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"


class GoogleAuthError(Exception):
    """Грешка при најава со service account (порака на македонски)."""


def load_service_account_info(config: dict) -> tuple[dict | None, str]:
    """Враќа (info, извор). info е None ако не е поставен клуч."""
    raw = (config.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if raw:
        text = raw
        if not raw.startswith("{"):
            try:
                text = base64.b64decode(raw).decode("utf-8")
            except Exception as exc:
                raise GoogleAuthError("GOOGLE_SERVICE_ACCOUNT_JSON не е ни JSON ни base64 JSON.") from exc
        return _validate(json.loads(text)), "променлива GOOGLE_SERVICE_ACCOUNT_JSON"
    path = config.get("GOOGLE_SERVICE_ACCOUNT_FILE") or ""
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return _validate(json.load(fh)), f"датотека {path}"
    # Render ги става Secret Files и во коренот на сервисот (кај native runtime).
    alt = os.path.basename(path) if path else ""
    if alt and os.path.isfile(alt):
        with open(alt, encoding="utf-8") as fh:
            return _validate(json.load(fh)), f"датотека {alt}"
    return None, ""


def _validate(info: dict) -> dict:
    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise GoogleAuthError("Клучот не е JSON клуч од service account (type мора да е service_account).")
    for field in ("client_email", "private_key"):
        if not info.get(field):
            raise GoogleAuthError(f"Во JSON клучот недостасува полето „{field}“.")
    return info


class ServiceAccount:
    def __init__(self, info: dict, scopes=SCOPES_READONLY, http=None, clock=time.time):
        self.info = _validate(info)
        self.scopes = tuple(scopes)
        self.http = http or requests.Session()
        self.clock = clock
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    @property
    def email(self) -> str:
        return self.info["client_email"]

    @property
    def token_uri(self) -> str:
        return self.info.get("token_uri") or DEFAULT_TOKEN_URI

    def invalidate(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = 0.0

    def access_token(self) -> str:
        with self._lock:
            if self._token and self.clock() < self._expires_at - 60:
                return self._token
            now = int(self.clock())
            claims = {
                "iss": self.email,
                "scope": " ".join(self.scopes),
                "aud": self.token_uri,
                "iat": now,
                "exp": now + 3600,
            }
            headers = {"kid": self.info["private_key_id"]} if self.info.get("private_key_id") else None
            try:
                assertion = jwt.encode(claims, self.info["private_key"], algorithm="RS256", headers=headers)
            except Exception as exc:
                raise GoogleAuthError("Приватниот клуч во JSON датотеката не може да се прочита.") from exc
            try:
                resp = self.http.post(
                    self.token_uri,
                    data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
                    timeout=30,
                )
            except requests.RequestException as exc:
                raise GoogleAuthError(f"Нема врска со Google ({exc.__class__.__name__}).") from exc
            if resp.status_code != 200:
                try:
                    payload = resp.json()
                except ValueError:
                    payload = {}
                code = payload.get("error", "")
                desc = payload.get("error_description", "")
                hint = {
                    "invalid_grant": "Клучот е поништен, избришан или часовникот не е точен.",
                    "invalid_client": "Service account-от не постои или е оневозможен.",
                    "unauthorized_client": "Service account-от нема дозвола за бараните опсези.",
                }.get(code, "")
                raise GoogleAuthError(f"Google ја одби најавата ({resp.status_code} {code}: {desc}). {hint}".strip())
            data = resp.json()
            self._token = data["access_token"]
            self._expires_at = now + int(data.get("expires_in", 3600))
            return self._token
