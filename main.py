import asyncio
import logging
import os
import threading
from datetime import datetime, timezone, timedelta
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
from aiohttp.client_exceptions import ClientResponseError
import aiohttp
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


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
_MIN_REQUEST_INTERVAL = timedelta(seconds=30)  # Minimum 30 seconds between API requests

# Event stream cache - stores real-time data from events
_EVENT_CACHE: Dict[str, Dict[str, Any]] = {}  # tracker_id -> latest event data
_EVENT_STREAM_TASK: Optional[asyncio.Task] = None
_EVENT_LOOP: Optional[asyncio.AbstractEventLoop] = None
_EVENT_STREAM_CREDENTIALS: Optional[Dict[str, str]] = None  # Credentials for background event stream

# CalTopo configuration
CALTOPO_API_BASE = os.environ.get("CALTOPO_API_BASE", "https://caltopo.com/api/v1/position/report")
_CALTOPO_ENABLED: Dict[str, bool] = {}  # tracker_id -> enabled status

# Kartahimmeli configuration
KARTAHIMMELI_API_URL = "https://europe-west1-big-rex-258515.cloudfunctions.net/test-tracker2"
KARTAHIMMELI_API_KEY = os.environ.get("KARTAHIMMELI_API_KEY", "")
_KARTAHIMMELI_ENABLED: Dict[str, bool] = {}  # tracker_id -> enabled status
_KARTAHIMMELI_QUEUE: Dict[str, list] = {}  # tracker_id -> list of location points
_KARTAHIMMELI_LAST_SENT: Dict[str, datetime] = {}  # tracker_id -> last send time


def _store_credentials(username: str, password: str) -> None:
    _clear_credentials()
    credential_id = str(uuid4())
    _CREDENTIAL_STORE[credential_id] = {"username": username, "password": password}
    session["credential_id"] = credential_id


def _clear_credentials() -> None:
    credential_id = session.pop("credential_id", None)
    if credential_id:
        _CREDENTIAL_STORE.pop(credential_id, None)
    
    # Stop event stream when credentials are cleared
    _stop_event_stream()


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


async def _post_to_kartahimmeli(tracker_id: str) -> None:
    """Batch post location updates to Kartahimmeli API."""
    if not KARTAHIMMELI_API_KEY:
        logger.warning("KARTAHIMMELI_API_KEY not configured, skipping post")
        return
    
    if tracker_id not in _KARTAHIMMELI_QUEUE or not _KARTAHIMMELI_QUEUE[tracker_id]:
        return
    
    # Get all queued points
    locations = _KARTAHIMMELI_QUEUE[tracker_id].copy()
    _KARTAHIMMELI_QUEUE[tracker_id] = []
    
    payload = {
        "apiv": 1,
        "IMEI": tracker_id,
        "locations": locations
    }
    
    headers = {
        "Api-Key": KARTAHIMMELI_API_KEY,
        "Content-Type": "application/json"
    }
    
    logger.info(f"Posting to Kartahimmeli for {tracker_id}: {payload}")
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(KARTAHIMMELI_API_URL, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as response:
                if response.status == 200:
                    logger.info(f"Posted {len(locations)} location(s) to Kartahimmeli for {tracker_id}")
                else:
                    response_text = await response.text()
                    logger.warning(f"Kartahimmeli API returned {response.status}: {response_text}")
                    # Re-queue points on error
                    if tracker_id not in _KARTAHIMMELI_QUEUE:
                        _KARTAHIMMELI_QUEUE[tracker_id] = []
                    _KARTAHIMMELI_QUEUE[tracker_id].extend(locations)
    except asyncio.TimeoutError:
        logger.warning(f"Kartahimmeli API timeout for {tracker_id}")
        # Re-queue points on timeout
        if tracker_id not in _KARTAHIMMELI_QUEUE:
            _KARTAHIMMELI_QUEUE[tracker_id] = []
        _KARTAHIMMELI_QUEUE[tracker_id].extend(locations)
    except Exception as exc:
        logger.error(f"Failed to post to Kartahimmeli for {tracker_id}: {exc}")
        # Re-queue points on error
        if tracker_id not in _KARTAHIMMELI_QUEUE:
            _KARTAHIMMELI_QUEUE[tracker_id] = []
        _KARTAHIMMELI_QUEUE[tracker_id].extend(locations)


async def _post_to_caltopo(tracker_id: str, lat: float, lng: float) -> None:
    """Post position update to CalTopo API."""
    url = f"{CALTOPO_API_BASE}/{tracker_id}"
    params = {
        "id": "1",
        "lat": lat,
        "lng": lng
    }
    
    # Build full URL for logging
    param_str = "&".join(f"{k}={v}" for k, v in params.items())
    full_url = f"{url}?{param_str}"
    logger.info(f"Posting to CalTopo: {full_url}")
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=5)) as response:
                if response.status == 200:
                    logger.info(f"CalTopo API success for {tracker_id}")
                else:
                    logger.warning(f"CalTopo API returned {response.status} for {tracker_id}")
    except asyncio.TimeoutError:
        logger.warning(f"CalTopo API timeout for {tracker_id}")
    except Exception as exc:
        logger.error(f"Failed to post to CalTopo for {tracker_id}: {exc}")


