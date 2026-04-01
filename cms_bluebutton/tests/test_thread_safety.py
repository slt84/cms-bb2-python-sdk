import datetime
import threading
import unittest
from unittest import mock
from urllib.parse import urlparse

from cms_bluebutton import AuthorizationToken, BlueButton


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


class MockSessionByURL:
    """Returns different responses based on the requested URL path."""

    def mount(self, *args, **kwargs):
        return

    def get(self, *args, **kwargs):
        url = kwargs.get("url", "")
        parsed = urlparse(url)
        path = parsed.path
        if "Patient" in path:
            return MockResponse(
                {"resourceType": "Patient", "id": "-20140000010000"}, 200
            )
        elif "Coverage" in path:
            return MockResponse(
                {"resourceType": "Bundle", "type": "Coverage",
                 "id": "cov-111"}, 200
            )
        else:
            return MockResponse({"error": "unknown"}, 404)


def success_fhir_patient_request_mock(*args, **kwargs):
    return MockSession(
        {"resourceType": "Patient", "id": "-20140000010000"}, 200
    )


def success_fhir_coverage_request_mock(*args, **kwargs):
    return MockSession(
        {"resourceType": "Bundle", "id": "aaa-111-111-111-aaaa"}, 200
    )


def success_fhir_eob_request_mock(*args, **kwargs):
    return MockSession(
        {"resourceType": "Bundle", "id": "bbb-222-222-222-bbbb"}, 200
    )


def success_fhir_profile_request_mock(*args, **kwargs):
    return MockSession(
        {"sub": "-20140000010000", "patient": "-20140000010000"}, 200
    )


def concurrent_session_mock(*args, **kwargs):
    return MockSessionByURL()


def generate_mock_config():
    return {
        "params": {},
        "auth_token": AuthorizationToken(
            {
                "access_token": "fake_access_token",
                "refresh_token": "fake_refresh_token",
                "expires_at": datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(seconds=36000),
                "patient": "-20140000010000",
            }
        ),
    }


class TestConfigNotMutated(unittest.TestCase):
    """After calling each typed data method, the original config must not
    contain a 'url' key (generate_mock_config does not set one)."""

    @mock.patch(
        "requests.Session",
        side_effect=success_fhir_patient_request_mock,
    )
    def test_get_patient_data_does_not_mutate_config(self, _mock):
        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config()
        bb.get_patient_data(config)
        self.assertNotIn("url", config)

    @mock.patch(
        "requests.Session",
        side_effect=success_fhir_coverage_request_mock,
    )
    def test_get_coverage_data_does_not_mutate_config(self, _mock):
        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config()
        bb.get_coverage_data(config)
        self.assertNotIn("url", config)

    @mock.patch(
        "requests.Session",
        side_effect=success_fhir_eob_request_mock,
    )
    def test_get_explaination_of_benefit_data_does_not_mutate_config(
        self, _mock
    ):
        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config()
        bb.get_explaination_of_benefit_data(config)
        self.assertNotIn("url", config)

    @mock.patch(
        "requests.Session",
        side_effect=success_fhir_profile_request_mock,
    )
    def test_get_profile_data_does_not_mutate_config(self, _mock):
        bb = BlueButton(config=MOCK_BB_CONFIG)
        config = generate_mock_config()
        bb.get_profile_data(config)
        self.assertNotIn("url", config)


class TestConcurrentRequests(unittest.TestCase):
    """Two threads sharing a single config dict must not cross-contaminate
    resource types."""

    @mock.patch(
        "requests.Session",
        side_effect=concurrent_session_mock,
    )
    def test_concurrent_patient_and_coverage_no_cross_contamination(
        self, _mock
    ):
        bb = BlueButton(config=MOCK_BB_CONFIG)
        shared_config = generate_mock_config()

        results = {}
        errors = {}

        def call_patient():
            try:
                resp = bb.get_patient_data(shared_config)
                results["patient"] = resp["response"].json()
            except Exception as exc:
                errors["patient"] = exc

        def call_coverage():
            try:
                resp = bb.get_coverage_data(shared_config)
                results["coverage"] = resp["response"].json()
            except Exception as exc:
                errors["coverage"] = exc

        t1 = threading.Thread(target=call_patient)
        t2 = threading.Thread(target=call_coverage)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertFalse(errors, f"Thread errors: {errors}")
        self.assertEqual(results["patient"]["resourceType"], "Patient")
        self.assertIn(
            results["coverage"]["resourceType"], ("Bundle",),
        )
        # The original shared config must still be free of 'url'
        self.assertNotIn("url", shared_config)
