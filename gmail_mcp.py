"""Smithers Gmail MCP server.

Exposes your Gmail and Google Calendar to an agent as MCP tools --- the same
read/send/calendar functions Smithers uses, repackaged as a connector. Run this
locally with the OAuth credentials you already set up for Smithers
(credentials.json and token_<account>.pickle in this folder), then point the
Smithers agent's `gmail` connector at it.

It exposes a send tool, but the agent is configured not to use it --- sending is a
human action in the agent's Outbox. The agent reads and drafts; you approve and
the send happens through this connector.

Config: set ACCOUNTS to a JSON map of label -> email via the ACCOUNTS env var,
e.g.  ACCOUNTS='{"personal":"you@gmail.com","work":"you@org.com"}'.
Defaults to the two accounts below if unset.
"""
import os
import json
import base64
import pickle
from email.mime.text import MIMEText
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

HERE = Path(__file__).parent
CREDS_FILE = HERE / "credentials.json"
TIMEZONE = os.environ.get("TIMEZONE", "America/Chicago")

ACCOUNTS = json.loads(os.environ.get(
    "ACCOUNTS", '{"personal": "you@gmail.com", "work": "you@yourorg.com"}'))

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


def get_credentials(account: str):
    token_file = HERE / f"token_{account}.pickle"
    creds = None
    if token_file.exists():
        with open(token_file, "rb") as f:
            creds = pickle.load(f)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(token_file, "wb") as f:
            pickle.dump(creds, f)
        return creds
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
    creds = flow.run_local_server(port=0)
    with open(token_file, "wb") as f:
        pickle.dump(creds, f)
    return creds


def _extract_body(payload):
    mime = payload.get("mimeType", "")
    data = payload.get("body", {}).get("data", "")
    if mime == "text/plain" and data:
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    if mime == "text/html" and data:
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    for part in payload.get("parts", []):
        b = _extract_body(part)
        if b:
            return b
    return ""


mcp = FastMCP("SmithersGmail", host="0.0.0.0")


@mcp.tool()
def list_inbox() -> str:
    """List inbox threads from the last day that have not been replied to, across
    all accounts. Deduplicates by subject. Returns account + message_id for each."""
    seen, errors = {}, []
    for account in ACCOUNTS:
        try:
            svc = build("gmail", "v1", credentials=get_credentials(account))
            result = svc.users().threads().list(
                userId="me", q="in:inbox newer_than:1d", maxResults=50).execute()
            for item in result.get("threads", []):
                thread = svc.users().threads().get(
                    userId="me", id=item["id"], format="metadata",
                    metadataHeaders=["From", "Subject", "Date"]).execute()
                last = thread["messages"][-1]
                headers = {h["name"]: h["value"] for h in last["payload"].get("headers", [])}
                subject = headers.get("Subject", "")
                key = subject.strip().lower()
                replied = "SENT" in last.get("labelIds", [])
                if key not in seen:
                    seen[key] = {"replied": replied, "candidate": None if replied else {
                        "account": account, "message_id": last["id"], "thread_id": thread["id"],
                        "subject": subject, "from": headers.get("From", ""),
                        "date": headers.get("Date", ""), "snippet": last.get("snippet", "")}}
                elif replied:
                    seen[key]["replied"] = True
        except Exception as ex:
            errors.append({"account": account, "error": str(ex)})
    out = [v["candidate"] for v in seen.values() if not v["replied"] and v["candidate"]]
    out.extend(errors)
    return json.dumps(out, indent=2)


@mcp.tool()
def get_message(message_id: str, account: str = "") -> str:
    """Return the full body of a message. The 'from' header is the verified sender."""
    accounts = [account] if account else list(ACCOUNTS)
    for acct in accounts:
        try:
            svc = build("gmail", "v1", credentials=get_credentials(acct))
            m = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
            headers = {h["name"]: h["value"] for h in m["payload"].get("headers", [])}
            return json.dumps({
                "account": acct, "message_id": message_id,
                "from": headers.get("From", ""), "to": headers.get("To", ""),
                "subject": headers.get("Subject", ""), "date": headers.get("Date", ""),
                "thread_id": m.get("threadId", ""),
                "body": _extract_body(m.get("payload", {})) or "(no body)"}, indent=2)
        except Exception:
            continue
    return json.dumps({"error": f"Message {message_id} not found"})


