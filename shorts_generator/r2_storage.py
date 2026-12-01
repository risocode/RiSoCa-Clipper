"""Private Cloudflare R2 storage for finished RiSoCa clips."""
from __future__ import annotations

import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def _setting(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


# Paused on purpose. Finished clips stay on this computer until this is turned back on.
CLOUDFLARE_UPLOADS_ENABLED = False


def upload_enabled() -> bool:
    if not CLOUDFLARE_UPLOADS_ENABLED:
        return False
    return _setting("R2_AUTO_UPLOAD", "false").lower() in {"1", "true", "yes", "on"}


def _configuration() -> dict[str, str]:
    config = {
        "bucket": _setting("R2_BUCKET_NAME"),
        "endpoint": _setting("R2_ENDPOINT_URL"),
        "access_key": _setting("R2_ACCESS_KEY_ID"),
        "secret_key": _setting("R2_SECRET_ACCESS_KEY"),
        "region": _setting("R2_REGION", "auto") or "auto",
        "prefix": _setting("R2_OBJECT_PREFIX", "risoca-clipper").strip("/"),
    }
    missing = [key for key in ("bucket", "endpoint", "access_key", "secret_key") if not config[key]]
    if missing:
        names = {
            "bucket": "R2_BUCKET_NAME",
            "endpoint": "R2_ENDPOINT_URL",
            "access_key": "R2_ACCESS_KEY_ID",
            "secret_key": "R2_SECRET_ACCESS_KEY",
        }
        raise RuntimeError("Cloudflare R2 is missing settings in .env: " + ", ".join(names[key] for key in missing))
    parsed = urlsplit(config["endpoint"])
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.hostname.endswith(".r2.cloudflarestorage.com")
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError("R2_ENDPOINT_URL must be the account S3 endpoint without a bucket path.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", config["bucket"]):
        raise RuntimeError("R2_BUCKET_NAME is not a valid bucket name.")
    return config


def _client(config: dict[str, str]):
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError("R2 support needs boto3. Restart the dashboard to install updated requirements.") from exc
    return boto3.client(
        "s3",
        endpoint_url=config["endpoint"],
        region_name=config["region"],
        aws_access_key_id=config["access_key"],
        aws_secret_access_key=config["secret_key"],
        config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}),
    )


def check_connection() -> None:
    """Make a read-only bucket listing request to validate access."""
    config = _configuration()
    _client(config).list_objects_v2(Bucket=config["bucket"], MaxKeys=1)


def upload_clip(path: str | Path, job_id: str, clip_number: int) -> str:
    """Upload a rendered MP4 and return its private object key."""
    config = _configuration()
    file_path = Path(path).resolve()
    if not file_path.is_file() or file_path.suffix.lower() != ".mp4" or file_path.stat().st_size <= 0:
        raise ValueError("Only existing, non-empty MP4 clips can be uploaded to R2.")
    safe_job = re.sub(r"[^A-Za-z0-9_-]", "", str(job_id))[:80] or "job"
    safe_number = max(1, int(clip_number))
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", file_path.name)[:180] or f"clip-{safe_number:02d}.mp4"
    segments = [part for part in (config["prefix"], safe_job, f"clip-{safe_number:02d}-{safe_name}") if part]
    key = "/".join(segments)
    content_type = mimetypes.guess_type(file_path.name)[0] or "video/mp4"
    _client(config).upload_file(
        str(file_path), config["bucket"], key,
        ExtraArgs={"ContentType": content_type},
    )
    return key


def presigned_download_url(key: str) -> str:
    """Create a short-lived private download URL for one uploaded object."""
    config = _configuration()
    safe_key = str(key or "").strip("/")
    if not safe_key or ".." in safe_key.split("/"):
        raise ValueError("Invalid R2 object key.")
    try:
        ttl = int(_setting("R2_SIGNED_URL_TTL_SECONDS", "900"))
    except ValueError as exc:
        raise RuntimeError("R2_SIGNED_URL_TTL_SECONDS must be a whole number.") from exc
    if not 60 <= ttl <= 604800:
        raise RuntimeError("R2_SIGNED_URL_TTL_SECONDS must be between 60 and 604800.")
    filename = safe_key.rsplit("/", 1)[-1].replace('"', "_").replace("\r", "_").replace("\n", "_")
    return _client(config).generate_presigned_url(
        "get_object",
        Params={
            "Bucket": config["bucket"],
            "Key": safe_key,
            "ResponseContentDisposition": f'attachment; filename="{filename}"',
        },
        ExpiresIn=ttl,
    )


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    check_connection()
    print("Cloudflare R2 connection succeeded (bucket listing checked; no objects changed).")
