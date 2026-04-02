import datetime
import threading
import unittest
from unittest import mock

from cms_bluebutton import AuthorizationToken, BlueButton
from cms_bluebutton.constants import SDK_HEADERS


MOCK_BB_CONFIG = {
    "environment": "SANDBOX",
    "client_id": "fake_client_id",
    "client_secret": "fake_client_secret",
    "callback_url": "https://www.fake-sandbox.com/your/callback/here",
    "version": "2",
}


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


def success_fhir_patient_request_mock(*args, **kwargs):
    return MockSession({"resourceType": "Patient", "id": "-20140000010000"}, 200)


def generate_mock_auth_token(access_token="fake_access_token"):
    return AuthorizationToken(
        {
            "access_token": access_token,
            "refresh_token": "fake_refresh_token",
            "expires_at": datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(seconds=36000),
            "patient": "-20140000010000",
        }
    )


class TestSDKHeadersIsolation(unittest.TestCase):
    """Tests that SDK_HEADERS is not mutated by FHIR requests or auth posts."""

    def test_sdk_headers_not_mutated_after_fhir_request(self):
        """Verify that SDK_HEADERS does not contain Authorization after a FHIR request."""
        original_keys = set(SDK_HEADERS.keys())

        with mock.patch("requests.Session", side_effect=success_fhir_patient_request_mock):
            bb = BlueButton(config=MOCK_BB_CONFIG)
            config = {
                "params": {},
                "auth_token": generate_mock_auth_token("token_should_not_leak"),
            }
            bb.get_patient_data(config)

        self.assertEqual(set(SDK_HEADERS.keys()), original_keys)
        self.assertNotIn("Authorization", SDK_HEADERS)

    def test_sdk_headers_not_mutated_after_multiple_requests(self):
        """Verify SDK_HEADERS stays clean after multiple sequential requests with different tokens."""
        original_headers = SDK_HEADERS.copy()

        with mock.patch("requests.Session", side_effect=success_fhir_patient_request_mock):
            bb = BlueButton(config=MOCK_BB_CONFIG)

            for i in range(5):
                config = {
                    "params": {},
                    "auth_token": generate_mock_auth_token(f"token_{i}"),
                }
                bb.get_patient_data(config)

        self.assertEqual(SDK_HEADERS, original_headers)

    @mock.patch("requests.Session", side_effect=success_fhir_patient_request_mock)
    def test_concurrent_requests_do_not_leak_tokens(self, mock_session):
        """Verify that concurrent FHIR requests for different tenants
        do not pollute the global SDK_HEADERS."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        errors = []
        barrier = threading.Barrier(10)

        def make_request(tenant_id):
            try:
                barrier.wait(timeout=5)
                config = {
                    "params": {},
                    "auth_token": generate_mock_auth_token(f"token_tenant_{tenant_id}"),
                }
                bb.get_patient_data(config)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=make_request, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertNotIn("Authorization", SDK_HEADERS)

    @mock.patch("requests.Session", side_effect=success_fhir_patient_request_mock)
    def test_concurrent_requests_use_correct_token(self, mock_session):
        """Verify that each thread's FHIR request uses its own token,
        not another tenant's token."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        captured_headers = []
        barrier = threading.Barrier(10)

        original_get = MockSession.get

        def capturing_get(self_session, *args, **kwargs):
            headers = kwargs.get("headers", {})
            captured_headers.append(headers.get("Authorization", ""))
            return original_get(self_session, *args, **kwargs)

        with mock.patch.object(MockSession, "get", capturing_get):
            def make_request(tenant_id):
                barrier.wait(timeout=5)
                config = {
                    "params": {},
                    "auth_token": generate_mock_auth_token(f"token_tenant_{tenant_id}"),
                }
                bb.get_patient_data(config)

            threads = [threading.Thread(target=make_request, args=(i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

        # Each captured header should contain the correct tenant-specific token
        expected_tokens = {f"Bearer token_tenant_{i}" for i in range(10)}
        self.assertEqual(set(captured_headers), expected_tokens)


class TestAuthHeadersIsolation(unittest.TestCase):
    """Tests that SDK_HEADERS is not mutated by auth token POST requests."""

    def test_sdk_headers_not_mutated_after_auth_post(self):
        """Verify that SDK_HEADERS does not contain content-type after a token exchange."""
        import requests_mock as rm

        original_keys = set(SDK_HEADERS.keys())

        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_data = bb.generate_auth_data()

        token_response = {
            "access_token": "test_access",
            "refresh_token": "test_refresh",
            "expires_in": 36000,
            "patient": "-20140000010000",
        }

        with rm.Mocker() as mock_req:
            mock_req.post(bb.auth_token_url, json=token_response)
            bb.get_authorization_token(auth_data, "code-xxx", auth_data["state"])

        self.assertEqual(set(SDK_HEADERS.keys()), original_keys)
        self.assertNotIn("content-type", SDK_HEADERS)

    def test_sdk_headers_not_mutated_after_token_refresh(self):
        """Verify that SDK_HEADERS does not contain content-type after a token refresh."""
        import requests_mock as rm

        original_keys = set(SDK_HEADERS.keys())

        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_token = generate_mock_auth_token()

        refresh_response = {
            "access_token": "refreshed_access",
            "refresh_token": "refreshed_refresh",
            "expires_in": 36000,
            "patient": "-20140000010000",
        }

        with rm.Mocker() as mock_req:
            mock_req.post(bb.auth_token_url, json=refresh_response)
            bb.refresh_auth_token(auth_token)

        self.assertEqual(set(SDK_HEADERS.keys()), original_keys)
        self.assertNotIn("content-type", SDK_HEADERS)
