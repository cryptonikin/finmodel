"""Адаптер GetAccounts. Привязки gRPC/SDK передаёт вызывающий код, в CLI их пока нет."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from hashlib import sha256
from typing import Protocol

_TARGET = "invest-public-api.tbank.ru:443"
_CHANNEL_OPTIONS = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
_Metadata = tuple[tuple[str, str], ...]


class _Channel(Protocol):
    def close(self) -> None: ...


class _StatusCode(Protocol):
    DEADLINE_EXCEEDED: object


class _Grpc(Protocol):
    RpcError: type[Exception]
    StatusCode: _StatusCode

    def ssl_channel_credentials(self, *, root_certificates: bytes) -> object: ...

    def secure_channel(
        self, target: str, credentials: object, *, options: tuple[tuple[str, int], ...],
    ) -> _Channel: ...


class _Account(Protocol):
    @property
    def id(self) -> str: ...


class _Response(Protocol):
    @property
    def accounts(self) -> Sequence[_Account]: ...


class _UsersServiceStub(Protocol):
    def GetAccounts(
        self, request: object, *, metadata: _Metadata, timeout: float, wait_for_ready: bool,
    ) -> _Response: ...


class GrpcAccountsClient:
    def __init__(
        self,
        *,
        grpc: _Grpc,
        users_stub: Callable[[_Channel], _UsersServiceStub],
        accounts_request: Callable[[], object],
        system_roots_pem: bytes,
        expected_bundle_sha256: str,
    ) -> None:
        # Эталон закрепляется при доверенной сборке после проверки и установки CA.
        # Пин подтверждает целостность бандла, но не происхождение самого CA.
        if (
            not isinstance(system_roots_pem, bytes)
            or not system_roots_pem
            or sha256(system_roots_pem).hexdigest() != expected_bundle_sha256
        ):
            raise ValueError("Системный TLS-бандл отсутствует или не совпадает с эталоном.")
        self._roots = system_roots_pem
        self._grpc = grpc
        self._users_stub = users_stub
        self._accounts_request = accounts_request

    def get_accounts(self, *, token: str, timeout_seconds: float) -> tuple[str, ...]:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("GetAccounts требует положительный конечный дедлайн.")
        if not token or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("Неверный формат секрета для GetAccounts.")

        try:
            credentials = self._grpc.ssl_channel_credentials(root_certificates=self._roots)
            channel = self._grpc.secure_channel(_TARGET, credentials, options=_CHANNEL_OPTIONS)
            try:
                response = self._users_stub(channel).GetAccounts(
                    self._accounts_request(),
                    metadata=(("authorization", f"Bearer {token}"),),
                    timeout=timeout_seconds,
                    wait_for_ready=False,
                )
                return tuple(account.id for account in response.accounts)
            finally:
                channel.close()
        except self._grpc.RpcError as exc:
            code = getattr(exc, "code", None)
            timed_out = callable(code) and code() == self._grpc.StatusCode.DEADLINE_EXCEEDED
        except Exception:  # noqa: BLE001 — ошибки привязок могут содержать приватные данные
            timed_out = False

        # Не связываем публичную ошибку с исходным исключением SDK/gRPC.
        if timed_out:
            raise TimeoutError("Превышен таймаут GetAccounts.")
        raise RuntimeError("Не удалось выполнить GetAccounts.")
