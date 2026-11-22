"""Определение страны выхода без секретов, банковского клиента и БД."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests

from app.context import ConfigError, load_yaml

log = logging.getLogger(__name__)
RUSSIA = "RU"
_MAX_RESPONSE_BYTES = 32
# ISO 3166-1 alpha-2: не считать служебные коды вроде XX/ZZ определённой страной.
_ISO_ALPHA2_CODES = """
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT
JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO
MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA
RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR
TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
"""
_COUNTRIES = frozenset(_ISO_ALPHA2_CODES.split())

FetchCountry = Callable[[str, float], bytes | None]


@dataclass(frozen=True)
class NetCheckConfig:
    urls: tuple[str, str]
    timeout_seconds: float
    require_country: str | None = RUSSIA


def _country(value: str) -> str | None:
    stripped = value.strip()
    if stripped.isascii() and stripped.upper() in _COUNTRIES:
        return stripped.upper()
    return None


def _https_url(value: object, key: str) -> str:
    if isinstance(value, str) and not any(c.isspace() for c in value):
        try:
            parts = urlsplit(value)
            if (parts.scheme == "https" and parts.hostname and parts.username is None
                    and parts.password is None and "?" not in value and "#" not in value
                    and (parts.port is None or parts.port > 0)):
                return value
        except ValueError:
            pass
    raise ConfigError(f"net_check.{key}: нужен HTTPS URL без учётных данных, параметров и фрагмента")


def load_net_check_config(config_dir: Path) -> NetCheckConfig:
    try:
        data = load_yaml(config_dir / "net_check.yaml")
    except UnicodeError:
        raise ConfigError("net_check.yaml: ожидается UTF-8") from None
    net = data.get("net_check")
    tinvest = data.get("tinvest", {})
    if not isinstance(net, dict) or not isinstance(tinvest, dict):
        raise ConfigError("net_check.yaml: неверная структура разделов net_check или tinvest")
    urls = (
        _https_url(net.get("primary_url"), "primary_url"),
        _https_url(net.get("fallback_url"), "fallback_url"),
    )
    timeout = net.get("timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 60:
        raise ConfigError("net_check.timeout_seconds: ожидается число больше 0 и не больше 60")
    required = tinvest.get("require_country", RUSSIA)
    if required == "":
        return NetCheckConfig(urls, timeout, None)
    code = _country(required) if isinstance(required, str) else None
    if code is None:
        raise ConfigError('tinvest.require_country: ожидается код ISO 3166-1 alpha-2 или явное ""')
    return NetCheckConfig(urls, timeout, code)


def fetch_country(url: str, timeout: float) -> bytes | None:
    # Изолированный запрос: без .netrc, прокси из env, пользовательских заголовков и редиректов.
    with requests.Session() as session:
        session.trust_env = False
        with session.get(url, timeout=timeout, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                return None
            body = bytearray()
            for chunk in response.iter_content(chunk_size=_MAX_RESPONSE_BYTES + 1):
                body.extend(chunk)
                if len(body) > _MAX_RESPONSE_BYTES:
                    return None
            return bytes(body)


def detect_country(config: NetCheckConfig, *, fetch: FetchCountry | None = None) -> str | None:
    if fetch is None:
        fetch = fetch_country
    for url in config.urls:
        try:
            body = fetch(url, config.timeout_seconds)
        except OSError:  # включая сетевые исключения Requests; не логировать их текст
            continue
        if body is not None and len(body) <= _MAX_RESPONSE_BYTES:
            code = _country(body.decode("ascii", errors="replace"))
            if code is not None:
                return code
    return None


def run_net_check(config: NetCheckConfig) -> int:
    country = detect_country(config)
    if country is None:
        log.warning("страна выхода не определена")
        return 2
    print(country)
    log.info("%s", country)
    return 0 if country == RUSSIA else 1