@mcp.tool()
def search_inbox(query: str, max_results: int = 20) -> str:
    """Search email across all accounts with Gmail search syntax
    (e.g. 'from:x@y.com', 'subject:meeting', 'newer_than:7d')."""
    results = []
    for account in ACCOUNTS:
        try:
            svc = build("gmail", "v1", credentials=get_credentials(account))
            resp = svc.users().messages().list(
                userId="me", q=query, maxResults=max_results).execute()
            for msg in resp.get("messages", []):
                m = svc.users().messages().get(
                    userId="me", id=msg["id"], format="metadata",
                    metadataHeaders=["From", "Subject", "Date"]).execute()
                headers = {h["name"]: h["value"] for h in m["payload"].get("headers", [])}
                results.append({
                    "account": account, "message_id": msg["id"],
                    "from": headers.get("From", ""), "subject": headers.get("Subject", ""),
                    "date": headers.get("Date", ""), "snippet": m.get("snippet", "")})
        except Exception as ex:
            results.append({"account": account, "error": str(ex)})
    return json.dumps(results, indent=2)


@mcp.tool()
def list_calendar(start_date: str = "", end_date: str = "") -> str:
    """List calendar events across all accounts. Defaults to the next 7 days;
    pass start_date and end_date (YYYY-MM-DD) for a custom range."""
    events = []
    for account in ACCOUNTS:
        try:
            svc = build("calendar", "v3", credentials=get_credentials(account))
            if start_date and end_date:
                start, end = f"{start_date}T00:00:00Z", f"{end_date}T23:59:59Z"
            else:
                now = datetime.now(timezone.utc)
                start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
                end = (now + timedelta(days=7)).replace(hour=23, minute=59, second=59).isoformat()
            result = svc.events().list(
                calendarId="primary", timeMin=start, timeMax=end,
                singleEvents=True, orderBy="startTime").execute()
            for e in result.get("items", []):
                s = e["start"].get("dateTime", e["start"].get("date", ""))
                en = e["end"].get("dateTime", e["end"].get("date", ""))
                events.append({"account": account, "title": e.get("summary", "(no title)"),
                               "start": s, "end": en})
        except Exception as ex:
            events.append({"account": account, "error": str(ex)})
    return json.dumps(events, indent=2)


@mcp.tool()
def add_calendar_event(title: str, start_datetime: str, end_datetime: str,
                       description: str = "") -> str:
    """Add an event to all calendars. Times are ISO 8601, e.g. 2026-06-12T14:00:00."""
    added, errors = [], []
    for account in ACCOUNTS:
        try:
            svc = build("calendar", "v3", credentials=get_credentials(account))
            event = {"summary": title, "description": description,
                     "start": {"dateTime": start_datetime, "timeZone": TIMEZONE},
                     "end": {"dateTime": end_datetime, "timeZone": TIMEZONE}}
            result = svc.events().insert(calendarId="primary", body=event).execute()
            added.append({"account": account, "event_id": result.get("id", "")})
        except Exception as ex:
            errors.append({"account": account, "error": str(ex)})
    return json.dumps({"added": added, "errors": errors})


@mcp.tool()
def send_email(to: str, subject: str, body: str, account: str = "",
               cc: str = "", thread_id: str = "") -> str:
    """Send an email through Gmail. If account is empty, the first configured
    account is used. Pass thread_id to keep a reply in its thread."""
    acct = account or next(iter(ACCOUNTS))
    try:
        svc = build("gmail", "v1", credentials=get_credentials(acct))
        msg = MIMEText(body)
        msg["To"] = to
        msg["Subject"] = subject
        if cc:
            msg["Cc"] = cc
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        send_body = {"raw": raw}
        if thread_id:
            send_body["threadId"] = thread_id
        svc.users().messages().send(userId="me", body=send_body).execute()
        return json.dumps({"status": "sent", "account": acct, "to": to})
    except Exception as ex:
        return json.dumps({"error": str(ex)})


if __name__ == "__main__":
    app = mcp.streamable_http_app()
    port = int(os.environ.get("PORT", 8800))
    uvicorn.run(app, host="0.0.0.0", port=port)
