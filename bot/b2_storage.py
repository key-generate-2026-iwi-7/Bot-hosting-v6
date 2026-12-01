"""Optional Backblaze B2 S3-compatible object storage (bucket-scoped key).

Object path: users/<telegram_id>/files/<file_id>/<filename>
file_id is a deterministic hash of the stored filename, so the user-supplied
name is never the whole path and users can never address each other's prefix
(the user id comes from Telegram, never from user input).
"""
import hashlib
import os
from pathlib import Path

_ENABLED = all(os.getenv(k) for k in ("B2_ENDPOINT", "B2_KEY_ID", "B2_APPLICATION_KEY", "B2_BUCKET"))
_client = None


def enabled():
    return _ENABLED


def _get_client():
    global _client
    if not _ENABLED:
        return None
    if _client is None:
        import boto3
        from botocore.config import Config
        _client = boto3.client(
            "s3", endpoint_url="https://" + os.environ["B2_ENDPOINT"],
            aws_access_key_id=os.environ["B2_KEY_ID"],
            aws_secret_access_key=os.environ["B2_APPLICATION_KEY"],
            region_name=os.getenv("B2_REGION", "us-east-005"),
            config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
        )
    return _client


def object_key(user_id, filename):
    name = Path(filename).name
    if not name or name in (".", ".."):
        raise ValueError("invalid filename")
    file_id = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    return f"users/{int(user_id)}/files/{file_id}/{name}"


def upload_file(user_id, filename, path):
    client = _get_client()
    if client is None:
        return False
    client.upload_file(str(path), os.environ["B2_BUCKET"], object_key(user_id, filename))
    return True


def download_file(user_id, filename, path):
    client = _get_client()
    if client is None:
        return False
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        client.download_file(os.environ["B2_BUCKET"], object_key(user_id, filename), str(path))
        return True
    except Exception:
        return False


def delete_file(user_id, filename):
    client = _get_client()
    if client is None:
        return False
    client.delete_object(Bucket=os.environ["B2_BUCKET"], Key=object_key(user_id, filename))
    return True
