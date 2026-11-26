"""Проверка одного закреплённого сертификата перед добавлением в образ."""

import hashlib
import re
import ssl
import sys
from pathlib import Path

ROOT_SHA256 = (
    "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"  # Пин Root CA  # pragma: allowlist secret
)
_PEM = re.compile(r"\s*-----BEGIN CERTIFICATE-----\n([A-Za-z0-9+/=\n]+)-----END CERTIFICATE-----\s*", re.ASCII)


def prepare_root_ca(source: Path, destination: Path) -> None:
    pem = source.read_text(encoding="ascii")
    if _PEM.fullmatch(pem) is None:
        raise ValueError("Ожидается ровно один PEM-сертификат без дополнительных данных.")
    der = ssl.PEM_cert_to_DER_cert(pem.strip())
    if hashlib.sha256(der).hexdigest() != ROOT_SHA256:
        raise ValueError("SHA-256 DER корневого сертификата не совпадает с эталоном.")
    destination.write_bytes(ssl.DER_cert_to_PEM_cert(der).encode("ascii"))


if __name__ == "__main__":
    prepare_root_ca(Path(sys.argv[1]), Path(sys.argv[2]))
