"""Проверка токена одним read-only GetAccounts. Рабочий транспорт пока не подключён."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Protocol

from app.context import ConfigError
from app.net_check import RUSSIA, load_net_check_config
from app.settings import Settings, SettingsError
from app.tinvest_guard import guarded_tinvest_call, run_tinvest_command

TINVEST_TOKEN_SECRET = "tinvest_token"  # noqa: S105 — имя файла секрета  # pragma: allowlist secret
ACCOUNTS_DEADLINE_SECONDS = 10.0


class AccountsClient(Protocol):
    def get_accounts(self, *, token: str, timeout_seconds: float) -> Sequence[str]:
        """Один TLS RPC с дедлайном; вернуть только ID, без логов и телеметрии.

        Открывать и закрывать канал только здесь; не повторять RPC. Ошибку
        DEADLINE_EXCEEDED преобразовать в TimeoutError.
        """
        ...


def _error(message: str, exit_code: int) -> int:
    print(message, file=sys.stderr)
    return exit_code


def _mask(account_id: str) -> str:
    if len(account_id) > 4 and account_id.isascii() and account_id.isdecimal():
        return f"…{account_id[-4:]}"
    # Короткий ID нельзя показать целиком, неожиданный формат — даже частично.
    return "…"


def _request_accounts(settings: Settings, client: AccountsClient) -> int:
    try:
        token = settings.read_secret(TINVEST_TOKEN_SECRET)
    except (SettingsError, OSError):
        return _error("Секрет Docker tinvest_token недоступен.", 2)
    if not token or any(char.isspace() for char in token):
        return _error("Секрет Docker tinvest_token пуст или имеет неверный формат.", 2)

    try:
        accounts = client.get_accounts(token=token, timeout_seconds=ACCOUNTS_DEADLINE_SECONDS)
        if isinstance(accounts, (str, bytes)):
            raise TypeError("ожидается список ID")
        masks = [_mask(account_id) for account_id in accounts]
    except TimeoutError:
        return _error("Превышен таймаут GetAccounts.", 1)
    except Exception:  # noqa: BLE001 — текст и тип ошибки транспорта могут содержать чувствительные данные
        return _error("Не удалось получить список счетов Т-Инвестиций.", 1)

    print("\n".join(masks) if masks else "Счета не найдены.")
    return 0


def run_tinvest_accounts(*, settings: Settings | None = None, client: AccountsClient | None = None) -> int:
    if client is None:
        return _error("Транспорт Т-Инвестиций не подключён: требуются проверенные SDK и CA.", 2)
    try:
        settings = settings if settings is not None else Settings.from_env()
        config = load_net_check_config(settings.config_dir)
    except (SettingsError, ConfigError):
        return _error("Ошибка настроек проверки Т-Инвестиций.", 2)
    if config.require_country != RUSSIA:
        return _error("Для tinvest-accounts настройка tinvest.require_country должна быть RU.", 2)

    # При отказе по стране не читать секрет и не вызывать транспорт (даже для открытия канала).
    return run_tinvest_command(lambda: guarded_tinvest_call(config, lambda: _request_accounts(settings, client)))
