import unittest
from unittest.mock import Mock, patch

from llm.base import LLMError, ProviderUnavailable
from llm.groq import GroqProvider


class GroqTests(unittest.TestCase):
    def setUp(self):
        self.provider = GroqProvider("test-key")
        self.provider._last_call = -100.0

    @patch("llm.groq.requests.post")
    def test_vision_json_request(self, post):
        post.return_value = Mock(status_code=200)
        post.return_value.json.return_value = {"choices": [{"message": {"content": '{"ok":true}'}}]}
        reply = self.provider.generate("Return JSON for this image", images=[(b"jpg", "image/jpeg")], json_mode=True)
        self.assertEqual(reply, '{"ok":true}')
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "qwen/qwen3.8-27b")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertIn("data:image/jpeg;base64,", body["messages"][0]["content"][1]["image_url"]["url"])

    @patch("llm.groq.requests.post")
    def test_image_limit_prevents_request(self, post):
        with self.assertRaisesRegex(LLMError, "at most 2 images"):
            self.provider.generate("Describe", images=[(b"x", "image/jpeg")] * 3)
        post.assert_not_called()

    @patch("llm.groq.requests.post")
    def test_daily_quota_stops_without_retry(self, post):
        post.return_value = Mock(status_code=429, text="Requests per day exceeded", headers={})
        with self.assertRaises(ProviderUnavailable):
            self.provider.generate("Return JSON")
        post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
