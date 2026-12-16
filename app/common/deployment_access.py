"""Check this deployment's commercial subscription before serving product routes."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from secrets import compare_digest
from time import time

import httpx
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.common.config import Settings

logger = logging.getLogger(__name__)
HEALTH_PATH = "/api/health"
PROBE_PATH = "/internal/deployment-access"
CAPABILITY = "csi-youth.access"
CACHE_SECONDS = 60
OUTAGE_ALLOW_SECONDS = 300
RETRY_SECONDS = 5


@dataclass(frozen=True)
class Decision:
    status: int
    reason: str
    ends_at: float | None = None

    def is_current_allow(self, now: float) -> bool:
        return self.status == 204 and self.ends_at is not None and now < self.ends_at


ALLOW = Decision(204, "active")
UNAVAILABLE = Decision(503, "subscription_service_unavailable")
EXPIRED = Decision(403, "expired")


class DeploymentAccess:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.cached: Decision | None = None
        self.verified_at = 0.0
        self.retry_after = 0.0
        self.lock = asyncio.Lock()

    async def fetch(self) -> Decision:
        url = self.settings.deployment_access_console_url.rstrip("/") + "/api/v1/access/check"
        token = self.settings.deployment_access_token.get_secret_value()
        try:
            async with asyncio.timeout(1):
                async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                    response = await client.post(
                        url,
                        headers={"Authorization": f"Bearer {token}"},
                        json={"capability": CAPABILITY},
                    )
            if response.status_code in {401, 403}:
                return Decision(403, "invalid_credential")
            response.raise_for_status()
            payload = response.json()
            allowed, reason = payload["allowed"], payload["reason"]
            if type(allowed) is not bool or not isinstance(reason, str):
                raise ValueError("Invalid deployment access decision")
            if not allowed:
                return Decision(403, reason)
            ends_at = datetime.fromisoformat(payload["ends_at"])
            if ends_at.utcoffset() is None:
                raise ValueError("Missing deployment term timezone")
            return Decision(204, "active", ends_at.astimezone(timezone.utc).timestamp())
        except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError, OverflowError):
            logger.warning("Infynox deployment access check unavailable")
            return UNAVAILABLE

    def during_outage(self, now: float) -> Decision:
        if self.cached is not None:
            if self.cached.status == 403:
                return self.cached
            if self.cached.ends_at is not None and now >= self.cached.ends_at:
                return EXPIRED
            if self.cached.is_current_allow(now) and now - self.verified_at < OUTAGE_ALLOW_SECONDS:
                return self.cached
        return UNAVAILABLE

    async def decide(self) -> Decision:
        if self.settings.deployment_access_mode == "off":
            return ALLOW
        async with self.lock:
            now = time()
            if now < self.retry_after:
                return self.during_outage(now)
            if self.cached is not None and now - self.verified_at < CACHE_SECONDS:
                if self.cached.status == 403 or self.cached.is_current_allow(now):
                    return self.cached
            decision = await self.fetch()
            if decision.status == 503:
                self.retry_after = time() + RETRY_SECONDS
                return self.during_outage(time())
            self.cached = decision
            self.verified_at = now
            if decision.status == 204 and not decision.is_current_allow(time()):
                return EXPIRED
            return decision


class DeploymentAccessMiddleware:
    def __init__(self, app: ASGIApp, access: DeploymentAccess):
        self.app = app
        self.access = access

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["path"] == HEALTH_PATH:
            await self.app(scope, receive, send)
            return

        if scope["path"] == PROBE_PATH:
            configured = self.access.settings.deployment_access_probe_secret
            offered = dict(scope["headers"]).get(b"x-deployment-probe", b"")
            if not configured or not compare_digest(configured.get_secret_value().encode(), offered):
                response = Response(status_code=404)
            else:
                decision = await self.access.decide()
                status = decision.status if self.access.settings.deployment_access_mode == "enforce" else 204
                response = Response(status_code=status, headers={"Cache-Control": "no-store"})
            await response(scope, receive, send)
            return

        mode = self.access.settings.deployment_access_mode
        if mode == "off":
            await self.app(scope, receive, send)
            return
        decision = await self.access.decide()
        if mode == "observe" and decision.status != 204:
            logger.info("Observed deployment access denial: %s", decision.reason)
        if mode == "enforce" and decision.status != 204:
            response = JSONResponse(
                {"detail": {"code": decision.reason, "message": "Deployment access is unavailable"}},
                status_code=decision.status,
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return

        async def send_without_shared_cache(message):
            if message["type"] == "http.response.start":
                headers = [
                    (key, value) for key, value in message.get("headers", [])
                    if key.lower() not in {b"cache-control", b"cdn-cache-control", b"vercel-cdn-cache-control"}
                ]
                headers.extend([(b"cache-control", b"private, no-store"), (b"cdn-cache-control", b"no-store")])
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_without_shared_cache)
