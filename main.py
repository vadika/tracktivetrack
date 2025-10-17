import os
from typing import Any, Dict, Optional

from flask import Flask, jsonify, abort
from aiotractive import Tractive

app = Flask(__name__)


def _get_credentials() -> Dict[str, str]:
    """
    Retrieve Tractive credentials from environment variables.

    Raises:
        RuntimeError: If the username or password is not configured.
    """
    username = os.environ.get("TRACTIVE_USERNAME")
    password = os.environ.get("TRACTIVE_PASSWORD")

    if not username or not password:
        raise RuntimeError(
            "Tractive credentials are not configured. "
            "Set TRACTIVE_USERNAME and TRACTIVE_PASSWORD environment variables."
        )

    return {"username": username, "password": password}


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


@app.get("/")
def health_check():
    return jsonify({"status": "ok"})


@app.get("/status")
async def tracker_status():
    try:
        data = await _collect_status()
    except RuntimeError as exc:
        abort(500, description=str(exc))
    except LookupError as exc:
        abort(404, description=str(exc))
    except Exception as exc:  # noqa: BLE001
        abort(502, description=f"Failed to retrieve tracker information: {exc}")

    return jsonify(data)


if __name__ == "__main__":
    app.run(debug=True)
