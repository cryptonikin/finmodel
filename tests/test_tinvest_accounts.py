import socket
from unittest.mock import Mock

import pytest
import requests

from app.__main__ import main
from app.settings import REPO_ROOT, Settings, SettingsError
from app.tinvest_accounts import AccountsClient, run_tinvest_accounts

# Выдуманные значения; ни один тест не читает файлы секретов владельца.
FAKE_AUTH = "unit-test-auth-value"
FAKE_ACCOUNT = "987654321001"
TEST_IP = "192.0.2.20"
PRIVATE_TEXT = "данные из ответа, которые нельзя печатать"
SENSITIVE_ERROR = f"{FAKE_AUTH} {FAKE_ACCOUNT} {TEST_IP} {PRIVATE_TEXT}"


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    def unexpected(*_args, **_kwargs):
        pytest.fail("В тесте недопустимы сеть, рабочая БД, таблицы или настройка файловых логов")

    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(socket.socket, "connect_ex", unexpected)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    monkeypatch.setattr(requests.sessions.Session, "send", unexpected)
    monkeypatch.setattr("app.__main__.Database", unexpected)
    monkeypatch.setattr("app.__main__.setup_logging", unexpected)
    monkeypatch.setattr("app.context.GoogleSheetsReader", unexpected)
    monkeypatch.setenv("FINMODEL_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("FINMODEL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FINMODEL_CONFIG_DIR", str(REPO_ROOT / "config"))
    monkeypatch.setenv("FINMODEL_LOG_FORMAT", "text")


@pytest.fixture
def client():
    return Mock(spec=AccountsClient)


@pytest.fixture
def ru(monkeypatch):
    fetch = Mock(return_value=b"RU\n")
    monkeypatch.setattr("app.net_check.fetch_country", fetch)
    return fetch


@pytest.fixture
def secret_file(tmp_path):
    directory = tmp_path / "secrets"
    directory.mkdir()
    return directory / "tinvest_token"


def assert_no_leak(captured, caplog):
    for value in (FAKE_AUTH, FAKE_ACCOUNT, TEST_IP, PRIVATE_TEXT):
        assert value not in captured.out + captured.err + caplog.text
    assert not caplog.records


def test_cli_without_transport_does_not_use_settings_secret_or_geo(monkeypatch, capsys, caplog):
    not_called = Mock(side_effect=AssertionError("транспорт ещё не подключён"))
    monkeypatch.setattr(Settings, "from_env", not_called)
    monkeypatch.setattr(Settings, "read_secret", not_called)
    monkeypatch.setattr("app.net_check.fetch_country", not_called)

    assert main(["tinvest-accounts"]) == 2
    captured = capsys.readouterr()
    assert not captured.out and "требуются проверенные SDK и CA" in captured.err
    not_called.assert_not_called()
    assert_no_leak(captured, caplog)


def test_cli_checks_ru_before_rpc_and_prints_only_masks(client, ru, secret_file, capsys, caplog):
    secret_file.write_text(FAKE_AUTH + "\n", encoding="utf-8")

    def get_accounts(*, token, timeout_seconds):
        ru.assert_called_once()
        assert ru.call_args.args[1] == 10
        assert token == FAKE_AUTH and timeout_seconds == 10.0
        return [FAKE_ACCOUNT, "2468", PRIVATE_TEXT + "\n9876", "１２３４５６"]

    client.get_accounts.side_effect = get_accounts
    assert main(["tinvest-accounts"], accounts_client=client) == 0
    client.get_accounts.assert_called_once()
    captured = capsys.readouterr()
    assert captured.out == "…1001\n…\n…\n…\n" and not captured.err
    assert_no_leak(captured, caplog)
    assert not (secret_file.parent.parent / "data").exists()


@pytest.mark.parametrize(("responses", "count"), [
    ([b"KZ"], 1),
    ([TEST_IP.encode(), b"not a country"], 2),
    ([requests.Timeout(SENSITIVE_ERROR), TimeoutError(SENSITIVE_ERROR)], 2),
])
def test_non_ru_or_unknown_country_blocks_secret_and_rpc(client, monkeypatch, capsys, caplog, responses, count):
    fetch = Mock(side_effect=responses)
    read_secret = Mock()
    monkeypatch.setattr("app.net_check.fetch_country", fetch)
    monkeypatch.setattr(Settings, "read_secret", read_secret)

    assert main(["tinvest-accounts"], accounts_client=client) == 2
    captured = capsys.readouterr()
    assert not captured.out and "включите VPN с IP России и повторите" in captured.err
    assert fetch.call_count == count
    assert all(call.args[1] == 10 for call in fetch.call_args_list)
    read_secret.assert_not_called()
    client.get_accounts.assert_not_called()
    assert_no_leak(captured, caplog)


@pytest.mark.parametrize("country", ['""', "KZ"])
def test_cannot_bypass_ru_with_local_config(client, tmp_path, monkeypatch, capsys, country):
    config = (REPO_ROOT / "config/net_check.yaml").read_text(encoding="utf-8")
    assert "require_country: RU" in config
    (tmp_path / "net_check.yaml").write_text(config.replace("require_country: RU", f"require_country: {country}"),
                                            encoding="utf-8")
    read_secret = Mock()
    monkeypatch.setattr(Settings, "read_secret", read_secret)
    settings = Settings(config_dir=tmp_path, secrets_dir=tmp_path)

    assert run_tinvest_accounts(settings=settings, client=client) == 2
    assert "должна быть RU" in capsys.readouterr().err
    client.get_accounts.assert_not_called()
    read_secret.assert_not_called()


def test_bad_config_does_not_echo_value_or_start_rpc(client, tmp_path, capsys, caplog):
    (tmp_path / "net_check.yaml").write_text(SENSITIVE_ERROR, encoding="utf-8")
    settings = Settings(config_dir=tmp_path, secrets_dir=tmp_path)

    assert run_tinvest_accounts(settings=settings, client=client) == 2
    captured = capsys.readouterr()
    assert not captured.out and "Ошибка настроек" in captured.err
    client.get_accounts.assert_not_called()
    assert_no_leak(captured, caplog)


@pytest.mark.parametrize("content", [None, "", " \n", FAKE_AUTH + "\nsecond line", b"\xff"])
def test_invalid_secret_blocks_rpc(client, ru, secret_file, capsys, caplog, content):
    if isinstance(content, str):
        secret_file.write_text(content, encoding="utf-8")
    elif isinstance(content, bytes):
        secret_file.write_bytes(content)

    assert main(["tinvest-accounts"], accounts_client=client) == 2
    ru.assert_called_once()
    captured = capsys.readouterr()
    assert not captured.out and "Секрет Docker tinvest_token" in captured.err
    client.get_accounts.assert_not_called()
    assert_no_leak(captured, caplog)


@pytest.mark.parametrize("error", [SettingsError(SENSITIVE_ERROR), PermissionError(SENSITIVE_ERROR)])
def test_secret_read_error_is_not_echoed(client, ru, monkeypatch, capsys, caplog, error):
    read_secret = Mock(side_effect=error)
    monkeypatch.setattr(Settings, "read_secret", read_secret)

    assert main(["tinvest-accounts"], accounts_client=client) == 2
    read_secret.assert_called_once_with("tinvest_token")
    ru.assert_called_once()
    client.get_accounts.assert_not_called()
    assert_no_leak(capsys.readouterr(), caplog)


@pytest.mark.parametrize(("error", "message"), [
    (TimeoutError(SENSITIVE_ERROR), "Превышен таймаут GetAccounts."),
    (RuntimeError(SENSITIVE_ERROR), "Не удалось получить список счетов Т-Инвестиций."),
])
def test_rpc_errors_safe_no_retry(client, ru, secret_file, capsys, caplog, error, message):
    secret_file.write_text(FAKE_AUTH, encoding="utf-8")
    client.get_accounts.side_effect = error

    assert main(["tinvest-accounts"], accounts_client=client) == 1
    client.get_accounts.assert_called_once_with(token=FAKE_AUTH, timeout_seconds=10.0)
    ru.assert_called_once()
    captured = capsys.readouterr()
    assert not captured.out and captured.err == message + "\n"
    assert_no_leak(captured, caplog)


@pytest.mark.parametrize("invalid_reply", [SENSITIVE_ERROR, [FAKE_ACCOUNT, None]])
def test_malformed_rpc_response_has_no_partial_output(client, ru, secret_file, capsys, caplog, invalid_reply):
    secret_file.write_text(FAKE_AUTH, encoding="utf-8")
    client.get_accounts.return_value = invalid_reply

    assert main(["tinvest-accounts"], accounts_client=client) == 1
    ru.assert_called_once()
    captured = capsys.readouterr()
    assert not captured.out and "Не удалось получить список счетов" in captured.err
    assert_no_leak(captured, caplog)


def test_empty_list_after_geo_fallback(client, ru, secret_file, capsys):
    secret_file.write_text(FAKE_AUTH, encoding="utf-8")
    ru.side_effect = [TimeoutError(TEST_IP), b"RU"]
    client.get_accounts.return_value = []

    assert main(["tinvest-accounts"], accounts_client=client) == 0
    assert ru.call_count == 2
    client.get_accounts.assert_called_once()
    captured = capsys.readouterr()
    assert captured.out == "Счета не найдены.\n" and not captured.err
