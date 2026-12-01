"""Google клиент со лажен HTTP (без мрежа): JWT најава, страничење, повторувања, грешки."""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.google.auth import GoogleAuthError, ServiceAccount, load_service_account_info
from app.google.client import GoogleApiError, GoogleClient


def _key():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode()
    return k, pem


class Resp:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code = status
        self._payload = payload
        self._content = content
        self.text = json.dumps(payload) if payload is not None else ""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._content), chunk_size):
            yield self._content[i:i + chunk_size]

    def close(self):
        pass


class FakeHTTP:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.posts = []
        self.requests = []

    def post(self, url, data=None, timeout=None):
        self.posts.append((url, data))
        return Resp(200, {"access_token": "tok-1", "expires_in": 3600, "token_type": "Bearer"})

    def request(self, method, url, params=None, headers=None, timeout=None, stream=False):
        self.requests.append((method, url, params, headers))
        return self.responses.pop(0)


def _account(http, clock=time.time):
    k, pem = _key()
    info = {"type": "service_account", "client_email": "sa@proj.iam.gserviceaccount.com", "private_key": pem,
            "private_key_id": "kid123", "token_uri": "https://oauth2.googleapis.com/token"}
    return ServiceAccount(info, http=http, clock=clock), k


def test_jwt_assertion_is_signed_and_readonly():
    http = FakeHTTP()
    acc, key = _account(http)
    assert acc.access_token() == "tok-1"
    _url, data = http.posts[0]
    assert data["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    claims = jwt.decode(data["assertion"], key.public_key(), algorithms=["RS256"],
                        audience="https://oauth2.googleapis.com/token")
    assert claims["iss"] == "sa@proj.iam.gserviceaccount.com"
    assert claims["scope"].split() == ["https://www.googleapis.com/auth/drive.readonly",
                                       "https://www.googleapis.com/auth/spreadsheets.readonly"]
    assert claims["exp"] - claims["iat"] == 3600
    assert jwt.get_unverified_header(data["assertion"])["kid"] == "kid123"
    acc.access_token()
    assert len(http.posts) == 1  # токенот се чува до истек


def test_pagination_and_retry_on_rate_limit():
    http = FakeHTTP([
        Resp(429, {"error": {"code": 429, "message": "Rate", "errors": [{"reason": "rateLimitExceeded"}]}}),
        Resp(200, {"files": [{"id": "a"}], "nextPageToken": "p2"}),
        Resp(200, {"files": [{"id": "b"}]}),
    ])
    acc, _ = _account(http)
    sleeps = []
    client = GoogleClient(acc, http=http, sleep=sleeps.append)
    ids = [f["id"] for f in client.iter_children("1RootFolderIliosDokumentacija00001")]
    assert ids == ["a", "b"]
    assert len(sleeps) == 1
    params = http.requests[-1][2]
    assert params["pageToken"] == "p2"
    assert "'1RootFolderIliosDokumentacija00001' in parents" in params["q"]
    assert params["supportsAllDrives"] == "true"


def test_error_is_explained_in_macedonian():
    http = FakeHTTP([Resp(404, {"error": {"code": 404, "message": "File not found", "errors": [{"reason": "notFound"}]}})])
    acc, _ = _account(http)
    client = GoogleClient(acc, http=http, sleep=lambda s: None)
    with pytest.raises(GoogleApiError) as e:
        client.get_file("1RootFolderIliosDokumentacija00001")
    assert e.value.status == 404
    assert "споделувањето" in e.value.human


def test_invalid_id_never_reaches_google():
    http = FakeHTTP([])
    acc, _ = _account(http)
    client = GoogleClient(acc, http=http)
    with pytest.raises(GoogleApiError):
        client.get_file("'; drop")
    assert http.requests == []


def test_download_limit():
    http = FakeHTTP([Resp(200, None, content=b"x" * 3000)])
    acc, _ = _account(http)
    client = GoogleClient(acc, http=http)
    with pytest.raises(GoogleApiError) as e:
        client.download("1RootFolderIliosDokumentacija00001", max_bytes=1000)
    assert e.value.status == 413


def test_client_has_no_write_methods():
    forbidden = ("create", "update", "delete", "move", "trash", "upload", "copy", "batch_update", "patch")
    names = [n for n in dir(GoogleClient) if not n.startswith("_")]
    assert not [n for n in names if any(n.startswith(f) for f in forbidden)]
    import inspect

    import app.google.client as mod
    src = inspect.getsource(mod)
    assert '"POST"' not in src and '"PATCH"' not in src and '"DELETE"' not in src and '"PUT"' not in src


