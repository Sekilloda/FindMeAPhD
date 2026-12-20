import json
import os

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar",
]


def get_google_credentials(
    token_path: str,
    required_scope_substring: str,
    caller_tag: str = "GoogleAuth",
):
    """
    Loads, validates, and refreshes Google OAuth2 user credentials from token_path
    while preserving all scopes stored in the token file.

    Never passes a restricted scope list into Credentials.from_authorized_user_info()
    or refresh(), so refreshing an expired token for one service (e.g. Gmail) will
    not strip scopes granted for other services (e.g. Google Calendar).
    """
    if not os.path.exists(token_path):
        print(f"[{caller_tag}] OAuth token not found at {token_path}.")
        return None

    try:
        with open(token_path, "r", encoding="utf-8") as f:
            token_data = json.load(f)
    except Exception as e:
        print(f"[{caller_tag}] Failed to read OAuth token file {token_path}: {e}")
        return None

    stored_scopes = token_data.get("scopes") or []
    if isinstance(stored_scopes, str):
        stored_scopes = stored_scopes.split()
    granted_scopes = set(stored_scopes)

    if not any(required_scope_substring in s for s in granted_scopes):
        print(
            f"[{caller_tag}] OAuth token in {os.path.basename(token_path)} lacks "
            f"'{required_scope_substring}' scope (found: {sorted(granted_scopes)})."
        )
        print("               Run: ./venv/bin/python scripts/setup_google.py --oauth")
        return None

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        # Keep scopes=None so google-auth retains the full scope list from token_data.
        creds = Credentials.from_authorized_user_info(token_data, scopes=None)

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                with open(token_path, "w", encoding="utf-8") as token_file:
                    token_file.write(creds.to_json())
                os.chmod(token_path, 0o600)
                print(f"[{caller_tag}] Refreshed Google OAuth token.")
            except Exception as refresh_err:
                print(f"[{caller_tag}] Failed to refresh OAuth token: {refresh_err}")
                return None

        if creds and creds.valid:
            effective_scopes = set(creds.granted_scopes or creds.scopes or [])
            if not any(required_scope_substring in s for s in effective_scopes):
                print(
                    f"[{caller_tag}] Refreshed OAuth token lacks "
                    f"'{required_scope_substring}' scope (found: {sorted(effective_scopes)})."
                )
                return None
            return creds

        print(f"[{caller_tag}] OAuth credentials are invalid or missing a refresh token.")
        return None
    except Exception as e:
        err_str = str(e)
        if "insufficient" in err_str.lower() or "scope" in err_str.lower():
            print(f"[{caller_tag}] Google '{required_scope_substring}' scope not yet granted in token.json.")
            print("               Run: ./venv/bin/python scripts/setup_google.py --oauth")
        else:
            print(f"[{caller_tag}] OAuth initialization error: {e}")
        return None
