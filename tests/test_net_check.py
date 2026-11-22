import logging
from dataclasses import replace
from unittest.mock import Mock

import pytest
import requests
import yaml

from app.__main__ import main
from app.context import ConfigError
from app.net_check import NetCheckConfig, detect_country, fetch_country, load_net_check_config
from app.settings import REPO_ROOT
from app.tinvest_guard import NO_RU_IP, TInvestCountryBlocked, guarded_tinvest_call, run_tinvest_command
from tests.conftest import FakeSheetsReader, make_books

CONFIG = NetCheckConfig(("https://primary.invalid/country", "https://fallback.invalid/country"), 10)
TEST_IP = "192.0.2.10"  # TEST-NET, не реальный IP владельца


@pytest.fixture(autouse=True)
def no_http(monkeypatch):
    def unexpected(*_a, **_kw):
        pytest.fail("В тестах недопустим реальный HTTP")

    monkeypatch.setattr(requests.sessions.Session, "send", unexpected)


@pytest.mark.parametrize(("responses", "expected", "n_calls"), [
    ([b" ru\r\n"], "RU", 1),
    ([b"KZ"], "KZ", 1),
    ([requests.Timeout(TEST_IP), b"RU"], "RU", 2),
    ([None, b"KZ"], "KZ", 2),
    ([b"ZZ", b"RU"], "RU", 2),
    ([b"RU extra", b"KZ"], "KZ", 2),
    ([b"\xffRU", b"RU"], "RU", 2),
    ([b"RU" + b" " * 32, None], None, 2),
    ([TEST_IP.encode(), requests.ConnectionError(TEST_IP)], None, 2),
    ([TimeoutError(TEST_IP), requests.Timeout(TEST_IP)], None, 2),
])
def test_detect_country(responses, expected, n_calls, caplog):
    fetch = Mock(side_effect=responses)
    assert detect_country(CONFIG, fetch=fetch) == expected
    assert [c.args for c in fetch.call_args_list] == [(url, 10) for url in CONFIG.urls[:n_calls]]
    assert not caplog.records


@pytest.mark.parametrize(("status", "chunks", "expected"), [
    (200, [b"R", b"U\n"], b"RU\n"),
    (302, [], None),
    (429, [], None),
    (200, [b"x" * 30, b"y" * 3], None),
])
def test_fetch_country_uses_isolated_https_session(monkeypatch, status, chunks, expected):
    response = Mock(status_code=status)
    response.iter_content.return_value = iter(chunks)
    response_context = Mock()
    response_context.__enter__ = Mock(return_value=response)
    response_context.__exit__ = Mock()
    session = requests.Session()
    get = Mock(return_value=response_context)
    monkeypatch.setattr(session, "get", get)
    monkeypatch.setattr(requests, "Session", lambda: session)
    assert fetch_country(CONFIG.urls[0], 10) == expected
    get.assert_called_once_with(CONFIG.urls[0], timeout=10, allow_redirects=False, stream=True)
    assert session.trust_env is False and session.verify is True
    assert session.auth is None and not session.proxies
    assert response.iter_content.called == (status == 200)


def test_config_defaults_and_override(tmp_path):
    default = load_net_check_config(REPO_ROOT / "config")
    assert default.require_country == "RU" and default.timeout_seconds == 10
    assert len(set(default.urls)) == 2
    path = tmp_path / "net_check.yaml"
    data = {"net_check": {"primary_url": CONFIG.urls[0], "fallback_url": CONFIG.urls[1]}}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_net_check_config(tmp_path) == CONFIG
    data["tinvest"] = {"require_country": " kz "}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_net_check_config(tmp_path).require_country == "KZ"
    data["tinvest"]["require_country"] = ""
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_net_check_config(tmp_path).require_country is None