def _update_event_cache(event: Dict[str, Any]) -> None:
    """Update event cache with real-time tracker data."""
    # Events can use either tracker_id or device_id
    tracker_id = event.get("tracker_id") or event.get("device_id")
    if not tracker_id:
        logger.warning(f"Event has no tracker_id or device_id: {event}")
        return
    
    if tracker_id not in _EVENT_CACHE:
        _EVENT_CACHE[tracker_id] = {}
    
    # Merge event data into cache
    cached_data = _EVENT_CACHE[tracker_id]
    
    # Handle failure/error events
    message_type = event.get("message")
    if message_type in ["start_failed", "command_failed"]:
        error_reason = event.get("cancellation_reason") or event.get("reason")
        command_type = event.get("command_type")
        logger.error(f"Command failed for tracker {tracker_id}: {command_type} - {error_reason}")
        
        # Store error information
        cached_data["last_error"] = {
            "message": message_type,
            "command": command_type,
            "reason": error_reason,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
        
        # If live tracking failed, update status to reflect failure
        if command_type == "MSG_S2D_LIVE_TRACKING_MODE":
            if "live_tracking" not in cached_data:
                cached_data["live_tracking"] = {}
            cached_data["live_tracking"]["pending"] = False
            cached_data["live_tracking"]["active"] = False
            logger.info(f"Live tracking failed for {tracker_id}: {error_reason}")
    
    # Update position if present
    if "position" in event:
        cached_data["position"] = event["position"]
        cached_data["position_updated_at"] = datetime.now(timezone.utc)
        
        # Forward position to CalTopo if enabled for this tracker
        if _CALTOPO_ENABLED.get(tracker_id, False):
            position = event["position"]
            if "latlong" in position and len(position["latlong"]) >= 2:
                lat, lng = position["latlong"][0], position["latlong"][1]
                # Schedule CalTopo update (don't await to avoid blocking event processing)
                if _EVENT_LOOP:
                    _EVENT_LOOP.create_task(_post_to_caltopo(tracker_id, lat, lng))
        
        # Queue position for Kartahimmeli if enabled
        if _KARTAHIMMELI_ENABLED.get(tracker_id, False):
            position = event["position"]
            if "latlong" in position and len(position["latlong"]) >= 2:
                lat, lng = position["latlong"][0], position["latlong"][1]
                timestamp_ms = position.get("sensor_used", {}).get("time")
                if not timestamp_ms:
                    # Use current time if no timestamp in event
                    timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                
                # Build location point
                location_point = {
                    "UtimeMs": timestamp_ms,
                    "Lon": lng,
                    "Lat": lat,
                    "sp": position.get("speed", 0),
                    "hd": position.get("course", 0),
                    "sat": 0,  # Not available from Tractive events
                    "bt": event.get("hardware", {}).get("battery_level", 0) if "hardware" in event else 0,
                    "chg": event.get("hardware", {}).get("charging_state") == "CHARGING" if "hardware" in event else False
                }
                
                # Initialize queue if needed
                if tracker_id not in _KARTAHIMMELI_QUEUE:
                    _KARTAHIMMELI_QUEUE[tracker_id] = []
                
                # Add to queue
                _KARTAHIMMELI_QUEUE[tracker_id].append(location_point)
                
                # Check if we should send (at least 20 seconds since last send)
                now = datetime.now(timezone.utc)
                last_sent = _KARTAHIMMELI_LAST_SENT.get(tracker_id)
                
                if not last_sent or (now - last_sent).total_seconds() >= 20:
                    _KARTAHIMMELI_LAST_SENT[tracker_id] = now
                    if _EVENT_LOOP:
                        _EVENT_LOOP.create_task(_post_to_kartahimmeli(tracker_id))
    
    # Update hardware info if present
    if "hardware" in event:
        cached_data["hardware"] = event["hardware"]
        cached_data["hardware_updated_at"] = datetime.now(timezone.utc)
    
    # Update live tracking status if present
    if "live_tracking" in event:
        cached_data["live_tracking"] = event["live_tracking"]
        cached_data["live_tracking_updated_at"] = datetime.now(timezone.utc)
        logger.info(f"Live tracking status updated for {tracker_id}: active={event['live_tracking'].get('active')}, pending={event['live_tracking'].get('pending')}")
    
    # Update buzzer control if present
    if "buzzer_control" in event:
        cached_data["buzzer_control"] = event["buzzer_control"]
    
    # Update LED control if present
    if "led_control" in event:
        cached_data["led_control"] = event["led_control"]
    
    cached_data["last_event_at"] = datetime.now(timezone.utc)
    
    logger.debug(f"Updated event cache for tracker {tracker_id}")


def _build_status_payload(data: Dict[str, Any], stale: bool) -> Dict[str, Any]:
    updated_at = _STATUS_CACHE.get("updated_at")
    metadata = {
        "last_updated": updated_at.isoformat() if updated_at else None,
        "stale": stale,
    }
    payload = dict(data)
    payload["metadata"] = metadata
    return payload


def _get_caltopo_status(tracker_id: str) -> bool:
    """Get CalTopo forwarding status for a tracker."""
    return _CALTOPO_ENABLED.get(tracker_id, False)


def _set_caltopo_status(tracker_id: str, enabled: bool) -> None:
    """Set CalTopo forwarding status for a tracker."""
    _CALTOPO_ENABLED[tracker_id] = enabled
    logger.info(f"CalTopo forwarding {'enabled' if enabled else 'disabled'} for {tracker_id}")


def _get_kartahimmeli_status(tracker_id: str) -> bool:
    """Get Kartahimmeli forwarding status for a tracker."""
    return _KARTAHIMMELI_ENABLED.get(tracker_id, False)


def _set_kartahimmeli_status(tracker_id: str, enabled: bool) -> None:
    """Set Kartahimmeli forwarding status for a tracker."""
    _KARTAHIMMELI_ENABLED[tracker_id] = enabled
    if not enabled and tracker_id in _KARTAHIMMELI_QUEUE:
        # Clear queue when disabling
        _KARTAHIMMELI_QUEUE[tracker_id] = []
    logger.info(f"Kartahimmeli forwarding {'enabled' if enabled else 'disabled'} for {tracker_id}")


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
        live_tracking = tracker.get("live_tracking")
        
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
                "status": state,
                "live_tracking": live_tracking,
                "caltopo_enabled": _get_caltopo_status(tracker_id),
                "kartahimmeli_enabled": _get_kartahimmeli_status(tracker_id)
            })
    
    return summary


