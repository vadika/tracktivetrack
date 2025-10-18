import asyncio
import logging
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


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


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
    Retrieve Tractive credentials from the user session.

    Raises:
        CredentialsNotConfiguredError: If credentials are unavailable.
    """
    credential_id = session.get("credential_id")
    if credential_id:
        credentials = _CREDENTIAL_STORE.get(credential_id)
        if credentials:
            return credentials
        session.pop("credential_id", None)

    raise CredentialsNotConfiguredError(
        "Tractive credentials are not configured. Please authenticate via the /login form."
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


def _extract_summary(data: Dict[str, Any]) -> list[Dict[str, Any]]:
    """
    Extract pet name, tracker ID, and current coordinates from tracker data.
    
    Returns:
        List of dictionaries containing pet_name, tracker_id, and coordinates.
    """
    summary = []
    
    # Create mapping of device_id to pet details
    device_to_pet = {}
    for obj in data.get("trackable_objects", []):
        device_id = obj.get("device_id")
        pet_name = obj.get("details", {}).get("name")
        if device_id and pet_name:
            device_to_pet[device_id] = pet_name
    
    # Extract tracker info
    for tracker in data.get("trackers", []):
        details = tracker.get("details", {})
        tracker_id = details.get("hw_id")
        position_report = tracker.get("position_report", {})
        hardware_info = tracker.get("hardware_info", {})
        
        latlong = position_report.get("latlong")
        pos_uncertainty = position_report.get("pos_uncertainty")
        timestamp = position_report.get("time")
        battery_level = hardware_info.get("battery_level")
        state = details.get("state")
        model_number = details.get("model_number")
        
        if tracker_id and latlong:
            summary.append({
                "pet_name": device_to_pet.get(tracker_id, "Unknown"),
                "tracker_id": tracker_id,
                "model": model_number,
                "coordinates": {
                    "latitude": latlong[0],
                    "longitude": latlong[1]
                },
                "precision_meters": pos_uncertainty,
                "timestamp": timestamp,
                "battery_percent": battery_level,
                "status": state
            })
    
    return summary


async def _collect_status() -> Dict[str, Any]:
    """
    Gather tracker, hardware, position, and trackable object details.

    Returns:
        A dictionary containing tracker-related information for all trackers.

    Raises:
        LookupError: If no trackers are associated with the account.
    """
    credentials = _get_credentials()

    async with Tractive(credentials["username"], credentials["password"]) as client:
        trackers = await client.trackers()
        if not trackers:
            raise LookupError("No trackers found for this account.")

        tracker_data = []
        for tracker in trackers:
            tracker_details = await tracker.details()
            tracker_hw_info = await tracker.hw_info()
            tracker_pos_report = await tracker.pos_report()
            
            tracker_data.append({
                "details": tracker_details,
                "hardware_info": tracker_hw_info,
                "position_report": tracker_pos_report,
            })

        trackable_objects = await client.trackable_objects()
        trackable_objects_data = []

        for trackable_obj in trackable_objects:
            obj_details = await trackable_obj.details()
            trackable_objects_data.append(obj_details)

        return {
            "trackers": tracker_data,
            "trackable_objects": trackable_objects_data,
        }


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        # Check if it's an API call (JSON) or form submission
        is_json = request.is_json
        
        if is_json:
            # Handle JSON API request
            data = request.get_json()
            username = data.get("username", "").strip() if data else ""
            password = data.get("password", "") if data else ""
            
            if not username or not password:
                logger.warning("API login attempt with missing credentials")
                abort(400, description="Both username and password are required.")
            
            logger.info(f"Storing credentials for user (API): {username}")
            _store_credentials(username, password)
            return jsonify({"status": "success", "message": "Credentials saved successfully."})
        else:
            # Handle HTML form submission
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            error: Optional[str] = None
            
            if not username or not password:
                logger.warning("Login attempt with missing credentials")
                error = "Both username and password are required."
            else:
                logger.info(f"Storing credentials for user: {username}")
                _store_credentials(username, password)
                return redirect(url_for("login", success="1"))
            
            success = False
            return render_template("login.html", error=error, success=success)
    
    # GET request - show login form
    logger.info("Login page accessed")
    success = request.args.get("success") == "1"
    return render_template("login.html", error=None, success=success)


@app.get("/logout")
def logout():
    logger.info("User logged out")
    _clear_credentials()
    return redirect(url_for("login"))


@app.get("/")
def health_check():
    logger.debug("Health check requested")
    return jsonify({"status": "ok"})


@app.get("/summary")
def tracker_summary():
    logger.info("Summary endpoint requested")
    try:
        fresh_data = asyncio.run(_collect_status())
        summary = _extract_summary(fresh_data)
        logger.info(f"Successfully generated summary for {len(summary)} tracker(s)")
        return jsonify(summary)
    except CredentialsNotConfiguredError as exc:
        logger.error(f"Credentials not configured: {exc}")
        abort(401, description=str(exc))
    except LookupError as exc:
        logger.error(f"Tracker lookup failed: {exc}")
        abort(404, description=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Failed to retrieve tracker data: {exc}", exc_info=True)
        cached_data = _STATUS_CACHE.get("data")
        if cached_data is not None:
            logger.warning("Returning stale cached summary due to error")
            summary = _extract_summary(cached_data)
            return jsonify(summary)
        abort(502, description=f"Failed to retrieve tracker information: {exc}")


@app.get("/status")
def tracker_status():
    logger.info("Status endpoint requested")
    try:
        fresh_data = asyncio.run(_collect_status())
        tracker_count = len(fresh_data.get("trackers", []))
        logger.info(f"Successfully retrieved data for {tracker_count} tracker(s)")
    except CredentialsNotConfiguredError as exc:
        logger.error(f"Credentials not configured: {exc}")
        abort(401, description=str(exc))
    except LookupError as exc:
        logger.error(f"Tracker lookup failed: {exc}")
        abort(404, description=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Failed to retrieve tracker data: {exc}", exc_info=True)
        cached_data = _STATUS_CACHE.get("data")
        if cached_data is not None:
            logger.warning("Returning stale cached data due to error")
            payload = _build_status_payload(cached_data, stale=True)
            payload["summary"] = _extract_summary(cached_data)
            return jsonify(payload)
        abort(502, description=f"Failed to retrieve tracker information: {exc}")

    _update_status_cache(fresh_data)
    payload = _build_status_payload(fresh_data, stale=False)
    payload["summary"] = _extract_summary(fresh_data)
    return jsonify(payload)


if __name__ == "__main__":
    app.run(debug=True)
