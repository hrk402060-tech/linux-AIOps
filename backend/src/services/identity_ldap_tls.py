import ssl

from ldap3 import Connection, Tls


class DirectoryTls(Tls):
    """Use the same TLS identity check for LDAPS and the StartTLS upgrade."""

    def __init__(self) -> None:
        super().__init__(validate=ssl.CERT_REQUIRED, version=ssl.PROTOCOL_TLS_CLIENT)

    def wrap_socket(self, connection: Connection, do_handshake: bool = False) -> None:
        # ldap3 2.9.1 falls back to a DNS-only matcher on Python 3.12.
        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        connection.socket = context.wrap_socket(
            connection.socket, server_hostname=connection.server.host,
            do_handshake_on_connect=do_handshake,
        )