async def _event_stream_listener(username: str, password: str) -> None:
    """Background task that continuously listens to the event stream and updates cache."""
    global _EVENT_CACHE, _STATUS_CACHE
    retry_delay = 5
    max_retry_delay = 60
    first_connection = True
    
    while True:
        try:
            logger.info("Event stream listener connecting...")
            
            async with Tractive(username, password) as client:
                logger.info("Event stream connected successfully")
                retry_delay = 5  # Reset delay on successful connection
                
                # On first connection, fetch tracker details to populate cache
                if first_connection:
                    try:
                        trackers = await client.trackers()
                        trackable_objects = await client.trackable_objects()
                        
                        tracker_data = []
                        for tracker in trackers:
                            tracker_details = await tracker.details()
                            tracker_data.append({"details": tracker_details})
                        
                        trackable_objects_data = []
                        for obj in trackable_objects:
                            obj_details = await obj.details()
                            trackable_objects_data.append(obj_details)
                        
                        initial_data = {
                            "trackers": tracker_data,
                            "trackable_objects": trackable_objects_data
                        }
                        _STATUS_CACHE["data"] = initial_data
                        _STATUS_CACHE["updated_at"] = datetime.now(timezone.utc)
                        logger.info("Initial tracker data loaded from event stream connection")
                        first_connection = False
                    except Exception as exc:
                        logger.warning(f"Failed to load initial tracker data: {exc}")
                
                async for event in client.events():
                    tracker_id = event.get('tracker_id') or event.get('device_id')
                    event_msg = event.get('message', 'unknown')
                    logger.info(f"Event received for tracker {tracker_id} (type: {event_msg}): {event}")
                    _update_event_cache(event)
                    
        except asyncio.CancelledError:
            logger.info("Event stream cancelled")
            break
        except Exception as exc:
            logger.warning(f"Event stream disconnected: {type(exc).__name__}")
            logger.debug(f"Event stream error details: {exc}", exc_info=True)
            
            # Exponential backoff with max delay
            logger.info(f"Reconnecting event stream in {retry_delay}s...")
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, max_retry_delay)


