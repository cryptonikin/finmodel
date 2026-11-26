import traceback
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, call, sentinel

import pytest

from app.__main__ import main
from app.settings import REPO_ROOT, Settings
from app.tinvest_grpc import GrpcAccountsClient

FAKE_AUTH = "fake-grpc-auth"
FAKE_ACCOUNT = "652817340019"
FAKE_BUNDLE = b"fake TLS bundle, not a real CA"
BUNDLE_SHA256 = sha256(FAKE_BUNDLE).hexdigest()
SENSITIVE_TEXT = f"{FAKE_AUTH} {FAKE_ACCOUNT} 192.0.2.30 response details"


class FakeRpcError(Exception):
    def __init__(self, status):
        super().__init__(SENSITIVE_TEXT)
        self.status = status

    def code(self):
        return self.status


@pytest.fixture
def grpc_call():
    fake = Mock()
    fake.grpc.RpcError = FakeRpcError
    fake.grpc.StatusCode.DEADLINE_EXCEEDED = sentinel.deadline_exceeded
    fake.grpc.ssl_channel_credentials.return_value = sentinel.credentials
    fake.grpc.secure_channel.return_value = fake.channel
    fake.users_stub.return_value = fake.stub
    fake.accounts_request.return_value = sentinel.request
    fake.stub.GetAccounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id=FAKE_ACCOUNT)])
    return fake


def client(fake, *, roots=FAKE_BUNDLE, expected_sha256=BUNDLE_SHA256):
    return GrpcAccountsClient(
        grpc=fake.grpc, users_stub=fake.users_stub, accounts_request=fake.accounts_request,
        system_roots_pem=roots, expected_bundle_sha256=expected_sha256,
    )


def test_secure_rpc_uses_exact_bundle_fixed_target_deadline_and_closes(grpc_call, capsys, caplog):
    assert client(grpc_call).get_accounts(token=FAKE_AUTH, timeout_seconds=10.0) == (FAKE_ACCOUNT,)
    assert grpc_call.mock_calls == [
        call.grpc.ssl_channel_credentials(root_certificates=FAKE_BUNDLE),
        call.grpc.secure_channel(
            "invest-public-api.tbank.ru:443", sentinel.credentials,
            options=(("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0)),
        ),
        call.users_stub(grpc_call.channel),
        call.accounts_request(),
        call.stub.GetAccounts(
            sentinel.request, metadata=(("authorization", f"Bearer {FAKE_AUTH}"),),
            timeout=10.0, wait_for_ready=False,
        ),
        call.channel.close(),
    ]
    assert capsys.readouterr() == ("", "")
    assert not caplog.records


@pytest.mark.parametrize(("roots", "pin"), [
    (b"", sha256(b"").hexdigest()), (b"unapproved bundle", BUNDLE_SHA256), (FAKE_BUNDLE, ""),
    (bytearray(FAKE_BUNDLE), BUNDLE_SHA256),
])
def test_unverified_bundle_blocks_all_grpc_work(grpc_call, roots, pin):
    with pytest.raises(ValueError, match="TLS-бандл"):
        client(grpc_call, roots=roots, expected_sha256=pin)
    assert not grpc_call.mock_calls


@pytest.mark.parametrize("deadline", [0, -1, float("inf"), float("nan")])
def test_invalid_deadline_does_not_open_channel(grpc_call, deadline):
    with pytest.raises(ValueError, match="дедлайн"):
        client(grpc_call).get_accounts(token=FAKE_AUTH, timeout_seconds=deadline)
    assert not grpc_call.mock_calls


@pytest.mark.parametrize("invalid_token", ["", "bad value", "bad\nvalue", "не ASCII", "\x00"])
def test_invalid_metadata_does_not_open_channel(grpc_call, invalid_token):
    with pytest.raises(ValueError, match="формат секрета"):
        client(grpc_call).get_accounts(token=invalid_token, timeout_seconds=10.0)
    assert not grpc_call.mock_calls


@pytest.mark.parametrize("status", [sentinel.deadline_exceeded, sentinel.unavailable, sentinel.unauthenticated])
def test_rpc_failure_closes_without_retry_or_leaking_raw_error(grpc_call, capsys, caplog, status):
    grpc_call.stub.GetAccounts.side_effect = FakeRpcError(status)
    expected_error = TimeoutError if status == sentinel.deadline_exceeded else RuntimeError
    with pytest.raises(expected_error) as caught:
        client(grpc_call).get_accounts(token=FAKE_AUTH, timeout_seconds=10.0)
    grpc_call.stub.GetAccounts.assert_called_once()
    grpc_call.channel.close.assert_called_once_with()
    assert caught.value.__context__ is None
    assert SENSITIVE_TEXT not in "".join(traceback.format_exception(caught.value))
    assert capsys.readouterr() == ("", "")
    assert not caplog.records


@pytest.mark.parametrize("failure_point", ["users_stub", "accounts_request", "response"])
def test_channel_closes_on_stub_request_or_response_error(grpc_call, failure_point):
    if failure_point == "response":
        grpc_call.stub.GetAccounts.return_value = object()
    else:
        getattr(grpc_call, failure_point).side_effect = ValueError(SENSITIVE_TEXT)
    with pytest.raises(RuntimeError, match=r"^Не удалось выполнить GetAccounts\.$"):
        client(grpc_call).get_accounts(token=FAKE_AUTH, timeout_seconds=10.0)
    grpc_call.channel.close.assert_called_once_with()


def test_rejected_tls_credentials_do_not_fall_back(grpc_call):
    grpc_call.grpc.ssl_channel_credentials.side_effect = ValueError(SENSITIVE_TEXT)
    with pytest.raises(RuntimeError, match=r"^Не удалось выполнить GetAccounts\.$"):
        client(grpc_call).get_accounts(token=FAKE_AUTH, timeout_seconds=10.0)
    assert grpc_call.mock_calls == [call.grpc.ssl_channel_credentials(root_certificates=FAKE_BUNDLE)]


@pytest.mark.parametrize("deadline_exceeded", [False, True])
def test_cli_with_fake_grpc_masks_id_or_deadline(grpc_call, monkeypatch, tmp_path, capsys, caplog, deadline_exceeded):
    geo = Mock(return_value=b"RU")
    read_secret = Mock(return_value=FAKE_AUTH)
    monkeypatch.setattr("app.net_check.fetch_country", geo)
    monkeypatch.setattr(Settings, "read_secret", read_secret)
    monkeypatch.setenv("FINMODEL_CONFIG_DIR", str(REPO_ROOT / "config"))
    monkeypatch.setenv("FINMODEL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FINMODEL_SECRETS_DIR", str(tmp_path / "secrets"))
    if deadline_exceeded:
        grpc_call.stub.GetAccounts.side_effect = FakeRpcError(sentinel.deadline_exceeded)

    assert main(["tinvest-accounts"], accounts_client=client(grpc_call)) == int(deadline_exceeded)
    assert capsys.readouterr() == (("", "Превышен таймаут GetAccounts.\n") if deadline_exceeded else ("…0019\n", ""))
    geo.assert_called_once()
    read_secret.assert_called_once_with("tinvest_token")
    grpc_call.stub.GetAccounts.assert_called_once()
    assert grpc_call.stub.GetAccounts.call_args.kwargs["timeout"] == 10.0
    assert not (tmp_path / "data").exists()
    assert not caplog.records
