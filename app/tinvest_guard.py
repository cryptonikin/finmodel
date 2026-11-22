"""Общий предохранитель для каждого будущего RPC Т-Инвестиций."""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TypeVar

from app.net_check import FetchCountry, NetCheckConfig, detect_country

NO_RU_IP = "no_ru_ip"
T = TypeVar("T")


class TInvestCountryBlocked(Exception):
    def __init__(self) -> None:
        super().__init__(NO_RU_IP)


def guarded_tinvest_call(
    config: NetCheckConfig, call: Callable[[], T], *, fetch: FetchCountry | None = None,
) -> T:
    """Проверять перед каждым RPC (включая повторы), без кэширования результата."""
    required = config.require_country
    if required is not None and detect_country(config, fetch=fetch) != required:
        raise TInvestCountryBlocked
    return call()


def run_tinvest_command(command: Callable[[], int]) -> int:
    """Обёртка для будущей ручной команды, вызывающей RPC через предохранитель."""
    try:
        return command()
    except TInvestCountryBlocked:
        print("Доступ к Т-Инвестициям заблокирован: включите VPN с IP России и повторите.", file=sys.stderr)
        return 2
