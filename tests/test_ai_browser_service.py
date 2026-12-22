"""Exercise the real chat dispatch contract, replacing only the upstream provider."""
import base64
import io
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

import ai_assistant as ai
from classroom_app.services import classecho_browser as page


class BrowserDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_routes_page_image_and_text_without_agent_tools(self):
        request = page.PageQuestion(chain="f"*32, question="图里是什么", page="https://example.org/",
                                    visible="测试", steps=[])
        buf = io.BytesIO()
        Image.new("RGB", (24, 24)).save(buf, format="JPEG")
        request.image = base64.b64encode(buf.getvalue()).decode("ascii")

        async def through_chat(url, json, timeout):
            self.assertEqual(url, "/api/ai/chat")
            req = ai.AIChatRequest.model_validate(json)
            self.assertFalse(req.tools)
            result = await ai.ai_chat_task(req)
            return httpx.Response(200, json=result, request=httpx.Request("POST", "http://fixture/"))

        async def inspect(messages, **kwargs):
            self.assertTrue(kwargs["require_json_output"])
            self.assertEqual(kwargs["capability"], "vision")
            self.assertIn("data:image/jpeg;base64,", str(messages))
            self.assertNotIn("echo-sensitive", ai._provider_error_summary(ValueError("echo-sensitive")))
            return {"plan": {"action": "document"}}

        with patch.object(page.ai_client, "post", through_chat), patch.object(ai, "_call_ai_platform", inspect), \
                patch.object(ai, "_call_ai_platform_chat", AsyncMock(return_value="仅据正文回答")) as final:
            reply = await page._model(request, False)
            self.assertFalse(ai._private_attendance_call.get())
            request.steps.append(page.Observation(plan=page.Plan(**reply["plan"]), result="正文资料"))
            request.image = ""
            self.assertEqual(await page._model(request, True), "仅据正文回答")
            args = final.await_args.kwargs
            self.assertEqual(args["capability"], "standard")
            self.assertIn("正文资料", str(args["messages"]))
            self.assertNotIn("base64,", str(args["messages"]))
            self.assertFalse(ai._private_attendance_call.get())
