import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import deployment_access as guard
from app.common.config import Settings


def access(mode="enforce"):
    return guard.DeploymentAccess(Settings(
        deployment_access_mode=mode,
        deployment_access_console_url="https://console.invalid",
        deployment_access_token="credential",
        deployment_access_probe_secret="private-probe",
        deployment_media_signing_key="signing-key" * 4,
        deployment_media_origin="https://api.invalid",
    ))


def test_cache_and_outage_are_bounded_by_term_and_verification(monkeypatch):
    checker = access()
    now = 1000
    monkeypatch.setattr(guard, "time", lambda: now)
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        if calls == 1:
            return guard.Decision(204, "active", 1500)
        return guard.UNAVAILABLE

    monkeypatch.setattr(checker, "fetch", fetch)

    async def timeline():
        nonlocal now
        assert (await checker.decide()).status == 204
        now = 1059
        assert (await checker.decide()).status == 204
        assert calls == 1
        now = 1060
        assert (await checker.decide()).status == 204
        assert calls == 2
        now = 1299
        assert (await checker.decide()).status == 204
        now = 1300
        assert (await checker.decide()).status == 503
        now = 1500
        assert (await checker.decide()).reason == "expired"

    asyncio.run(timeline())


def test_termination_is_not_extended_by_cache(monkeypatch):
    checker = access()
    now = 1000
    monkeypatch.setattr(guard, "time", lambda: now)

    async def fetch():
        return guard.Decision(204, "active", 1001)

    monkeypatch.setattr(checker, "fetch", fetch)

    async def timeline():
        nonlocal now
        assert (await checker.decide()).status == 204
        now = 1001
        assert (await checker.decide()).reason == "expired"

    asyncio.run(timeline())


def test_public_and_authenticated_requests_are_both_gated(monkeypatch):
    checker = access()
    decision = guard.Decision(403, "suspended")

    async def decide():
        return decision

    monkeypatch.setattr(checker, "decide", decide)
    app = FastAPI()
    app.add_middleware(guard.DeploymentAccessMiddleware, access=checker)

    @app.get("/api/health")
    @app.get("/api/results")
    @app.post("/api/yuvalokham/login")
    def route():
        return {"status": "ok"}

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/results").json()["detail"]["code"] == "suspended"
        assert client.post("/api/yuvalokham/login", headers={"Authorization": "Bearer existing"}).status_code == 403
        assert client.get(guard.PROBE_PATH).status_code == 404
        headers = {"X-Deployment-Probe": "private-probe"}
        assert client.get(guard.PROBE_PATH, headers=headers).status_code == 403
        decision = guard.UNAVAILABLE
        assert client.get("/api/results").status_code == 503
        assert client.get(guard.PROBE_PATH, headers=headers).status_code == 503
        decision = guard.ALLOW
        assert client.get("/api/results").headers["Cache-Control"] == "private, no-store"
        assert client.get(guard.PROBE_PATH, headers=headers).status_code == 204
        checker.settings.deployment_access_mode = "observe"
        decision = guard.Decision(403, "suspended")
        assert client.get("/api/results").status_code == 200
        assert client.get(guard.PROBE_PATH, headers=headers).status_code == 204


def test_guarded_media_preserves_ranges_and_subscription_gate(monkeypatch):
    from urllib.parse import urlsplit
    from app.common import file_router, storage

    checker = access()
    decision = guard.ALLOW

    async def decide():
        return decision

    monkeypatch.setattr(checker, "decide", decide)
    monkeypatch.setattr(storage, "settings", checker.settings)
    monkeypatch.setattr(file_router, "get_settings", lambda: checker.settings)
    reads = []

    class StoredBody:
        closed = False

        def iter_chunks(self, chunk_size):
            yield b"PDF"

        def close(self):
            self.closed = True

    body = StoredBody()

    class StorageClient:
        def get_object(self, **kwargs):
            reads.append(kwargs)
            return {
                "Body": body,
                "ContentLength": 3,
                "ContentRange": "bytes 1-3/10",
                "ContentType": "application/pdf",
            }

    monkeypatch.setattr(file_router, "get_s3_client", StorageClient)
    app = FastAPI()
    app.include_router(file_router.router, prefix="/api/files")
    app.add_middleware(guard.DeploymentAccessMiddleware, access=checker)
    link = urlsplit(storage.get_file_url("private/issue.pdf"))
    path = f"{link.path}?{link.query}"

    with TestClient(app) as client:
        response = client.get(path, headers={"Range": "bytes=1-3"})
        assert response.status_code == 206
        assert response.headers["Content-Range"] == "bytes 1-3/10"
        assert response.content == b"PDF"
        assert body.closed
        assert reads == [{"Bucket": checker.settings.storage_bucket, "Key": "private/issue.pdf", "Range": "bytes=1-3"}]
        decision = guard.Decision(403, "expired")
        assert client.get(path).json()["detail"]["code"] == "expired"
        assert len(reads) == 1
        decision = guard.ALLOW
        assert client.get(link.path + "?token=invalid").status_code == 403
        assert len(reads) == 1
