"""
Tests verifying that SDK_HEADERS is not mutated by concurrent or
sequential calls, preventing cross-tenant credential leakage.
"""
import datetime
from unittest import mock

from cms_bluebutton import AuthorizationToken, BlueButton
from cms_bluebutton.constants import SDK_HEADERS


MOCK_BB_CONFIG_TENANT_A = {
    "environment": "SANDBOX",
    "client_id": "tenant_a_client_id",
    "client_secret": "tenant_a_client_secret",
    "callback_url": "https://tenant-a.example.com/callback",
    "version": "2",
}

MOCK_BB_CONFIG_TENANT_B = {
    "environment": "PRODUCTION",
    "client_id": "tenant_b_client_id",
    "client_secret": "tenant_b_client_secret",
    "callback_url": "https://tenant-b.example.com/callback",
    "version": "2",
}

EXPECTED_SDK_HEADER_KEYS = {"X-BLUEBUTTON-SDK", "X-BLUEBUTTON-SDK-VERSION"}


class MockResponse:
    def __init__(self, json_data, status_code):
        self.json_data = json_data
        self.status_code = status_code

    def json(self):
        return self.json_data


class MockSession:
    def __init__(self, json_data, status_code):
        self.response = MockResponse(json_data, status_code)

    def mount(self, *args, **kwargs):
        return

    def get(self, *args, **kwargs):
        return self.response


class MockResponseWithRaiseForStatus:
    def __init__(self, json_data, status_code):
        self.json_data = json_data
        self.status_code = status_code

    def json(self):
        return self.json_data

    def raise_for_status(self):
        pass


def mock_session_factory(*args, **kwargs):
    return MockSession({"resourceType": "Patient", "id": "-20140000010000"}, 200)


def mock_token_post(*args, **kwargs):
    return MockResponseWithRaiseForStatus({
        "access_token": "refreshed_token",
        "refresh_token": "new_refresh_token",
        "expires_in": 36000,
        "patient": "-20140000010000",
    }, 200)


def _make_auth_token(access_token="fake_token", expired=False):
    offset = -36000 if expired else 36000
    return AuthorizationToken({
        "access_token": access_token,
        "refresh_token": "fake_refresh_token",
        "expires_at": (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(seconds=offset)
        ),
        "patient": "-20140000010000",
    })


def _make_config(access_token="fake_token", expired=False):
    return {
        "params": {},
        "auth_token": _make_auth_token(access_token, expired),
    }


class TestSDKHeadersIsolation:
    """SDK_HEADERS must never be mutated by fhir_request or auth calls."""

    def test_fhir_request_does_not_mutate_sdk_headers(self):
        """After a FHIR request, SDK_HEADERS must not contain Authorization."""
        original_keys = set(SDK_HEADERS.keys())
        assert original_keys == EXPECTED_SDK_HEADER_KEYS

        with mock.patch("requests.Session", side_effect=mock_session_factory):
            bb = BlueButton(config=MOCK_BB_CONFIG_TENANT_A)
            config = _make_config(access_token="tenant_a_bearer")
            bb.get_patient_data(config)

        assert set(SDK_HEADERS.keys()) == EXPECTED_SDK_HEADER_KEYS
        assert "Authorization" not in SDK_HEADERS

    def test_auth_post_does_not_mutate_sdk_headers(self):
        """After a token refresh, SDK_HEADERS must not contain content-type."""
        original_keys = set(SDK_HEADERS.keys())
        assert original_keys == EXPECTED_SDK_HEADER_KEYS

        with mock.patch("requests.post", side_effect=mock_token_post):
            with mock.patch(
                "requests.Session", side_effect=mock_session_factory
            ):
                bb = BlueButton(config=MOCK_BB_CONFIG_TENANT_A)
                config = _make_config(expired=True)
                bb.get_patient_data(config)

        assert set(SDK_HEADERS.keys()) == EXPECTED_SDK_HEADER_KEYS
        assert "content-type" not in SDK_HEADERS

    def test_sequential_tenants_do_not_leak_headers(self):
        """
        Two sequential tenants must not see each other's Authorization
        header in SDK_HEADERS.
        """
        captured_headers = []

        def capturing_session_factory(*args, **kwargs):
            session = MockSession(
                {"resourceType": "Patient", "id": "-20140000010000"}, 200
            )
            original_get = session.get

            def capturing_get(*a, **kw):
                captured_headers.append(dict(kw.get("headers", {})))
                return original_get(*a, **kw)

            session.get = capturing_get
            return session

        with mock.patch(
            "requests.Session", side_effect=capturing_session_factory
        ):
            # Tenant A
            bb_a = BlueButton(config=MOCK_BB_CONFIG_TENANT_A)
            config_a = _make_config(access_token="token_A")
            bb_a.get_patient_data(config_a)

            # Tenant B
            bb_b = BlueButton(config=MOCK_BB_CONFIG_TENANT_B)
            config_b = _make_config(access_token="token_B")
            bb_b.get_patient_data(config_b)

        # Verify each request carried only its own token
        assert len(captured_headers) == 2
        assert captured_headers[0]["Authorization"] == "Bearer token_A"
        assert captured_headers[1]["Authorization"] == "Bearer token_B"

        # SDK_HEADERS must remain clean
        assert "Authorization" not in SDK_HEADERS

    def test_concurrent_simulation_no_header_contamination(self):
        """
        Simulate interleaved header construction for two tenants.
        Even if we manually interleave the code paths, the global
        SDK_HEADERS must remain uncontaminated.
        """
        from cms_bluebutton.fhir_request import fhir_request
        from cms_bluebutton.constants import SDK_HEADERS as headers_ref

        bb_a = BlueButton(config=MOCK_BB_CONFIG_TENANT_A)
        bb_b = BlueButton(config=MOCK_BB_CONFIG_TENANT_B)

        config_a = _make_config(access_token="token_TENANT_A")
        config_a["url"] = "fhir/Patient/"
        config_b = _make_config(access_token="token_TENANT_B")
        config_b["url"] = "fhir/Patient/"

        with mock.patch("requests.Session", side_effect=mock_session_factory):
            fhir_request(bb_a, config_a)

        # After Tenant A's request, global must be clean
        assert "Authorization" not in headers_ref

        with mock.patch("requests.Session", side_effect=mock_session_factory):
            fhir_request(bb_b, config_b)

        # After Tenant B's request, global must still be clean
        assert "Authorization" not in headers_ref
