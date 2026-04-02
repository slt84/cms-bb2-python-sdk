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

ORIGINAL_SDK_HEADERS = {
    "X-BLUEBUTTON-SDK": SDK_HEADERS["X-BLUEBUTTON-SDK"],
    "X-BLUEBUTTON-SDK-VERSION": SDK_HEADERS["X-BLUEBUTTON-SDK-VERSION"],
}


class MockSession:
    def __init__(self, json_data, status_code):
        self.response = MockResponse(json_data, status_code)

    def mount(self, *args, **kwargs):
        return

    def get(self, *args, **kwargs):
        return self.response


class MockResponse:
    def __init__(self, json_data, status_code):
        self.json_data = json_data
        self.status_code = status_code

    def json(self):
        return self.json_data

    def raise_for_status(self):
        pass


def generate_mock_config(token_suffix):
    return {
        "params": {},
        "auth_token": AuthorizationToken(
            {
                "access_token": "token_{}".format(token_suffix),
                "refresh_token": "refresh_{}".format(token_suffix),
                "expires_at": datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(seconds=36000),
                "patient": "-20140000010000",
            }
        ),
    }


def mock_session_factory(*args, **kwargs):
    return MockSession({"resourceType": "Patient", "id": "-20140000010000"}, 200)


class TestSDKHeadersThreadSafety(unittest.TestCase):
    """Verify that SDK_HEADERS is not mutated by fhir_request or auth calls."""

    def test_fhir_request_does_not_mutate_sdk_headers(self):
        """After a FHIR request, SDK_HEADERS must not contain Authorization."""
        with mock.patch("requests.Session", side_effect=mock_session_factory):
            bb = BlueButton(config=MOCK_BB_CONFIG)
            config = generate_mock_config("tenant_a")
            bb.get_patient_data(config)

        self.assertNotIn("Authorization", SDK_HEADERS)
        self.assertEqual(SDK_HEADERS, ORIGINAL_SDK_HEADERS)

    @mock.patch("requests.Session", side_effect=mock_session_factory)
    def test_concurrent_fhir_requests_do_not_leak_tokens(self, _mock_session):
        """Two threads making FHIR requests must not cross-contaminate tokens."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        captured_headers = {}
        errors = []

        original_session_get = MockSession.get

        def capturing_get(self_session, *args, **kwargs):
            tid = threading.current_thread().name
            auth_header = kwargs.get("headers", {}).get("Authorization", "")
            captured_headers[tid] = auth_header
            return original_session_get(self_session, *args, **kwargs)

        def make_request(tenant_id):
            try:
                config = generate_mock_config(tenant_id)
                with mock.patch.object(MockSession, "get", capturing_get):
                    bb.get_patient_data(config)
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=make_request, args=("tenant_a",), name="thread_a")
        t2 = threading.Thread(target=make_request, args=("tenant_b",), name="thread_b")

        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(len(errors), 0, "Unexpected errors: {}".format(errors))

        # Each thread must have used its own token
        self.assertIn("thread_a", captured_headers, "thread_a headers were not captured")
        self.assertIn("token_tenant_a", captured_headers["thread_a"])
        self.assertIn("thread_b", captured_headers, "thread_b headers were not captured")
        self.assertIn("token_tenant_b", captured_headers["thread_b"])

        # SDK_HEADERS must remain clean
        self.assertNotIn("Authorization", SDK_HEADERS)
        self.assertEqual(SDK_HEADERS, ORIGINAL_SDK_HEADERS)

    def test_auth_do_post_does_not_mutate_sdk_headers(self):
        """After an auth token exchange, SDK_HEADERS must not contain content-type."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_data = bb.generate_auth_data()

        mock_response = MockResponse(
            {
                "access_token": "new_token",
                "refresh_token": "new_refresh",
                "expires_in": 36000,
                "patient": "-20140000010000",
            },
            200,
        )

        with mock.patch("requests.post", return_value=mock_response):
            bb.get_authorization_token(
                auth_data, "code-xxx", auth_data.get("state")
            )

        self.assertNotIn("content-type", SDK_HEADERS)
        self.assertEqual(SDK_HEADERS, ORIGINAL_SDK_HEADERS)

    def test_sdk_headers_unchanged_after_multiple_calls(self):
        """SDK_HEADERS must be identical after a sequence of mixed operations."""
        bb = BlueButton(config=MOCK_BB_CONFIG)

        mock_token_response = MockResponse(
            {
                "access_token": "at",
                "refresh_token": "rt",
                "expires_in": 36000,
                "patient": "-20140000010000",
            },
            200,
        )

        # Auth call
        auth_data = bb.generate_auth_data()
        with mock.patch("requests.post", return_value=mock_token_response):
            bb.get_authorization_token(
                auth_data, "code-xxx", auth_data.get("state")
            )

        # FHIR call
        with mock.patch("requests.Session", side_effect=mock_session_factory):
            config = generate_mock_config("seq")
            bb.get_patient_data(config)

        self.assertEqual(SDK_HEADERS, ORIGINAL_SDK_HEADERS)
