"""Проверка CA и локальный TLS без SDK, секретов и внешних адресов."""

import hashlib
import shutil
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from certs.prepare_root_ca import prepare_root_ca

CERTS = Path(__file__).resolve().parents[1] / "certs"
ROOT = CERTS / "Russian_Trusted_Root_CA.cer"
REVIEW_TIME = str(int(datetime(2026, 11, 26, 20, tzinfo=UTC).timestamp()))

CA_FILES = [
    (
        ROOT,
        "D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31",  # Эталон DER  # pragma: allowlist secret
        "Mar  1 21:04:15 2022 GMT", "Feb 27 21:04:15 2032 GMT",
    ),
    (
        CERTS / "Russian_Trusted_Sub_CA.cer",
        "BBBDE2103E790B999EC62BD03CF625A5A2E7C316E10AFE6A490EEDEAD8B3FD9B",  # Эталон DER  # pragma: allowlist secret
        "Mar  2 11:25:19 2022 GMT", "Mar  6 11:25:19 2027 GMT",
    ),
    (
        CERTS / "Russian_Trusted_Sub_CA_2024.cer",
        "2155785036C900DBB5F1BB2A1569C80C55595BD6BF94867A29BBDDBC7D88A3F2",  # Эталон DER  # pragma: allowlist secret
        "Jul 15 12:50:41 2024 GMT", "Jul 19 12:50:41 2029 GMT",
    ),
]


def _openssl(*args: str) -> str:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("Для проверки требуются инструменты OpenSSL")
    result = subprocess.run([openssl, *args], capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize(
    ("cert", "fingerprint", "not_before", "not_after"), CA_FILES, ids=[row[0].stem for row in CA_FILES],
)
def test_ministry_ca(cert, fingerprint, not_before, not_after):
    pem = cert.read_text(encoding="ascii")
    assert pem.count("-----BEGIN CERTIFICATE-----") == pem.count("-----END CERTIFICATE-----") == 1
    assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper() == fingerprint
    fields = _openssl("x509", "-in", str(cert), "-noout", "-subject", "-issuer", "-dates", "-nameopt", "RFC2253")
    assert "issuer=CN=Russian Trusted Root CA,O=The Ministry of Digital Development and Communications,C=RU" in fields
    assert f"notBefore={not_before}\nnotAfter={not_after}\n" in fields
    extensions = _openssl("x509", "-in", str(cert), "-noout", "-ext", "basicConstraints,keyUsage")
    assert "CA:TRUE" in extensions and "Certificate Sign" in extensions
    assert _openssl("verify", "-trusted", str(ROOT), "-check_ss_sig", "-x509_strict",
                    "-attime", REVIEW_TIME, str(cert)).strip() == f"{cert}: OK"


def test_prepare_root_build_accepts_crlf(tmp_path):
    source = tmp_path / "root.cer"
    source.write_bytes(ROOT.read_text(encoding="ascii").replace("\n", "\r\n").encode("ascii"))
    destination = tmp_path / "root.crt"
    prepare_root_ca(source, destination)
    assert destination.read_bytes() == ssl.DER_cert_to_PEM_cert(
        ssl.PEM_cert_to_DER_cert(ROOT.read_text(encoding="ascii")),
    ).encode("ascii")


@pytest.mark.parametrize("case", ["substitution", "appended_ca", "corrupted"])
def test_prepare_root_build_fails_before_install(tmp_path, case):
    source = tmp_path / "root.cer"
    destination = tmp_path / "root.crt"
    root = ROOT.read_text(encoding="ascii")
    sub = CA_FILES[1][0].read_text(encoding="ascii")
    cases = {
        "substitution": (sub, "SHA-256 DER"),
        "appended_ca": (root + sub, "ровно один"),
        "corrupted": (root.replace("MIIFwj", "MIIFwi", 1), "SHA-256 DER"),
    }
    pem, error = cases[case]
    source.write_text(pem, encoding="ascii")
    with pytest.raises(ValueError, match=error):
        prepare_root_ca(source, destination)
    assert not destination.exists()


@pytest.fixture(scope="module")
def local_chain(tmp_path_factory):
    directory = tmp_path_factory.mktemp("tls-local")
    root = directory / "root.crt"
    root_key = directory / "root.key"
    sub = directory / "sub.crt"
    sub_key = directory / "sub.key"
    leaf = directory / "localhost.crt"
    leaf_key = directory / "localhost.key"
    request = directory / "request.csr"
    extensions = directory / "extensions.cnf"
    chain = directory / "chain.pem"
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-noenc", "-subj", "/CN=Finmodel Test Root",
             "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             "-days", "1", "-keyout", str(root_key), "-out", str(root))
    for cn, parent, parent_key, cert, key, ext in [
        ("Finmodel Test Sub", root, root_key, sub, sub_key,
         "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n"),
        ("localhost", sub, sub_key, leaf, leaf_key,
         "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
         "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"),
    ]:
        _openssl("req", "-new", "-newkey", "rsa:2048", "-noenc", "-subj", f"/CN={cn}",
                 "-keyout", str(key), "-out", str(request))
        extensions.write_text(ext, encoding="ascii")
        _openssl("x509", "-req", "-in", str(request), "-CA", str(parent), "-CAkey", str(parent_key),
                 "-days", "1", "-extfile", str(extensions), "-out", str(cert))
    chain.write_bytes(leaf.read_bytes() + sub.read_bytes())
    return root, chain, leaf, leaf_key


@pytest.mark.parametrize("case", ["trusted", "untrusted_root", "wrong_hostname", "missing_intermediate"])
def test_loopback_tls(local_chain, case):
    root, chain, leaf, leaf_key = local_chain
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(leaf if case == "missing_intermediate" else chain, leaf_key)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cafile=ROOT if case == "untrusted_root" else root)
    hostname = "wrong.invalid" if case == "wrong_hostname" else "localhost"

    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as executor:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)

        def respond():
            sock, _ = listener.accept()
            with sock:
                sock.settimeout(5)
                try:
                    with server.wrap_socket(sock, server_side=True) as tls:
                        tls.sendall(b"ok")
                except ssl.SSLError:
                    if case == "trusted":
                        raise

        response = executor.submit(respond)
        with socket.create_connection(listener.getsockname(), timeout=5) as sock:
            if case == "trusted":
                with client.wrap_socket(sock, server_hostname=hostname) as tls:
                    assert tls.recv(2) == b"ok"
            else:
                with pytest.raises(ssl.SSLCertVerificationError) as error:
                    client.wrap_socket(sock, server_hostname=hostname)
                # OpenSSL: 62 — имя узла, 20 — локальный издатель цепочки не найден.
                assert error.value.verify_code == (62 if case == "wrong_hostname" else 20)
        response.result(timeout=5)