def test_load_service_account_info_sources(tmp_path):
    _, pem = _key()
    info = {"type": "service_account", "client_email": "x@y.iam.gserviceaccount.com", "private_key": pem}
    p = tmp_path / "google-service-account.json"
    p.write_text(json.dumps(info))
    got, source = load_service_account_info({"GOOGLE_SERVICE_ACCOUNT_FILE": str(p)})
    assert got["client_email"] == "x@y.iam.gserviceaccount.com" and "датотека" in source
    import base64
    b64 = base64.b64encode(json.dumps(info).encode()).decode()
    got2, src2 = load_service_account_info({"GOOGLE_SERVICE_ACCOUNT_JSON": b64})
    assert got2["client_email"] == info["client_email"] and "GOOGLE_SERVICE_ACCOUNT_JSON" in src2
    assert load_service_account_info({"GOOGLE_SERVICE_ACCOUNT_FILE": str(tmp_path / "nema.json")}) == (None, "")
    with pytest.raises(GoogleAuthError):
        load_service_account_info({"GOOGLE_SERVICE_ACCOUNT_JSON": json.dumps({"type": "user"})})


def test_sheet_grids_collects_all_link_kinds_and_chip_fallback():
    grid = {"sheets": [{"properties": {"title": "Мапа"}, "data": [{"rowData": [
        {"values": [{"formattedValue": "Код"}, {"formattedValue": "Линк"}]},
        {"values": [
            {"formattedValue": "PR-01"},
            {"formattedValue": "отвори", "hyperlink": "https://drive.google.com/file/d/1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/view"},
        ]},
        {"values": [
            {"formattedValue": "PR-02"},
            {"formattedValue": "види тука", "textFormatRuns": [
                {"format": {}}, {"startIndex": 5, "format": {"link": {"uri": "https://docs.google.com/document/d/1bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/edit"}}}]},
        ]},
    ]}]}]}
    chip_grid = {"sheets": [{"properties": {"title": "Мапа"}, "data": [{"rowData": [
        {"values": [{"formattedValue": "@", "chipRuns": [{"chip": {"richLinkProperties": {
            "uri": "https://docs.google.com/document/d/1ccccccccccccccccccccccccccccccccc/edit"}}}]}]},
    ]}]}]}
    http = FakeHTTP([Resp(200, grid), Resp(400, {"error": {"code": 400, "message": "Invalid field: chipRuns"}}),
                     Resp(200, chip_grid)])
    acc, _ = _account(http)
    client = GoogleClient(acc, http=http, sleep=lambda s: None)
    rows = client.sheet_grids("1MapSheetIdAbcdefghijklmnopqrstuvw", ["Мапа"])["Мапа"]
    assert rows[1][1]["links"] == ["https://drive.google.com/file/d/1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/view"]
    assert rows[2][1]["links"] == ["https://docs.google.com/document/d/1bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/edit"]
    params = http.requests[0][2]
    assert params["ranges"] == ["'Мапа'!A1:AZ5000"] and "chipRuns" in params["fields"]
    # стар API без chipRuns: повторен повик без тоа поле
    rows2 = client.sheet_grids("1MapSheetIdAbcdefghijklmnopqrstuvw", ["Мапа"])["Мапа"]
    assert "chipRuns" not in http.requests[-1][2]["fields"]
    assert rows2[0][0]["v"] == "@"


def test_values_batch_profiles():
    http = FakeHTTP([Resp(200, {"valueRanges": [
        {"values": [["Датум", "Добавувач"], ["01.02.2025", "Агро"]]},
        {"values": [["Датум"], ["01.02.2025"], ["03.02.2025"]]},
    ]})])
    acc, _ = _account(http)
    client = GoogleClient(acc, http=http)
    out = client.sheet_profiles_raw("1RegSheetIdAbcdefghijklmnopqrstuvw", ["Прием 2025"])
    head, count = out["Прием 2025"]
    assert head[0] == ["Датум", "Добавувач"] and count == 3
    url, params = http.requests[0][1], http.requests[0][2]
    assert url.endswith("/values:batchGet")
    assert params["ranges"] == ["'Прием 2025'!A1:AZ40", "'Прием 2025'!A:A"]
