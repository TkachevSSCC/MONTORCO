"""Минимальный HTTP-клиент для SIGMA Events API."""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen


class SigmaError(RuntimeError):
    """Ошибка конфигурации или HTTP-вызова SIGMA."""


class SigmaClient:
    def __init__(self) -> None:
        self.events_api = os.environ.get(
            "EVENTS_API", "https://fwsigma.nsu.ru/api-gateway/events"
        ).rstrip("/")
        self.auth_api = os.environ.get(
            "AUTH_API", "https://fwsigma.nsu.ru/api-gateway/auth"
        ).rstrip("/")
        self.keycloak_url = os.environ.get(
            "KEYCLOAK_URL", "https://fwsigma.nsu.ru/keycloak"
        ).rstrip("/")
        self.realm = os.environ.get("REALM", "sigma")
        self.token_url = os.environ.get("TOKEN_URL")
        if not self.token_url:
            self.token_url = (
                f"{self.keycloak_url}/realms/{self.realm}"
                "/protocol/openid-connect/token"
            )
        self.user_client_id = os.environ.get("USER_CLIENT_ID", "sigma-frontend")
        self.redirect_uri = os.environ.get(
            "REDIRECT_URI", "http://localhost:3000/callback"
        )

        self.client_id = os.environ.get("APP_CLIENT_ID")
        self.client_secret = os.environ.get("APP_CLIENT_SECRET")
        self.source_id = os.environ.get("SOURCE_ID")
        self._access_token: str | None = None
        self._token_expires_at = 0.0
        self._user_access_token: str | None = None
        self._user_refresh_token: str | None = None

    def _require_config(self) -> None:
        missing = [
            name for name, value in (
                ("APP_CLIENT_ID", self.client_id),
                ("APP_CLIENT_SECRET", self.client_secret),
                ("SOURCE_ID", self.source_id),
            ) if not value
        ]
        if missing:
            raise SigmaError("Не заданы переменные окружения: " + ", ".join(missing))

    @staticmethod
    def _request(url: str, data: bytes | None = None,
                 headers: dict[str, str] | None = None,
                 method: str | None = None) -> bytes:
        request = Request(url, data=data, headers=headers or {}, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise SigmaError(f"SIGMA вернула HTTP {exc.code}: {detail}") from exc
        except URLError as exc:
            raise SigmaError(f"Не удалось подключиться к SIGMA: {exc.reason}") from exc

    @staticmethod
    def _json(raw: bytes, message: str) -> object:
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise SigmaError(message) from exc

    @staticmethod
    def _bearer(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def build_login_url(self) -> tuple[str, str, str]:
        """Создать URL входа PKCE и вернуть (url, verifier, state).

        URL нужно открыть в браузере. После возврата передайте код в
        :meth:`exchange_user_code`, используя возвращённые verifier и state.
        """
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(24)
        import base64
        import hashlib

        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        params = {
            "client_id": self.user_client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "openid",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        url = (
            f"{self.keycloak_url}/realms/{self.realm}"
            f"/protocol/openid-connect/auth?{urlencode(params)}"
        )
        return url, verifier, state

    def exchange_user_code(self, code: str, verifier: str,
                           state: str | None = None,
                           returned_url: str | None = None) -> dict:
        """Обменять одноразовый authorization code на пользовательские токены."""
        if returned_url:
            query = parse_qs(urlparse(returned_url).query)
            returned_state = query.get("state", [None])[0]
            if state and returned_state != state:
                raise SigmaError("Проверка state пользовательского входа не пройдена")
            code = query.get("code", [code])[0]
        body = urlencode({
            "grant_type": "authorization_code",
            "client_id": self.user_client_id,
            "redirect_uri": self.redirect_uri,
            "code": code,
            "code_verifier": verifier,
        }).encode()
        data = self._json(self._request(
            self.token_url, data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        ), "Некорректный ответ Keycloak при входе пользователя")
        if not isinstance(data, dict) or not data.get("access_token"):
            raise SigmaError("Keycloak не вернул пользовательский access_token")
        self._user_access_token = data["access_token"]
        self._user_refresh_token = data.get("refresh_token")
        return data

    def refresh_user_token(self) -> dict:
        """Обновить пользовательский токен через refresh token."""
        if not self._user_refresh_token:
            raise SigmaError("Нет refresh token пользователя; выполните вход заново")
        body = urlencode({
            "grant_type": "refresh_token",
            "client_id": self.user_client_id,
            "refresh_token": self._user_refresh_token,
        }).encode()
        data = self._json(self._request(
            self.token_url, data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        ), "Некорректный ответ Keycloak при обновлении токена")
        if not isinstance(data, dict) or not data.get("access_token"):
            raise SigmaError("Keycloak не вернул обновлённый access_token")
        self._user_access_token = data["access_token"]
        self._user_refresh_token = data.get("refresh_token", self._user_refresh_token)
        return data

    def _user_token(self) -> str:
        if not self._user_access_token:
            raise SigmaError("Сначала выполните пользовательский вход через Keycloak")
        return self._user_access_token

    @staticmethod
    def _no_auth() -> bool:
        return os.environ.get("SIGMA_NO_AUTH", "").lower() in {"1", "true", "yes"}

    def _events_headers(self, content_type: bool = False) -> dict[str, str]:
        headers = {"Content-Type": "application/json"} if content_type else {}
        if not self._no_auth():
            headers["Authorization"] = f"Bearer {self._user_token()}"
        return headers

    def register_source(self, name: str, description: str, ip: str,
                        domain: str, data_schema: dict,
                        active: bool = True) -> dict:
        """Зарегистрировать источник и вернуть URL/ответ Events API."""
        body = json.dumps({
            "name": name, "description": description, "ip": ip,
            "active": active, "domain": domain, "data_schema": data_schema,
        }, ensure_ascii=False).encode()
        raw = self._request(
            f"{self.events_api}/sources/", data=body,
            headers=self._events_headers(content_type=True),
            method="POST",
        )
        value = self._json(raw, "SIGMA вернула некорректный ответ регистрации источника")
        return {"url": value} if isinstance(value, str) else value

    def get_source(self, source_id: str | None = None) -> dict:
        """Получить карточку источника."""
        source_id = source_id or self.source_id
        if not source_id:
            raise SigmaError("Не задан SOURCE_ID")
        raw = self._request(
            f"{self.events_api}/sources/{source_id}",
            headers=self._events_headers(),
        )
        value = self._json(raw, "SIGMA вернула некорректную карточку источника")
        if not isinstance(value, dict):
            raise SigmaError("Карточка источника имеет неверный формат")
        return value

    def register_app(self, user_id: str, name: str, description: str,
                     url: str, secret_key: str | None = None) -> dict:
        """Зарегистрировать приложение поставщика через Auth API."""
        secret_key = secret_key or secrets.token_urlsafe(48)
        body = json.dumps({
            "name": name, "description": description,
            "url": url, "secret_key": secret_key,
        }, ensure_ascii=False).encode()
        raw = self._request(
            f"{self.auth_api}/users/{user_id}/apps/", data=body,
            headers={**self._bearer(self._user_token()), "Content-Type": "application/json"},
            method="POST",
        )
        value = self._json(raw, "Auth API вернул некорректный ответ регистрации приложения")
        if not isinstance(value, dict):
            raise SigmaError("Ответ регистрации приложения имеет неверный формат")
        return {**value, "client_id": f"app-{value['app_id']}", "secret_key": secret_key}

    @staticmethod
    def source_id_from_registration(value: dict | str) -> str:
        """Извлечь source_id из URL, возвращённого POST /sources/."""
        source_url = value.get("url") if isinstance(value, dict) else value
        if not isinstance(source_url, str):
            raise SigmaError("Ответ регистрации источника не содержит URL")
        match = re.search(r"/sources/([^/]+)/events/?$", urlparse(source_url).path)
        if not match:
            raise SigmaError(f"Не удалось извлечь SOURCE_ID из URL: {source_url}")
        return match.group(1)

    def _token(self) -> str:
        self._require_config()
        if self._access_token and time.time() < self._token_expires_at - 30:
            return self._access_token

        body = urlencode({
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }).encode()
        raw = self._request(
            self.token_url,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            token_data = json.loads(raw)
            self._access_token = token_data["access_token"]
            self._token_expires_at = time.time() + int(token_data["expires_in"])
        except (ValueError, KeyError, TypeError) as exc:
            raise SigmaError("Некорректный ответ Keycloak при получении токена") from exc
        return self._access_token

    def send_event(self, description: str, payload: dict,
                   timestamp: datetime | None = None) -> str:
        """Отправить одно событие источника и вернуть ответ SIGMA."""
        event_time = timestamp or datetime.now(timezone.utc)
        if event_time.tzinfo is None:
            raise ValueError("timestamp должен содержать часовой пояс")
        message = {
            "msg": {
                "description": description,
                "timestamp": event_time.astimezone(timezone.utc).isoformat(),
                "payload": payload,
            }
        }
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        url = f"{self.events_api}/sources/{self.source_id}/events/"
        headers = {
            "Content-Type": "application/json",
        }
        if not self._no_auth():
            self._require_config()
            headers["Authorization"] = f"Bearer {self._token()}"
        return self._request(url, data=body, headers=headers).decode("utf-8", "replace")

    def send_sensor_reading(self, sensor_id: str, co2: int | None,
                            temperature: float | None,
                            timestamp: datetime | None = None,
                            **extra: object) -> str:
        """Отправить показание CO₂-датчика как событие SIGMA.

        Поля ``co2`` и ``temperature`` передаются в ``msg.payload``. Вызов
        принимает дополнительные согласованные поля, например ``humidity``.
        """
        payload: dict[str, object] = {
            "sensor_id": sensor_id,
            "co2": co2,
            "temperature": temperature,
            **extra,
        }
        return self.send_event("Показание датчика CO₂", payload, timestamp)

    def list_events(self, limit: int = 10, skip: int = 0,
                    order: str = "desc") -> object:
        """Получить события источника для проверки приёма и обработки."""
        query = urlencode({"limit": limit, "skip": skip, "order": order})
        url = f"{self.events_api}/sources/{self.source_id}/events/?{query}"
        raw = self._request(
            url,
            headers=self._events_headers(),
        )
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise SigmaError("SIGMA вернула некорректный JSON") from exc
