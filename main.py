import asyncio
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from flask import (
    Flask,
    jsonify,
    abort,
    render_template,
    request,
    redirect,
    url_for,
    session,
)
from aiotractive import Tractive


class CredentialsNotConfiguredError(RuntimeError):
    """Raised when tracker credentials are not available."""


app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or "dev-secret-change-me"

_CREDENTIAL_STORE: Dict[str, Dict[str, str]] = {}
_STATUS_CACHE: Dict[str, Any] = {"data": None, "updated_at": None}


def _store_credentials(username: str, password: str) -> None:
    _clear_credentials()
    credential_id = str(uuid4())
    _CREDENTIAL_STORE[credential_id] = {"username": username, "password": password}
    session["credential_id"] = credential_id


def _clear_credentials() -> None:
    credential_id = session.pop("credential_id", None)
    if credential_id:
        _CREDENTIAL_STORE.pop(credential_id, None)


def _get_credentials() -> Dict[str, str]:
    """
    Retrieve Tractive credentials from the user session or environment variables.

    Raises:
        CredentialsNotConfiguredError: If credentials are unavailable.
    """
    credential_id = session.get("credential_id")
    if credential_id:
        credentials = _CREDENTIAL_STORE.get(credential_id)
        if credentials:
            return credentials
        session.pop("credential_id", None)

    username = os.environ.get("TRACTIVE_USERNAME")
    password = os.environ.get("TRACTIVE_PASSWORD")

    if username and password:
        return {"username": username, "password": password}

    raise CredentialsNotConfiguredError(
        "Tractive credentials are not configured. Authenticate via the /login form "
        "or set the TRACTIVE_USERNAME and TRACTIVE_PASSWORD environment variables."
    )


def _update_status_cache(data: Dict[str, Any]) -> None:
    _STATUS_CACHE["data"] = data
    _STATUS_CACHE["updated_at"] = datetime.now(timezone.utc)


def _build_status_payload(data: Dict[str, Any], stale: bool) -> Dict[str, Any]:
    updated_at = _STATUS_CACHE.get("updated_at")
    metadata = {
        "last_updated": updated_at.isoformat() if updated_at else None,
        "stale": stale,
    }
    payload = dict(data)
    payload["metadata"] = metadata
    return payload


async def _collect_status() -> Dict[str, Any]:
    """
    Gather tracker, hardware, position, and trackable object details.

    Returns:
        A dictionary containing tracker-related information.

    Raises:
        LookupError: If no trackers are associated with the account.
    """
    credentials = _get_credentials()

    async with Tractive(credentials["username"], credentials["password"]) as client:
        trackers = await client.trackers()
        if not trackers:
            raise LookupError("No trackers found for this account.")

        tracker = trackers[0]

        tracker_details = await tracker.details()
        tracker_hw_info = await tracker.hw_info()
        tracker_pos_report = await tracker.pos_report()

        trackable_objects = await client.trackable_objects()
        first_object_details: Optional[Dict[str, Any]] = None

        if trackable_objects:
            first_object = trackable_objects[0]
            first_object_details = await first_object.details()

        return {
            "tracker": {
                "details": tracker_details,
                "hardware_info": tracker_hw_info,
                "position_report": tracker_pos_report,
            },
            "trackable_object": first_object_details,
        }


@app.route("/login", methods=["GET", "POST"])
def login():
    error: Optional[str] = None
    success = request.args.get("success") == "1"

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if not username or not password:
            error = "Both username and password are required."
        else:
            _store_credentials(username, password)
            return redirect(url_for("login", success="1"))

    return render_template("login.html", error=error, success=success)


@app.get("/logout")
def logout():
    _clear_credentials()
    return redirect(url_for("login"))


@app.get("/")
def health_check():
    return jsonify({"status": "ok"})


@app.get("/status")
def tracker_status():
    try:
        fresh_data = asyncio.run(_collect_status())
    except CredentialsNotConfiguredError as exc:
        abort(401, description=str(exc))
    except LookupError as exc:
        abort(404, description=str(exc))
    except Exception as exc:  # noqa: BLE001
        cached_data = _STATUS_CACHE.get("data")
        if cached_data is not None:
            payload = _build_status_payload(cached_data, stale=True)
            return jsonify(payload)
        abort(502, description=f"Failed to retrieve tracker information: {exc}")

    _update_status_cache(fresh_data)
    payload = _build_status_payload(fresh_data, stale=False)
    return jsonify(payload)


if __name__ == "__main__":
    app.run(debug=True)
