import datetime
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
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

EXPECTED_STATIC_KEYS = {"X-BLUEBUTTON-SDK", "X-BLUEBUTTON-SDK-VERSION"}


class MockResponse:
    def __init__(self, json_data, status_code):
        self.json_data = json_data
        self.status_code = status_code

    def json(self):
        return self.json_data


class MockSession:
    """Captures the headers passed to session.get() for later inspection."""
    def __init__(self):
        self.captured_headers = None

    def mount(self, *args, **kwargs):
        return

    def get(self, *args, **kwargs):
        self.captured_headers = dict(kwargs.get("headers", {}))
        return MockResponse({"resourceType": "Patient", "id": "-20140000010000"}, 200)


class MockResponseWithRaiseForStatus:
    def __init__(self, json_data, status_code):
        self.json_data = json_data
        self.status_code = status_code

    def json(self):
        return self.json_data

    def raise_for_status(self):
        pass


def generate_mock_config(token_value):
    return {
        "params": {},
        "auth_token": AuthorizationToken(
            {
                "access_token": token_value,
                "refresh_token": "fake_refresh_token",
                "expires_at": datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(seconds=36000),
                "patient": "-20140000010000",
            }
        ),
    }


class TestSDKHeadersIsolation(unittest.TestCase):
    """Verify that SDK_HEADERS is never mutated by auth or FHIR request flows."""

    def test_sdk_headers_not_mutated_after_fhir_request(self):
        """fhir_request must not add Authorization to the module-level SDK_HEADERS."""
        original_keys = set(SDK_HEADERS.keys())
        captured = {}

        def mock_session_factory(*args, **kwargs):
            session = MockSession()
            captured["session"] = session
            return session

        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config("test_token_abc")

        with mock.patch("requests.Session", side_effect=mock_session_factory):
            bb.get_patient_data(config)

        # SDK_HEADERS must still only have the original static keys
        self.assertEqual(set(SDK_HEADERS.keys()), original_keys)
        self.assertNotIn("Authorization", SDK_HEADERS)

        # The request itself must have included the Authorization header
        self.assertIn("Authorization", captured["session"].captured_headers)
        self.assertEqual(
            captured["session"].captured_headers["Authorization"],
            "Bearer test_token_abc",
        )

    def test_sdk_headers_not_mutated_after_auth_post(self):
        """_do_post must not add content-type to the module-level SDK_HEADERS."""
        original_keys = set(SDK_HEADERS.keys())

        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_data = bb.generate_auth_data()

        token_response = {
            "access_token": "new_access_token",
            "expires_in": 36000,
            "token_type": "Bearer",
            "scope": "patient/Patient.read",
            "refresh_token": "new_refresh_token",
            "patient": "-20140000010000",
        }

        import requests_mock as rm
        with rm.Mocker() as mocker:
            mocker.post(bb.auth_token_url, json=token_response)
            bb.get_authorization_token(
                auth_data, "code-xxx", auth_data.get("state")
            )

        self.assertEqual(set(SDK_HEADERS.keys()), original_keys)
        self.assertNotIn("content-type", SDK_HEADERS)

    def test_sdk_headers_unchanged_after_token_refresh(self):
        """refresh_auth_token must not leak content-type into SDK_HEADERS."""
        original_keys = set(SDK_HEADERS.keys())

        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_token = AuthorizationToken({
            "access_token": "old_access_token",
            "refresh_token": "old_refresh_token",
            "expires_at": datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(seconds=100),
            "patient": "-20140000010000",
        })

        refresh_response = {
            "access_token": "refreshed_access_token",
            "expires_in": 36000,
            "token_type": "Bearer",
            "scope": "patient/Patient.read",
            "refresh_token": "refreshed_refresh_token",
            "patient": "-20140000010000",
        }

        import requests_mock as rm
        with rm.Mocker() as mocker:
            mocker.post(bb.auth_token_url, json=refresh_response)
            new_token = bb.refresh_auth_token(auth_token)

        self.assertEqual(new_token.access_token, "refreshed_access_token")
        self.assertEqual(set(SDK_HEADERS.keys()), original_keys)
        self.assertNotIn("content-type", SDK_HEADERS)


class TestConcurrentFHIRRequests(unittest.TestCase):
    """Verify that concurrent FHIR requests do not leak tokens across tenants."""

    def test_concurrent_requests_use_correct_tokens(self):
        """
        Simulate two tenants making concurrent FHIR requests.
        Each request must carry its own bearer token, not the other tenant's.
        """
        captured_headers = {}

        def make_session_factory(tenant_id):
            def factory(*args, **kwargs):
                session = MockSession()
                captured_headers[tenant_id] = session
                return session
            return factory

        def do_fhir_request(tenant_id, token_value):
            bb = BlueButton(config=MOCK_BB_CONFIG)
            config = generate_mock_config(token_value)
            with mock.patch(
                "requests.Session",
                side_effect=make_session_factory(tenant_id),
            ):
                bb.get_patient_data(config)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {
                executor.submit(do_fhir_request, "tenant_A", "TOKEN_A"): "tenant_A",
                executor.submit(do_fhir_request, "tenant_B", "TOKEN_B"): "tenant_B",
            }
            for future in as_completed(futures):
                future.result()

        self.assertEqual(
            captured_headers["tenant_A"].captured_headers["Authorization"],
            "Bearer TOKEN_A",
        )
        self.assertEqual(
            captured_headers["tenant_B"].captured_headers["Authorization"],
            "Bearer TOKEN_B",
        )

    def test_sdk_headers_clean_after_concurrent_requests(self):
        """
        After multiple concurrent FHIR requests, SDK_HEADERS must remain
        in its original state with no leaked Authorization or content-type keys.
        """
        original_snapshot = dict(SDK_HEADERS)

        def mock_session_factory(*args, **kwargs):
            return MockSession()

        def do_request(token_value):
            bb = BlueButton(config=MOCK_BB_CONFIG)
            config = generate_mock_config(token_value)
            with mock.patch("requests.Session", side_effect=mock_session_factory):
                bb.get_patient_data(config)

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(do_request, f"TOKEN_{i}")
                for i in range(10)
            ]
            for future in as_completed(futures):
                future.result()

        self.assertEqual(SDK_HEADERS, original_snapshot)
