"""Upload a finished MP4 to the signed-in YouTube channel."""

from __future__ import annotations

import time
from pathlib import Path


SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


class YouTubeError(RuntimeError):
    pass


def login(root: Path) -> Path:
    flow_cls, credentials_cls, request_cls = _google_imports()
    secrets = root / "client_secrets.json"
    token_path = root / "token.json"
    if not secrets.is_file():
        raise YouTubeError(
            "Missing client_secrets.json. Create a Desktop OAuth client in Google Cloud, "
            "enable YouTube Data API v3, and save the downloaded JSON as client_secrets.json."
        )
    credentials = None
    if token_path.is_file():
        credentials = credentials_cls.from_authorized_user_file(str(token_path), SCOPES)
    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(request_cls())
    if not credentials or not credentials.valid:
        flow = flow_cls.from_client_secrets_file(str(secrets), SCOPES)
        credentials = flow.run_local_server(port=0)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    return token_path


def upload_video(
    root: Path,
    video: Path,
    *,
    title: str,
    description: str,
    tags: list[str],
    category_id: str,
    privacy: str,
    made_for_kids: bool,
) -> str:
    if privacy not in {"private", "unlisted", "public"}:
        raise YouTubeError("privacy must be private, unlisted, or public")
    if not video.is_file():
        raise YouTubeError(f"Video not found: {video}")

    _, credentials_cls, request_cls = _google_imports()
    build, media_upload = _youtube_imports()
    token_path = login(root)
    credentials = credentials_cls.from_authorized_user_file(str(token_path), SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(request_cls())
        token_path.write_text(credentials.to_json(), encoding="utf-8")

    youtube = build("youtube", "v3", credentials=credentials)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:30],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": made_for_kids,
        },
    }
    media = media_upload(str(video), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = _upload_chunks(request)
    video_id = response.get("id")
    if not video_id:
        raise YouTubeError(f"YouTube upload finished without a video id: {response}")
    return f"https://youtu.be/{video_id}"


def _upload_chunks(request, *, attempts: int = 8, sleeper=time.sleep) -> dict:
    """Send a resumable upload, retrying when the connection drops mid-transfer."""
    response = None
    failures = 0
    while response is None:
        try:
            status, response = request.next_chunk(num_retries=3)
        except (ConnectionError, TimeoutError, OSError) as exc:
            failures += 1
            if failures > attempts:
                raise YouTubeError(
                    "YouTube closed the upload connection. The rendered video is still on this computer. "
                    "Run python main.py --upload-last to upload it again."
                ) from exc
            wait = min(60, 2 ** failures)
            print(f"Upload connection dropped ({exc}). Retrying in {wait}s...", flush=True)
            sleeper(wait)
            continue
        failures = 0
        if status:
            print(f"Upload {int(status.progress() * 100)}%")
    if not isinstance(response, dict):
        raise YouTubeError(f"YouTube upload finished without a video id: {response}")
    return response


def _google_imports():
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise YouTubeError(
            "YouTube upload needs extra packages. Run: python -m pip install -r requirements.txt"
        ) from exc
    return InstalledAppFlow, Credentials, Request


def _youtube_imports():
    try:
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError as exc:
        raise YouTubeError(
            "YouTube upload needs extra packages. Run: python -m pip install -r requirements.txt"
        ) from exc
    return build, MediaFileUpload
