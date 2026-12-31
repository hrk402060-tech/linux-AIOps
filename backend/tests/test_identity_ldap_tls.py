"""Exercise the configured LDAP handshake with temporary, local-only TLS peers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
import socket
import ssl
from types import SimpleNamespace
from typing import Any

import ldap3
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from src.services import identity_ldap


@pytest.fixture
def peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ssl.SSLContext:
    now = datetime.now(timezone.utc)
    root = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Ephemeral LDAP test root")])
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(root.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
          .not_valid_after(now + timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(root.public_key()), critical=False)
          .sign(root, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "unused")]))
            .issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(minutes=30))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root.public_key()), critical=False)
            .add_extension(x509.SubjectAlternativeName([
                x509.IPAddress(ip_address("127.0.0.1")), x509.IPAddress(ip_address("::1")),
                x509.DNSName("directory.example.test"), x509.DNSName("192.0.2.10"),
            ]), critical=False)
            .sign(root, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    trust = tmp_path / "trust.pem"
    trust.write_bytes(ca.public_bytes(pem))
    monkeypatch.setenv("SSL_CERT_FILE", str(trust))
    chain = tmp_path / "server.pem"
    chain.write_bytes(leaf.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    return context


def _respond(peer: ssl.SSLContext, sock: socket.socket) -> str:
    try:
        with peer.wrap_socket(sock, server_side=True) as secured:
            return secured.version() or ""
    except ssl.SSLError:
        return "peer-rejected"


@pytest.mark.parametrize("scheme", ["ldaps", "ldap"])
@pytest.mark.parametrize(("host", "trusted", "accepted"), [
    ("127.0.0.1", True, True), ("[::1]", True, True), ("directory.example.test", True, True),
    ("127.0.0.2", True, False), ("192.0.2.10", True, False), ("other.example.test", True, False),
    ("127.0.0.1", False, False),
])
def test_ldap_tls_checks_exact_server_identity(
    peer: ssl.SSLContext, monkeypatch: pytest.MonkeyPatch, host: str, scheme: str, trusted: bool, accepted: bool,
) -> None:
    def capture(server: ldap3.Server, **kwargs: Any) -> ldap3.Server:
        assert server.ssl is (scheme == "ldaps")
        assert kwargs["auto_bind"] == (ldap3.AUTO_BIND_NO_TLS if server.ssl else ldap3.AUTO_BIND_TLS_BEFORE_BIND)
        return server

    monkeypatch.setattr(ldap3, "Connection", capture)
    if not trusted:
        monkeypatch.delenv("SSL_CERT_FILE")
    config = {"server_url": f"{scheme}://{host}", "timeout_seconds": 4}
    server = identity_ldap._connect(config, "", "")
    left, right = socket.socketpair()
    left.settimeout(4)
    right.settimeout(4)
    with left, right, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_respond, peer, right)
        connection = SimpleNamespace(server=server, socket=left)
        if accepted:
            server.tls.wrap_socket(connection, do_handshake=True)
            with connection.socket as secure:
                assert secure.context.check_hostname
                assert secure.context.verify_mode == ssl.CERT_REQUIRED
                assert secure.version() == future.result(timeout=5)
        else:
            with pytest.raises(ssl.SSLCertVerificationError):
                server.tls.wrap_socket(connection, do_handshake=True)
            assert future.result(timeout=5) == "peer-rejected"
