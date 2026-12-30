from email.message import Message
import gzip
from io import BytesIO
import ssl
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import pytest

from src.services import official_http, openeuler_sync
from src.services.knowledge import KnowledgeImportError

URL = "https://ubuntu.com/security/notices.json"


class Response(BytesIO):
    def __init__(self, data: bytes, url: str = URL, encoding: str = "identity") -> None:
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Encoding": encoding, "Content-Length": str(len(data))}

    def geturl(self) -> str:
        return self.url


@pytest.mark.parametrize("url", [
    "http://ubuntu.com/security/notices.json",
    "https://ubuntu.com.evil.test/security/notices.json",
    "https://ubuntu.com:9443/security/notices.json",
    "https://root:secret@ubuntu.com/security/notices.json",
    "https://raw.githubusercontent.com/untrusted/feed/main/data.json",
])
def test_official_download_rejects_untrusted_url_before_network(url: str) -> None:
    with patch.object(official_http, "build_opener") as opener:
        with pytest.raises(KnowledgeImportError):
            official_http.read_bytes(url)
    opener.assert_not_called()


def test_official_download_bounds_size_and_redirects() -> None:
    response = Response(b"12345", "https://httpd.apache.org/security/json/")
    with patch.object(official_http, "build_opener") as opener:
        opener.return_value.open.return_value = response
        with pytest.raises(KnowledgeImportError, match="大小"):
            official_http.read_bytes(response.geturl(), max_bytes=4)
    with pytest.raises(KnowledgeImportError):
        official_http.OfficialRedirects().redirect_request(
            Mock(), Mock(), 302, "", {}, "https://127.0.0.1/private",
        )


@pytest.mark.parametrize("err", [
    URLError(TimeoutError()), ConnectionResetError(),
    HTTPError(URL, 503, "unavailable", Message(), None),
])
def test_retries_transient_reads_and_decodes_gzip(err: Exception) -> None:
    with patch.object(official_http, "build_opener") as opener, patch("time.sleep"):
        read = opener.return_value.open
        read.side_effect = [err, Response(gzip.compress(b'{"ok":true}'), encoding="gzip")]
        assert official_http.read_json(URL) == {"ok": True}
        assert read.call_count == 2
        assert read.call_args.args[0].get_header("Accept-encoding") == "gzip"


def test_retries_are_bounded_and_never_repeat_certificate_or_permanent_errors() -> None:
    headers = Message()
    headers["Retry-After"] = "600"
    with patch.object(official_http, "build_opener") as opener, patch("time.sleep"):
        read = opener.return_value.open
        for error, count in [
            (TimeoutError(), 3), (URLError(ssl.SSLCertVerificationError()), 1),
            (HTTPError(URL, 403, "denied", Message(), None), 1),
            (HTTPError(URL, 429, "busy", headers, None), 1),
        ]:
            read.reset_mock()
            read.side_effect = error
            with pytest.raises(KnowledgeImportError) as caught:
                official_http.read_bytes(URL)
            assert caught.value.__cause__ is error
            assert read.call_count == count


def test_both_gzip_and_expanded_sizes_are_bounded() -> None:
    with patch.object(official_http, "build_opener") as opener:
        read = opener.return_value.open
        for content, limit in [(b"x" * 512, 64), (b"x", 6)]:
            read.return_value = Response(gzip.compress(content), encoding="gzip")
            with pytest.raises(KnowledgeImportError, match="大小"):
                official_http.read_bytes(URL, max_bytes=limit)
        assert read.call_count == 2


def test_incomplete_reads_cannot_return_truncated_payload() -> None:
    def short() -> Response:
        result = Response(b"{}")
        result.headers["Content-Length"] = "50"
        return result

    with patch.object(official_http, "build_opener") as opener, patch("time.sleep"):
        read = opener.return_value.open
        read.side_effect = [short(), short(), short()]
        with pytest.raises(KnowledgeImportError):
            official_http.read_bytes(URL)
        read.side_effect = [Response(gzip.compress(b"{}")[:-1], encoding="gzip") for _ in range(3)]
        with pytest.raises(KnowledgeImportError):
            official_http.read_bytes(URL)


def test_openeuler_query_retries_without_replaying_other_posts() -> None:
    with patch.object(official_http, "build_opener") as opener, patch("time.sleep"), \
            patch("urllib.request.OpenerDirector.open", side_effect=TimeoutError()):
        read = opener.return_value.open
        read.side_effect = [TimeoutError(), Response(b'{"ok":true}', openeuler_sync.LIST_URL)]
        assert openeuler_sync._request_json(openeuler_sync.LIST_URL, {"pages": {}}) == {"ok": True}
        assert [call.args[0].get_method() for call in read.call_args_list] == ["POST", "POST"]
        with pytest.raises(KnowledgeImportError):
            openeuler_sync._request_json(openeuler_sync.DETAIL_URL, {"other": {}})
        assert read.call_count == 2


def test_expired_budget_prevents_new_work_in_download_threads() -> None:
    with patch.object(official_http, "build_opener") as opener:
        with official_http.download_budget(seconds=0), official_http.download_pool() as pool:
            with pytest.raises(KnowledgeImportError) as caught:
                pool.submit(official_http.read_bytes, URL).result()
            assert isinstance(caught.value.__cause__, TimeoutError)
        opener.assert_not_called()
        opener.return_value.open.return_value = Response(b"ok")
        assert official_http.read_bytes(URL) == b"ok"
