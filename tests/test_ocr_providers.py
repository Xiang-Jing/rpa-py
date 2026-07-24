from __future__ import annotations

import base64
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from rpa.engine_config import BaiduOcrConfig, OcrConfig, WindOcrConfig
from rpa.util.ocr_errors import OcrAuthenticationError, OcrServiceError
from rpa.util.ocr_providers import (
    BAIDU_OCR_URL,
    BAIDU_TOKEN_URL,
    BaiduOcrProvider,
    WindOcrProvider,
)


class FakePost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, fields, timeout):
        self.calls.append((url, dict(fields), timeout))
        return self.responses.pop(0)


def image(root: Path, content: bytes = b"image-bytes") -> Path:
    path = root / "screen.png"
    path.write_bytes(content)
    return path


class Clock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def baidu_config() -> OcrConfig:
    return OcrConfig(
        backend="baidu",
        timeout_seconds=6,
        baidu=BaiduOcrConfig("ak-value", "sk-value"),
    )


def _capture_error(errors, operation) -> None:
    try:
        operation()
    except Exception as exc:
        errors.append(exc)


class OcrProviderTests(unittest.TestCase):
    def test_wind_provider_preserves_existing_protocol(self) -> None:
        config = OcrConfig(
            backend="wind",
            timeout_seconds=7,
            wind=WindOcrConfig(
                url="http://wind.test/OCR/V2",
                app_id="app",
                biz_id="biz",
                app_link="link",
            ),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            with patch(
                "rpa.util.ocr_providers.call_ocr_api",
                return_value={
                    "Data": {
                        "Prediction": {
                            "TextBlocks": [
                                {
                                    "TextLines": [
                                        {
                                            "Text": "Wind",
                                            "TextRegion": {
                                                "P0": [1, 2],
                                                "P1": [11, 2],
                                                "P2": [11, 12],
                                                "P3": [1, 12],
                                            },
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                },
            ) as call:
                items = WindOcrProvider(config).recognize(path)

        self.assertEqual(["Wind"], [item.text for item in items])
        call.assert_called_once_with(
            path,
            "http://wind.test/OCR/V2",
            timeout=7,
            app_id="app",
            biz_id="biz",
            app_link="link",
        )

    def test_baidu_first_call_fetches_token_then_recognizes(self) -> None:
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {
                    "words_result": [
                        {
                            "words": "百度",
                            "location": {
                                "left": 10,
                                "top": 20,
                                "width": 40,
                                "height": 16,
                            },
                        }
                    ]
                },
            ]
        )
        config = OcrConfig(
            backend="baidu",
            timeout_seconds=6,
            baidu=BaiduOcrConfig("ak-value", "sk-value"),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(config, post_form=post)
            items = provider.recognize(path)

        self.assertEqual(["百度"], [item.text for item in items])
        self.assertEqual(2, len(post.calls))
        token_url, token_fields, token_timeout = post.calls[0]
        self.assertEqual(BAIDU_TOKEN_URL, token_url)
        self.assertEqual(
            {
                "grant_type": "client_credentials",
                "client_id": "ak-value",
                "client_secret": "sk-value",
            },
            token_fields,
        )
        self.assertEqual(6, token_timeout)
        ocr_url, ocr_fields, _ = post.calls[1]
        self.assertEqual(
            "token-1",
            parse_qs(urlsplit(ocr_url).query)["access_token"][0],
        )
        self.assertEqual(
            base64.b64encode(b"image-bytes").decode("ascii"),
            ocr_fields["image"],
        )
        self.assertTrue(ocr_url.startswith(BAIDU_OCR_URL))

    def test_baidu_rejects_oversize_encoded_image_before_http(self) -> None:
        post = FakePost([])
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir), b"large-enough-for-test")
            with patch(
                "rpa.util.ocr_providers.BAIDU_ENCODED_IMAGE_LIMIT",
                10,
            ):
                with self.assertRaisesRegex(OcrServiceError, "4 MiB"):
                    BaiduOcrProvider(
                        OcrConfig(
                            backend="baidu",
                            baidu=BaiduOcrConfig("ak", "sk"),
                        ),
                        post_form=post,
                    ).recognize(path)
        self.assertEqual([], post.calls)

    def test_baidu_token_response_requires_access_token(self) -> None:
        post = FakePost([{"expires_in": 2592000}])
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(
                OcrAuthenticationError, "access_token"
            ):
                BaiduOcrProvider(
                    OcrConfig(
                        backend="baidu",
                        baidu=BaiduOcrConfig("ak", "sk"),
                    ),
                    post_form=post,
                ).recognize(image(Path(temp_dir)))

    def test_form_transport_urlencodes_fields_and_sets_headers(self) -> None:
        from rpa.util.ocr_providers import _post_form

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return b'{"ok":true}'

        with patch(
            "rpa.util.ocr_providers.request.urlopen",
            return_value=Response(),
        ) as opened:
            result = _post_form(
                "https://example.test/ocr",
                {"image": "a+b/c="},
                7,
            )
        sent = opened.call_args.args[0]
        self.assertEqual(b"image=a%2Bb%2Fc%3D", sent.data)
        self.assertEqual(
            "application/x-www-form-urlencoded",
            sent.get_header("Content-type"),
        )
        self.assertEqual("application/json", sent.get_header("Accept"))
        self.assertEqual(7, opened.call_args.kwargs["timeout"])
        self.assertEqual({"ok": True}, result)

    def test_token_is_reused_for_ten_days_then_refreshed(self) -> None:
        clock = Clock(100)
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {"words_result": []},
                {"words_result": []},
                {"access_token": "token-2", "expires_in": 2592000},
                {"words_result": []},
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(
                baidu_config(), post_form=post, monotonic=clock
            )
            provider.recognize(path)
            clock.value += 10 * 24 * 60 * 60 - 1
            provider.recognize(path)
            clock.value += 2
            provider.recognize(path)

        token_calls = [
            call for call in post.calls if call[0] == BAIDU_TOKEN_URL
        ]
        self.assertEqual(2, len(token_calls))

    def test_token_respects_shorter_expires_in_with_safety_margin(
        self,
    ) -> None:
        clock = Clock(100)
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 600},
                {"words_result": []},
                {"words_result": []},
                {"access_token": "token-2", "expires_in": 600},
                {"words_result": []},
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(
                baidu_config(), post_form=post, monotonic=clock
            )
            provider.recognize(path)
            clock.value += 299
            provider.recognize(path)
            clock.value += 2
            provider.recognize(path)
        token_calls = [
            call for call in post.calls if call[0] == BAIDU_TOKEN_URL
        ]
        self.assertEqual(2, len(token_calls))

    def test_missing_expires_in_uses_ten_day_cache(self) -> None:
        clock = Clock(100)
        post = FakePost(
            [
                {"access_token": "token-1"},
                {"words_result": []},
                {"words_result": []},
                {"access_token": "token-2"},
                {"words_result": []},
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(
                baidu_config(), post_form=post, monotonic=clock
            )
            provider.recognize(path)
            clock.value += 10 * 24 * 60 * 60 - 1
            provider.recognize(path)
            clock.value += 2
            provider.recognize(path)
        token_calls = [
            call for call in post.calls if call[0] == BAIDU_TOKEN_URL
        ]
        self.assertEqual(2, len(token_calls))

    def test_invalid_expires_in_is_rejected(self) -> None:
        for value in (True, 0, "invalid"):
            with self.subTest(value=value):
                post = FakePost(
                    [{"access_token": "token-1", "expires_in": value}]
                )
                with tempfile.TemporaryDirectory() as temp_dir:
                    with self.assertRaisesRegex(
                        OcrAuthenticationError, "expires_in"
                    ):
                        BaiduOcrProvider(
                            baidu_config(), post_form=post
                        ).recognize(image(Path(temp_dir)))

    def test_new_provider_instance_fetches_token_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            first_post = FakePost(
                [
                    {"access_token": "token-1", "expires_in": 2592000},
                    {"words_result": []},
                ]
            )
            second_post = FakePost(
                [
                    {"access_token": "token-2", "expires_in": 2592000},
                    {"words_result": []},
                ]
            )
            BaiduOcrProvider(
                baidu_config(), post_form=first_post
            ).recognize(path)
            BaiduOcrProvider(
                baidu_config(), post_form=second_post
            ).recognize(path)

        self.assertEqual(BAIDU_TOKEN_URL, first_post.calls[0][0])
        self.assertEqual(BAIDU_TOKEN_URL, second_post.calls[0][0])

    def test_concurrent_first_calls_fetch_one_token(self) -> None:
        lock = threading.Lock()
        token_calls = 0

        def post(url, fields, timeout):
            nonlocal token_calls
            if url == BAIDU_TOKEN_URL:
                with lock:
                    token_calls += 1
                time.sleep(0.05)
                return {
                    "access_token": "token-1",
                    "expires_in": 2592000,
                }
            return {"words_result": []}

        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(
                baidu_config(), post_form=post
            )
            errors = []

            def invoke():
                try:
                    provider.recognize(path)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=invoke) for _ in range(5)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual([], errors)
        self.assertEqual(1, token_calls)

    def test_error_110_refreshes_token_and_retries_ocr_once(self) -> None:
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {"error_code": 110, "error_msg": "invalid"},
                {"access_token": "token-2", "expires_in": 2592000},
                {
                    "words_result": [
                        {
                            "words": "成功",
                            "location": {
                                "left": 1,
                                "top": 2,
                                "width": 10,
                                "height": 8,
                            },
                        }
                    ]
                },
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            items = BaiduOcrProvider(
                baidu_config(), post_form=post
            ).recognize(image(Path(temp_dir)))
        self.assertEqual(["成功"], [item.text for item in items])
        self.assertEqual(4, len(post.calls))

    def test_error_111_refreshes_but_second_failure_is_not_retried(
        self,
    ) -> None:
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {"error_code": 111, "error_msg": "expired"},
                {"access_token": "token-2", "expires_in": 2592000},
                {"error_code": 111, "error_msg": "still expired"},
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(OcrServiceError, "code=111"):
                BaiduOcrProvider(
                    baidu_config(), post_form=post
                ).recognize(image(Path(temp_dir)))
        self.assertEqual(4, len(post.calls))

    def test_non_token_error_does_not_refresh_or_fall_back(self) -> None:
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {"error_code": 17, "error_msg": "quota"},
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(OcrServiceError, "code=17"):
                BaiduOcrProvider(
                    baidu_config(), post_form=post
                ).recognize(image(Path(temp_dir)))
        self.assertEqual(2, len(post.calls))

    def test_concurrent_invalid_token_causes_one_refresh(self) -> None:
        lock = threading.Lock()
        barrier = threading.Barrier(5)
        token_calls = 0
        token_one_ocr_calls = 0

        def post(url, fields, timeout):
            nonlocal token_calls, token_one_ocr_calls
            if url == BAIDU_TOKEN_URL:
                with lock:
                    token_calls += 1
                    token = f"token-{token_calls}"
                return {
                    "access_token": token,
                    "expires_in": 2592000,
                }
            token = parse_qs(urlsplit(url).query)["access_token"][0]
            if token == "token-1":
                with lock:
                    token_one_ocr_calls += 1
                    call_number = token_one_ocr_calls
                if call_number == 1:
                    return {"words_result": []}
                barrier.wait(timeout=2)
                return {"error_code": 110, "error_msg": "invalid"}
            return {"words_result": []}

        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(
                baidu_config(), post_form=post
            )
            provider.recognize(path)
            errors = []
            threads = [
                threading.Thread(
                    target=lambda: _capture_error(
                        errors, lambda: provider.recognize(path)
                    )
                )
                for _ in range(5)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual([], errors)
        self.assertEqual(2, token_calls)

    def test_errors_do_not_expose_credentials_or_token(self) -> None:
        secrets = ("ak-value", "sk-value", "token-secret")
        post = FakePost(
            [
                {
                    "access_token": "token-secret",
                    "expires_in": 2592000,
                },
                {
                    "error_code": 17,
                    "error_msg": "ak-value sk-value token-secret",
                },
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(OcrServiceError) as raised:
                BaiduOcrProvider(
                    baidu_config(), post_form=post
                ).recognize(image(Path(temp_dir)))
        message = str(raised.exception)
        for secret in secrets:
            self.assertNotIn(secret, message)

    def test_http_body_redaction_removes_authentication_values(self) -> None:
        from rpa.util.ocr_providers import _safe_body

        body = (
            '{"access_token":"token-secret",'
            '"refresh_token":"refresh-secret",'
            '"client_id":"ak-value",'
            '"client_secret":"sk-value"}'
        )
        safe = _safe_body(body)
        for secret in (
            "token-secret",
            "refresh-secret",
            "ak-value",
            "sk-value",
        ):
            self.assertNotIn(secret, safe)

    def test_cli_parser_accepts_backend_override(self) -> None:
        from rpa.util.ocrutil import build_arg_parser

        args = build_arg_parser().parse_args(
            ["--image", "screen.png", "--backend", "baidu"]
        )
        self.assertEqual("baidu", args.backend)

    def test_factory_rejects_wind_url_override_for_baidu(self) -> None:
        from rpa.util.ocr_errors import OcrProviderError
        from rpa.util.ocr_providers import get_ocr_provider

        get_ocr_provider.cache_clear()
        with self.assertRaisesRegex(
            OcrProviderError, "只适用于 Wind OCR"
        ):
            get_ocr_provider(
                baidu_config(),
                wind_url_override="http://wind.test/OCR/V2",
            )


if __name__ == "__main__":
    unittest.main()