def _start_event_stream(username: str, password: str) -> None:
    """Start the background event stream listener in a separate thread."""
    global _EVENT_STREAM_TASK, _EVENT_LOOP, _EVENT_STREAM_CREDENTIALS
    
    if _EVENT_STREAM_TASK and not _EVENT_STREAM_TASK.done():
        logger.debug("Event stream already running")
        return
    
    # Store credentials for the background task
    _EVENT_STREAM_CREDENTIALS = {"username": username, "password": password}
    
    # Create a new event loop in a background thread
    def run_event_loop():
        global _EVENT_LOOP, _EVENT_STREAM_TASK
        _EVENT_LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_EVENT_LOOP)
        _EVENT_STREAM_TASK = _EVENT_LOOP.create_task(_event_stream_listener(username, password))
        logger.info("Event stream task created")
        _EVENT_LOOP.run_forever()
    
    thread = threading.Thread(target=run_event_loop, daemon=True)
    thread.start()
    logger.info("Event stream thread started")


def _stop_event_stream() -> None:
    """Stop the background event stream listener."""
    global _EVENT_STREAM_TASK, _EVENT_LOOP, _EVENT_CACHE, _EVENT_STREAM_CREDENTIALS
    
    if _EVENT_STREAM_TASK:
        if _EVENT_LOOP and _EVENT_LOOP.is_running():
            _EVENT_LOOP.call_soon_threadsafe(_EVENT_STREAM_TASK.cancel)
            _EVENT_LOOP.call_soon_threadsafe(_EVENT_LOOP.stop)
        _EVENT_STREAM_TASK = None
        _EVENT_LOOP = None
        _EVENT_CACHE.clear()
        _EVENT_STREAM_CREDENTIALS = None
        logger.info("Event stream stopped")


async def _set_live_tracking(tracker_id: str, active: bool) -> Dict[str, Any]:
    """
    Set live tracking state for a specific tracker.
    
    Args:
        tracker_id: Hardware ID of the tracker
        active: True to enable live tracking, False to disable
        
    Returns:
        Dictionary with tracker_id, live_tracking status, and message
        
    Raises:
        LookupError: If tracker with given ID is not found
    """
    credentials = _get_credentials()
    
    async with Tractive(credentials["username"], credentials["password"]) as client:
        trackers = await client.trackers()
        if not trackers:
            raise LookupError("No trackers found for this account.")
        
        # Find the specific tracker
        tracker = None
        for t in trackers:
            details = await t.details()
            if details.get("hw_id") == tracker_id:
                tracker = t
                break
        
        if tracker is None:
            raise LookupError(f"Tracker '{tracker_id}' not found.")
        
        # Set live tracking
        await tracker.set_live_tracking_active(active)
        
        # Event stream will automatically receive the status update
        # No need to clear cache - it will be updated when event arrives
        logger.info(f"Live tracking command sent for {tracker_id}, waiting for event stream update")
        
        return {
            "tracker_id": tracker_id,
            "live_tracking": active,
            "message": f"Live tracking {'enabled' if active else 'disabled'} for tracker {tracker_id}"
        }


