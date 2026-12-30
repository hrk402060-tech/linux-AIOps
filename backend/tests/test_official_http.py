from email.message import Message
import gzip
from io import BytesIO
import json
import ssl
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from src.services import official_http, openeuler_sync, redhat_sync, service_advisories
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


def test_openeuler_uses_migrated_https_endpoints_without_following_post_redirects() -> None:
    base = "https://www.openeuler.openatom.cn/api-cve/cve-security-notice-server/securitynotice/"
    assert openeuler_sync.LIST_URL == base + "findAll"
    assert openeuler_sync.DETAIL_URL == base + "getBySecurityNoticeNo"
    detail = openeuler_sync.DETAIL_URL + "?securityNoticeNo=E-1"
    with patch.object(official_http, "build_opener") as opener:
        read = opener.return_value.open
        read.side_effect = [Response(b"{}", openeuler_sync.LIST_URL), Response(b"{}", detail)]
        openeuler_sync._request_json(openeuler_sync.LIST_URL, {"pages": {"page": 1}})
        openeuler_sync._request_json(detail)
        listing, item = [call.args[0] for call in read.call_args_list]
        assert listing.get_method() == "POST" and listing.data == b'{"pages": {"page": 1}}'
        assert item.get_method() == "GET" and item.full_url == detail
    for destination in (URL, detail, base + "findAll"):
        with pytest.raises(KnowledgeImportError):
            official_http.OfficialRedirects().redirect_request(listing, BytesIO(), 302, "", Message(), destination)
    with pytest.raises(KnowledgeImportError):
        official_http.OfficialRedirects().redirect_request(item, BytesIO(), 302, "", Message(), URL)
    with pytest.raises(KnowledgeImportError):
        official_http.validate_url(base + "otherAction")
    with pytest.raises(KnowledgeImportError):
        official_http.validate_url("https://www.openeuler.openatom.cn/other")


def test_malformed_destination_is_a_safe_source_error() -> None:
    with pytest.raises(KnowledgeImportError, match="官方 HTTPS 来源"):
        official_http.validate_url("https://ubuntu.com:invalid/security/notices.json")
    with pytest.raises(KnowledgeImportError):
        official_http.validate_url("https://@ubuntu.com/security/notices.json")


def test_approved_read_cannot_return_another_sources_data() -> None:
    detail = openeuler_sync.DETAIL_URL + "?securityNoticeNo=E-1"
    with patch.object(official_http, "build_opener") as opener:
        opener.return_value.open.return_value = Response(b'{"ok":true}', URL)
        with pytest.raises(KnowledgeImportError):
            official_http.read_json(detail)
    with pytest.raises(KnowledgeImportError):
        official_http.OfficialRedirects().redirect_request(
            Request(URL), BytesIO(), 302, "", Message(), detail,
        )


@pytest.mark.parametrize("suffix", ["", "E-1&extra=1", "E-1#other", "E-1&securityNoticeNo=E-2"])
def test_openeuler_enforces_list_method_and_exactly_one_detail_id(suffix: str) -> None:
    with patch.object(official_http, "build_opener") as opener:
        with pytest.raises(KnowledgeImportError):
            official_http.read_json(openeuler_sync.LIST_URL)
        with pytest.raises(KnowledgeImportError):
            official_http.read_json(f"{openeuler_sync.DETAIL_URL}?securityNoticeNo={suffix}")
        opener.assert_not_called()


@pytest.mark.parametrize("url,expected", [
    (redhat_sync.LIST_URL + "?per_page=100", [{"name": "example"}]),
    (redhat_sync.DETAIL_URL + "CVE-2024-12345.json", {"name": "example"}),
])
def test_redhat_accepts_only_one_optional_json_string_envelope(url: str, expected: object) -> None:
    raw = json.dumps(expected)
    wrapped = json.dumps(raw)
    with patch.object(official_http, "build_opener") as opener:
        read = opener.return_value.open
        for content in (raw, wrapped):
            read.return_value = Response(content.encode(), url)
            assert official_http.read_json(url) == expected
        for content, origin in ((json.dumps(wrapped), url), (wrapped, URL), ('"invalid"', url)):
            read.return_value = Response(content.encode(), origin)
            with pytest.raises(KnowledgeImportError):
                official_http.read_json(origin)


@pytest.mark.parametrize("raw,contents", [
    (service_advisories.NGINX_URL,
     "https://api.github.com/repos/nginx/nginx.org/contents/xml/en/security_advisories.xml?ref=master"),
    (service_advisories.cve_record_url("CVE-2024-27316"),
     "https://api.github.com/repos/CVEProject/cvelistV5/contents/cves/2024/27xxx/CVE-2024-27316.json?ref=main"),
])
def test_public_repository_timeout_uses_same_pinned_file_in_budget(raw: str, contents: str) -> None:
    with patch.object(official_http, "build_opener") as opener, patch("time.sleep"):
        read = opener.return_value.open
        read.side_effect = [URLError(TimeoutError()), Response(b"ok", contents)]
        assert official_http.read_bytes(raw) == b"ok"
        assert [call.args[0].full_url for call in read.call_args_list] == [raw, contents]
        assert read.call_args.args[0].get_header("Accept") == "application/vnd.github.raw+json"
        assert read.call_args_list[0].kwargs["timeout"] <= 4
        with pytest.raises(KnowledgeImportError):
            official_http.validate_url(contents.replace("ref=", "ref=untrusted"))
        with pytest.raises(KnowledgeImportError):
            official_http.validate_url(contents.replace("/contents/", "/contents/../"))


@pytest.mark.parametrize("error", [
    HTTPError(service_advisories.NGINX_URL, 403, "denied", Message(), None),
    URLError(ssl.SSLCertVerificationError()),
])
def test_repository_permissions_and_tls_errors_never_switch_host(error: Exception) -> None:
    with patch.object(official_http, "build_opener") as opener:
        read = opener.return_value.open
        read.side_effect = error
        with pytest.raises(KnowledgeImportError):
            official_http.read_bytes(service_advisories.NGINX_URL)
        assert read.call_count == 1
