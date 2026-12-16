"""Generic file URL endpoint for generating pre-signed URLs."""

import re
from typing import Annotated

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from jose import JWTError, jwt
from app.common.config import get_settings
from app.common.storage import get_file_url, get_s3_client
from app.common.security import get_current_user
from app.auth.models import CustomUser

router = APIRouter()


@router.get("/url")
async def get_presigned_url(
    key: str = Query(..., description="Object key/path from storage"),
    expires_in: int = Query(3600, ge=60, le=86400, description="URL expiration in seconds (1min-24hrs)"),
    current_user: CustomUser = Depends(get_current_user),
):
    """
    Generate a pre-signed URL for accessing a file in cloud storage.
    
    The URL is temporary and expires after the specified duration.
    Requires authentication.
    
    Args:
        key: The object key/path stored in the database (e.g., "csi_youth_kalamela/payments/abc123.png")
        expires_in: URL expiration time in seconds (default: 1 hour, min: 1 min, max: 24 hrs)
    
    Returns:
        Pre-signed URL and expiration info
    """
    if not key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Object key is required"
        )
    
    try:
        url = get_file_url(key, expires_in=expires_in)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate file URL"
        )
    
    if get_settings().deployment_media_signing_key:
        expires_in = min(expires_in, 300)
    return {
        "url": url,
        "key": key,
        "expires_in": expires_in,
    }



@router.get("/content", include_in_schema=False)
def read_guarded_media(
    token: Annotated[str, Query(max_length=4096)],
    byte_range: Annotated[str | None, Header(alias="Range")] = None,
):
    """Serve a bearer URL issued by an existing authorized file flow."""
    settings = get_settings()
    secret = settings.deployment_media_signing_key
    if not secret:
        raise HTTPException(status_code=404, detail="File not found")
    try:
        claims = jwt.decode(
            token,
            secret.get_secret_value(),
            algorithms=["HS256"],
            audience="csi-youth-media",
            options={"require_exp": True, "require_aud": True},
        )
        key = claims["key"]
        if not isinstance(key, str) or not key:
            raise ValueError("Missing object key")
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status_code=403, detail="File link has expired or is invalid")

    request = {"Bucket": settings.storage_bucket, "Key": key}
    if byte_range is not None:
        if not re.fullmatch(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)", byte_range):
            raise HTTPException(status_code=416, detail="Unsupported byte range")
        request["Range"] = byte_range

    try:
        stored = get_s3_client().get_object(**request)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"NoSuchKey", "404", "NotFound"}:
            raise HTTPException(status_code=404, detail="File not found") from exc
        if code in {"InvalidRange", "416", "RequestedRangeNotSatisfiable"}:
            headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
            content_range = headers.get("content-range")
            raise HTTPException(
                status_code=416,
                detail="Range not satisfiable",
                headers={"Content-Range": content_range} if content_range else None,
            ) from exc
        raise HTTPException(status_code=502, detail="File storage is unavailable") from exc

    body = stored["Body"]

    def chunks():
        try:
            yield from body.iter_chunks(chunk_size=64 * 1024)
        finally:
            body.close()

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Encoding": "identity",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    for source, target in (("ContentLength", "Content-Length"), ("ContentRange", "Content-Range")):
        if source in stored:
            headers[target] = str(stored[source])
    media_type = stored.get("ContentType", "application/octet-stream")
    if media_type.partition(";")[0] not in {"application/pdf", "image/png", "image/jpeg", "image/webp"}:
        media_type = "application/octet-stream"
        headers["Content-Disposition"] = "attachment"

    return StreamingResponse(
        chunks(),
        status_code=206 if "ContentRange" in stored else 200,
        media_type=media_type,
        headers=headers,
    )
