import datetime
import unittest
from unittest import mock

import requests_mock as req_mock

from cms_bluebutton import AuthorizationToken, BlueButton
from cms_bluebutton.constants import SDK_HEADERS
from .fixtures.token_response import TOKEN_RESPONSE


MOCK_BB_CONFIG = {
    "environment": "SANDBOX",
    "client_id": "fake_client_id",
    "client_secret": "fake_client_secret",
    "callback_url": "https://www.fake-sandbox.com/your/callback/here",
    "version": "2",
}

ORIGINAL_SDK_HEADERS = {
    "X-BLUEBUTTON-SDK": "python",
    "X-BLUEBUTTON-SDK-VERSION": SDK_HEADERS["X-BLUEBUTTON-SDK-VERSION"],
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


def success_fhir_patient_mock(*args, **kwargs):
    return MockSession(
        {"resourceType": "Patient", "id": "-20140000010000"}, 200
    )


def generate_mock_config(access_token="fake_access_token"):
    return {
        "params": {},
        "auth_token": AuthorizationToken(
            {
                "access_token": access_token,
                "refresh_token": "fake_refresh_token",
                "expires_at": datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(seconds=36000),
                "patient": "-20140000010000",
            }
        ),
    }


class TestSDKHeadersIsolation(unittest.TestCase):
    """Verify that SDK_HEADERS global dict is never mutated by requests."""

    def setUp(self):
        """Record the original state of SDK_HEADERS before each test."""
        self.expected_keys = set(ORIGINAL_SDK_HEADERS.keys())

    @mock.patch(
        "requests.Session", side_effect=success_fhir_patient_mock
    )
    def test_fhir_request_does_not_pollute_sdk_headers(self, _mock):
        """After a FHIR request, SDK_HEADERS must not contain Authorization."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config()
        bb.get_patient_data(config)

        self.assertNotIn("Authorization", SDK_HEADERS)
        self.assertEqual(set(SDK_HEADERS.keys()), self.expected_keys)

    @mock.patch(
        "requests.Session", side_effect=success_fhir_patient_mock
    )
    def test_successive_fhir_requests_are_isolated(self, _mock):
        """Two requests with different tokens must not leak into each other."""
        bb = BlueButton(config=MOCK_BB_CONFIG)

        config_a = generate_mock_config(access_token="token_tenant_A")
        config_b = generate_mock_config(access_token="token_tenant_B")

        bb.get_patient_data(config_a)
        bb.get_patient_data(config_b)

        self.assertNotIn("Authorization", SDK_HEADERS)
        self.assertEqual(set(SDK_HEADERS.keys()), self.expected_keys)

    def test_auth_post_does_not_pollute_sdk_headers(self):
        """After an auth token exchange, SDK_HEADERS must not contain
        content-type."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_data = bb.generate_auth_data()

        with req_mock.Mocker() as mock_req:
            mock_req.post(bb.auth_token_url, json=TOKEN_RESPONSE)
            bb.get_authorization_token(
                auth_data, "code-xxx", auth_data.get("state")
            )

        self.assertNotIn("content-type", SDK_HEADERS)
        self.assertEqual(set(SDK_HEADERS.keys()), self.expected_keys)

    def test_auth_refresh_does_not_pollute_sdk_headers(self):
        """After a token refresh, SDK_HEADERS must not contain
        content-type."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        auth_data = bb.generate_auth_data()

        with req_mock.Mocker() as mock_req:
            mock_req.post(bb.auth_token_url, json=TOKEN_RESPONSE)
            auth_token = bb.get_authorization_token(
                auth_data, "code-xxx", auth_data.get("state")
            )

        with req_mock.Mocker() as mock_req2:
            mock_req2.post(bb.auth_token_url, json=TOKEN_RESPONSE)
            bb.refresh_auth_token(auth_token)

        self.assertNotIn("content-type", SDK_HEADERS)
        self.assertEqual(set(SDK_HEADERS.keys()), self.expected_keys)

    @mock.patch(
        "requests.Session", side_effect=success_fhir_patient_mock
    )
    def test_sdk_headers_values_unchanged_after_fhir_request(self, _mock):
        """SDK_HEADERS values must remain identical after a FHIR request."""
        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config()
        bb.get_patient_data(config)

        for key, value in ORIGINAL_SDK_HEADERS.items():
            self.assertEqual(
                SDK_HEADERS[key],
                value,
                f"SDK_HEADERS['{key}'] was mutated",
            )
