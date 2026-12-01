"""Интеграција со Google (само читање во ФАЗА 1)."""
from __future__ import annotations

from .auth import (
    GoogleAuthError,
    ServiceAccount,
    load_service_account_info,
)
from .client import FOLDER_MIME, GoogleApiError, GoogleClient, valid_id  # noqa: F401


def credentials_status(config: dict) -> dict:
    """Дали е поставен клучот (без мрежен повик)."""
    if config.get("GOOGLE_CLIENT_FACTORY") is not None:
        return {"configured": True, "email": "тест (симулиран Google)", "source": "тест", "error": None}
    try:
        info, source = load_service_account_info(config)
    except (GoogleAuthError, ValueError) as exc:
        return {"configured": False, "email": None, "source": None, "error": str(exc)}
    if info is None:
        return {"configured": False, "email": None, "source": None,
                "error": "Не е поставен клуч за service account."}
    return {"configured": True, "email": info.get("client_email"), "source": source, "error": None}


def build_client(config: dict) -> GoogleClient:
    """Создава клиент од конфигурацијата. Тестовите ја заменуваат оваа функција
    преку config["GOOGLE_CLIENT_FACTORY"]."""
    factory = config.get("GOOGLE_CLIENT_FACTORY")
    if factory is not None:
        return factory()
    info, _source = load_service_account_info(config)
    if info is None:
        raise GoogleAuthError(
            "Не е поставен клуч за service account. На Render додадете Secret File "
            "„google-service-account.json“ (или променлива GOOGLE_SERVICE_ACCOUNT_JSON)."
        )
    return GoogleClient(ServiceAccount(info))