async def _initial_data_fetch() -> Dict[str, Any]:
    """
    Perform initial fetch of tracker details and trackable objects.
    This is called once during login to populate basic tracker info.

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
            
            tracker_data.append({
                "details": tracker_details,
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


def _build_status_from_caches() -> Optional[Dict[str, Any]]:
    """
    Build status data by combining static cache (_STATUS_CACHE) with real-time event data (_EVENT_CACHE).
    
    Returns:
        Combined status dict or None if no data available.
    """
    static_data = _STATUS_CACHE.get("data")
    if not static_data:
        return None
    
    # Create a copy of static data
    result = dict(static_data)
    
    # Merge event cache data into tracker data
    if "trackers" in result:
        for tracker in result["trackers"]:
            tracker_id = tracker.get("details", {}).get("_id")
            if tracker_id and tracker_id in _EVENT_CACHE:
                event_data = _EVENT_CACHE[tracker_id]
                
                # Add/update position from events
                if "position" in event_data:
                    tracker["position_report"] = event_data["position"]
                
                # Add/update hardware from events
                if "hardware" in event_data:
                    tracker["hardware_info"] = event_data["hardware"]
                
                # Add/update live tracking from events
                if "live_tracking" in event_data:
                    tracker["live_tracking"] = event_data["live_tracking"]
    
    return result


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
            
            # Start event stream (will do initial authentication)
            # Don't do initial data fetch to avoid double authentication
            try:
                _start_event_stream(username, password)
                logger.info("Event stream started, waiting for initial data from events")
            except Exception as exc:
                logger.error(f"Failed to start event stream: {exc}", exc_info=True)
                abort(502, description=f"Failed to start event stream: {exc}")
            
            return jsonify({"status": "success", "message": "Credentials saved successfully.", "redirect": url_for("index")})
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
                
                # Start event stream (will do initial authentication)
                # Don't do initial data fetch to avoid double authentication
                try:
                    _start_event_stream(username, password)
                    logger.info("Event stream started, waiting for initial data from events")
                    return redirect(url_for("index"))
                except Exception as exc:
                    logger.error(f"Failed to start event stream: {exc}", exc_info=True)
                    error = f"Failed to start event stream: {exc}"
            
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


@app.route("/caltopo/<tracker_id>/toggle", methods=["POST"])
def toggle_caltopo(tracker_id: str):
    """Toggle CalTopo forwarding for a specific tracker."""
    try:
        data = request.get_json()
        enabled = data.get("enabled", False) if data else False
        
        _set_caltopo_status(tracker_id, bool(enabled))
        
        return jsonify({
            "status": "success",
            "tracker_id": tracker_id,
            "caltopo_enabled": bool(enabled)
        })
    except Exception as exc:
        logger.error(f"Failed to toggle CalTopo for {tracker_id}: {exc}", exc_info=True)
        abort(500, description=f"Failed to toggle CalTopo: {exc}")


@app.route("/kartahimmeli/<tracker_id>/toggle", methods=["POST"])
def toggle_kartahimmeli(tracker_id: str):
    """Toggle Kartahimmeli forwarding for a specific tracker."""
    try:
        data = request.get_json()
        enabled = data.get("enabled", False) if data else False
        
        _set_kartahimmeli_status(tracker_id, bool(enabled))
        
        return jsonify({
            "status": "success",
            "tracker_id": tracker_id,
            "kartahimmeli_enabled": bool(enabled)
        })
    except Exception as exc:
        logger.error(f"Failed to toggle Kartahimmeli for {tracker_id}: {exc}", exc_info=True)
        abort(500, description=f"Failed to toggle Kartahimmeli: {exc}")


@app.route("/live/<tracker_id>", methods=["GET", "POST"])
def live_tracking(tracker_id: str):
    if request.method == "POST":
        # Handle API call to set live tracking state
        is_json = request.is_json
        
        if is_json:
            # JSON API request
            data = request.get_json()
            active = data.get("active") if data else None
            
            if active is None:
                abort(400, description="Missing 'active' field (true/false)")
            
            try:
                logger.info(f"Setting live tracking for {tracker_id} to {active}")
                result = asyncio.run(_set_live_tracking(tracker_id, bool(active)))
                return jsonify(result)
            except CredentialsNotConfiguredError as exc:
                logger.error(f"Credentials not configured: {exc}")
                abort(401, description=str(exc))
            except LookupError as exc:
                logger.error(f"Tracker not found: {exc}")
                abort(404, description=str(exc))
            except Exception as exc:
                logger.error(f"Failed to set live tracking: {exc}", exc_info=True)
                abort(502, description=f"Failed to set live tracking: {exc}")
        else:
            # HTML form submission
            active = request.form.get("active") == "true"
            
            try:
                logger.info(f"Setting live tracking for {tracker_id} to {active}")
                result = asyncio.run(_set_live_tracking(tracker_id, active))
                return redirect(url_for("live_tracking", tracker_id=tracker_id, success="1"))
            except CredentialsNotConfiguredError:
                return redirect(url_for("login"))
            except LookupError as exc:
                return render_template("live.html", tracker_id=tracker_id, error=str(exc))
            except Exception as exc:
                logger.error(f"Failed to set live tracking: {exc}", exc_info=True)
                return render_template("live.html", tracker_id=tracker_id, error=str(exc))
    
    # GET request - show live tracking control page
    logger.info(f"Live tracking control page accessed for {tracker_id}")
    success = request.args.get("success") == "1"
    return render_template("live.html", tracker_id=tracker_id, success=success, error=None)


@app.get("/")
def index():
    """Dashboard showing all trackers or health check for API clients."""
    # Check if user is authenticated
    credential_id = session.get("credential_id")
    if not credential_id or credential_id not in _CREDENTIAL_STORE:
        # Not authenticated - return JSON health check for API clients
        # or redirect to login for browsers
        if request.accept_mimetypes.best == "application/json":
            logger.debug("Health check requested")
            return jsonify({"status": "ok"})
        return redirect(url_for("login"))
    
    # Authenticated - show dashboard
    logger.info("Dashboard requested")
    try:
        # Build status from combined caches
        combined_data = _build_status_from_caches()
        
        if combined_data:
            summary = _extract_summary(combined_data)
            return render_template("dashboard.html", trackers=summary)
        else:
            return render_template("dashboard.html", trackers=[], error="No tracker data available. Please wait for event stream to connect.")
    
    except Exception as exc:
        logger.error(f"Dashboard error: {exc}", exc_info=True)
        return render_template("dashboard.html", trackers=[], error=str(exc))





@app.get("/summary")
def tracker_summary():
    logger.info("Summary endpoint requested")
    
    # Build status from combined caches
    combined_data = _build_status_from_caches()
    
    if combined_data:
        summary = _extract_summary(combined_data)
        logger.info(f"Successfully generated summary for {len(summary)} tracker(s)")
        return jsonify(summary)
    else:
        abort(503, description="Tracker data not yet available. Please wait for event stream to initialize.")


@app.get("/status")
def tracker_status():
    logger.info("Status endpoint requested")
    
    # Build status from combined caches
    combined_data = _build_status_from_caches()
    
    if combined_data:
        tracker_count = len(combined_data.get("trackers", []))
        logger.info(f"Successfully retrieved data for {tracker_count} tracker(s)")
        payload = _build_status_payload(combined_data, stale=False)
        payload["summary"] = _extract_summary(combined_data)
        return jsonify(payload)
    else:
        abort(503, description="Tracker data not yet available. Please wait for event stream to initialize.")


if __name__ == "__main__":
    app.run(debug=True)
