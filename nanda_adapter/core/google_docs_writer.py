import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google.oauth2.service_account import Credentials


GOOGLE_DOCS_SCOPE = "https://www.googleapis.com/auth/documents"
GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"


def _load_service_account_credentials() -> Credentials:
    """Load service account credentials from env variables.

    Supports:
    - GOOGLE_SERVICE_ACCOUNT_JSON: the JSON string of the service account key
    - GOOGLE_APPLICATION_CREDENTIALS: path to a service account JSON file
    """
    scopes = [GOOGLE_DOCS_SCOPE, GOOGLE_DRIVE_SCOPE]

    json_str = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if json_str:
        try:
            info = json.loads(json_str)
            return Credentials.from_service_account_info(info, scopes=scopes)
        except Exception as exc:
            raise RuntimeError("Failed to parse GOOGLE_SERVICE_ACCOUNT_JSON") from exc

    path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if path and os.path.exists(path):
        try:
            return Credentials.from_service_account_file(path, scopes=scopes)
        except Exception as exc:
            raise RuntimeError(
                "Failed to load credentials from GOOGLE_APPLICATION_CREDENTIALS"
            ) from exc

    raise RuntimeError(
        "Google credentials not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON or GOOGLE_APPLICATION_CREDENTIALS."
    )


def _build_services(creds: Credentials):
    docs = build("docs", "v1", credentials=creds, cache_discovery=False)
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    return docs, drive


def ensure_document(doc_id: Optional[str], title: Optional[str]) -> Tuple[str, bool]:
    """Ensure a Google Doc exists; create one if doc_id missing.

    Returns (document_id, created_new)
    """
    creds = _load_service_account_credentials()
    docs, _drive = _build_services(creds)

    if doc_id:
        # Validate document exists by fetching minimal metadata
        try:
            docs.documents().get(documentId=doc_id, fields="documentId").execute()
            return doc_id, False
        except HttpError as exc:
            if exc.resp is not None and getattr(exc.resp, "status", None) == 404:
                # Fall through to create if title provided
                if not title:
                    raise RuntimeError("Document not found and no title provided to create one") from exc
            else:
                raise

    if not title:
        title = f"Hotjar Report {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}"

    created = docs.documents().create(body={"title": title}).execute()
    return created["documentId"], True


def _get_end_index(docs_service, document_id: str) -> int:
    doc = docs_service.documents().get(documentId=document_id).execute()
    content = doc.get("body", {}).get("content", [])
    if not content:
        # New doc minimal end index is 1
        return 1
    last = content[-1]
    return int(last.get("endIndex", 1))


def append_hotjar_report(
    document_id: str,
    hotjar_payload: Any,
    heading: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a formatted Hotjar report to the end of the document.

    The payload is pretty-printed JSON with a timestamp. The heading line is styled as HEADING_2.
    Returns details including inserted character count and heading used.
    """
    creds = _load_service_account_credentials()
    docs, _ = _build_services(creds)

    end_index = _get_end_index(docs, document_id)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    heading_text = f"{heading or 'Hotjar Report'} — {ts}\n"

    if isinstance(hotjar_payload, (dict, list)):
        body_text = json.dumps(hotjar_payload, indent=2, ensure_ascii=False) + "\n\n"
    else:
        body_text = f"{str(hotjar_payload)}\n\n"

    full_text = heading_text + body_text

    requests = [
        {
            "insertText": {
                "location": {"index": max(1, end_index - 1)},
                "text": full_text,
            }
        },
        {
            "updateParagraphStyle": {
                "range": {
                    "startIndex": max(1, end_index - 1),
                    "endIndex": max(1, end_index - 1) + len(heading_text),
                },
                "paragraphStyle": {"namedStyleType": "HEADING_2"},
                "fields": "namedStyleType",
            }
        },
    ]

    docs.documents().batchUpdate(
        documentId=document_id, body={"requests": requests}
    ).execute()

    return {
        "documentId": document_id,
        "insertedCharacters": len(full_text),
        "heading": heading_text.strip(),
    }
