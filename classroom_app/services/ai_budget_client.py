"""Preserve the normal HTTP client; trusted AI-account work uses the gateway."""
import httpx
import asyncio
from contextlib import asynccontextmanager


class AIBudgetAwareClient(httpx.AsyncClient):
    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        from .wanderer_ai_attribution import current_attribution, reserve_call, settle_call
        attribution = current_attribution()
        logical_id = None
        if attribution is not None and str(method).upper() == "POST":
            logical_id = attribution.next_call(str(url), kwargs.get("json"))
            await asyncio.to_thread(
                reserve_call,
                attribution,
                logical_id,
                payload=kwargs.get("json"),
                timeout_seconds=float(kwargs.get("timeout") or 60.0),
            )
            from .ai_model_policy import RETURN_ERROR_METADATA_HEADER, SINGLE_ATTEMPT_HEADER, WANDERER_ATTRIBUTION_HEADER
            kwargs["headers"] = {
                **(kwargs.get("headers") or {}),
                SINGLE_ATTEMPT_HEADER: "1",
                WANDERER_ATTRIBUTION_HEADER: "1",
                RETURN_ERROR_METADATA_HEADER: "1",
            }
        response = None
        stream_error = None
        try:
            async with super().stream(method, url, **kwargs) as resp:
                response = resp
                yield resp
        except BaseException as exc:
            stream_error = exc
            raise
        finally:
            if attribution is not None and logical_id is not None:
                try:
                    await asyncio.to_thread(
                        settle_call,
                        attribution,
                        logical_id,
                        http_response=response,
                        error=stream_error,
                        payload=kwargs.get("json"),
                    )
                except Exception:  # noqa: BLE001 - conservative expiry covers DB errors
                    pass

    async def _post_without_gateway(self, url, **kwargs):
        return await super().post(url, **kwargs)

    async def post(self, url, **kwargs):
        from .wanderer_ai_attribution import current_attribution
        if current_attribution() is None:
            return await self._post_without_gateway(url, **kwargs)
        from .ai_gateway_service import ai_gateway_post
        payload = kwargs.pop("json", None)
        return await ai_gateway_post(self, str(url), json_payload=payload,
            task_type=str((payload or {}).get("task_type") or "wanderer_platform_tool") if isinstance(payload, dict) else "wanderer_platform_tool",
            **kwargs)