@pytest.mark.parametrize(("section", "key", "value"), [
    ("net_check", "primary_url", f"http://{TEST_IP}/country"),
    ("net_check", "fallback_url", f"https://{TEST_IP}@fallback.invalid/country"),
    ("net_check", "fallback_url", f"https://fallback.invalid/?client={TEST_IP}"),
    ("net_check", "timeout_seconds", True),
    ("net_check", "timeout_seconds", 0),
    ("net_check", "timeout_seconds", float("nan")),
    ("tinvest", "require_country", None),
    ("tinvest", "require_country", "ZZ"),
    ("tinvest", "require_country", TEST_IP),
])
def test_invalid_config_fails_without_echoing_values(tmp_path, section, key, value):
    data = {"net_check": {"primary_url": CONFIG.urls[0], "fallback_url": CONFIG.urls[1]}, "tinvest": {}}
    data[section][key] = value
    (tmp_path / "net_check.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_net_check_config(tmp_path)
    assert key in str(exc.value) and TEST_IP not in str(exc.value)


@pytest.mark.parametrize(("body", "exit_code", "output"), [(b"RU", 0, "RU\n"), (b"KZ", 1, "KZ\n"),
                                                            (TEST_IP.encode(), 2, "")])
def test_cli_logs_only_safe_data_without_opening_db(monkeypatch, tmp_path, capsys, body, exit_code, output):
    monkeypatch.setattr("app.net_check.fetch_country", lambda *_: body)
    db = Mock(side_effect=AssertionError("net-check не должен открывать БД"))
    monkeypatch.setattr("app.__main__.Database", db)
    monkeypatch.setenv("FINMODEL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FINMODEL_SECRETS_DIR", str(tmp_path / "secrets-do-not-exist"))
    # Не заменяем корневые обработчики pytest: проверяем форматтеры на отдельном логгере.
    logger = logging.Logger("net-test")
    monkeypatch.setattr("app.net_check.log", logger)
    monkeypatch.setattr("app.logging_setup.logging.getLogger", lambda name=None: logger if name is None else Mock())
    try:
        assert main(["net-check"]) == exit_code
        captured = capsys.readouterr()
        file_log = (tmp_path / "data/logs/finmodel.log").read_text(encoding="utf-8")
        assert captured.out == output and TEST_IP not in (captured.err + file_log)
        assert file_log.rstrip().endswith(output.strip() or "страна выхода не определена")
        db.assert_not_called()
    finally:
        for handler in logger.handlers:
            handler.close()


def test_invalid_config_cli_does_not_query_any_service(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("FINMODEL_CONFIG_DIR", str(tmp_path))
    (tmp_path / "net_check.yaml").write_bytes(b"\xff")
    assert main(["net-check"]) == 2
    assert "UTF-8" in capsys.readouterr().err


def test_net_check_always_compares_with_ru(ctx, monkeypatch, capsys):
    monkeypatch.setattr("app.net_check.load_net_check_config", lambda _: replace(CONFIG, require_country="KZ"))
    monkeypatch.setattr("app.net_check.fetch_country", lambda *_: b"KZ")
    assert main(["net-check"], ctx) == 1
    assert capsys.readouterr().out == "KZ\n"


@pytest.mark.parametrize("response", [b"KZ", b"not a country", requests.Timeout(TEST_IP)])
def test_guard_blocks_fake_bank_bad_or_unknown_country(response, capsys, caplog):
    bank = Mock()
    fetch = Mock(side_effect=[response, response])
    with pytest.raises(TInvestCountryBlocked, match=NO_RU_IP):
        guarded_tinvest_call(CONFIG, bank.get_accounts, fetch=fetch)
    fetch.side_effect = [response, response]
    assert run_tinvest_command(lambda: guarded_tinvest_call(CONFIG, bank.get_accounts, fetch=fetch)) == 2
    captured = capsys.readouterr()
    assert not captured.out and "включите VPN с IP России и повторите" in captured.err
    assert TEST_IP not in captured.err + caplog.text
    assert not bank.mock_calls


def test_guard_checks_again_before_each_rpc():
    bank = Mock()
    fetch = Mock(side_effect=[b"RU", b"KZ"])
    assert guarded_tinvest_call(CONFIG, bank.get_accounts, fetch=fetch) == bank.get_accounts.return_value
    with pytest.raises(TInvestCountryBlocked):
        guarded_tinvest_call(CONFIG, bank.get_operations, fetch=fetch)
    bank.get_accounts.assert_called_once_with()
    bank.get_operations.assert_not_called()
    assert fetch.call_count == 2


def test_guard_can_change_country_or_be_explicitly_disabled():
    bank = Mock()
    fetch = Mock(return_value=b"KZ")
    guarded_tinvest_call(replace(CONFIG, require_country="KZ"), bank, fetch=fetch)
    fetch.assert_called_once()
    fetch.reset_mock()
    guarded_tinvest_call(replace(CONFIG, require_country=None), bank, fetch=fetch)
    fetch.assert_not_called()
    assert bank.call_count == 2


def test_sheets_check_does_not_use_geo_service(ctx, monkeypatch):
    geo = Mock(side_effect=AssertionError("check не должен проверять страну"))
    monkeypatch.setattr("app.net_check.detect_country", geo)
    ctx.reader_factory = lambda _: FakeSheetsReader(make_books(ctx.contract()))
    assert main(["check"], ctx) == 0
    geo.assert_not_called()
