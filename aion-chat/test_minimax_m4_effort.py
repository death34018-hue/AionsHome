import json
import unittest
from unittest.mock import patch

import httpx

import ai_providers
from config import normalize_custom_model_routes


class MiniMaxM4EffortTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_routes_send_selected_effort_and_preserve_the_default(self):
        for host in ("api.minimax.io", "api.minimaxi.com"):
            for effort in (None, "low", "medium", "high", "xhigh", "max"):
                with self.subTest(host=host, effort=effort):
                    base = f"https://{host}/v1"
                    route = normalize_custom_model_routes([{
                        "base_url": base,
                        "models": [{"model": "MiniMax-M4", "reasoning_effort": effort,
                                    "use_default_reasoning_effort": effort is None}],
                    }])[0]
                    config = {**route["models"][0], "base_url": base}
                    requests = []

                    def handle(request):
                        requests.append(request)
                        return httpx.Response(200, text="data: [DONE]\n\n")

                    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
                    with patch.object(ai_providers.httpx, "AsyncClient", return_value=client):
                        async for _ in ai_providers.call_custom_openai.__wrapped__([], config):
                            pass
                    self.assertEqual(len(requests), 1)
                    self.assertEqual(str(requests[0].url), base + "/chat/completions")
                    payload = json.loads(requests[0].content)
                    self.assertEqual(payload["model"], "MiniMax-M4")
                    if effort is None:
                        self.assertNotIn("reasoning_effort", payload)
                    else:
                        self.assertEqual(payload["reasoning_effort"], effort)
