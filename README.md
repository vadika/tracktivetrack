# Tractive Tracker Flask Service

A Flask application that exposes Tractive tracker status information through HTTP endpoints.

## Features

- `/status` endpoint returns all trackers' details, hardware information, position reports, and trackable objects.
- `/summary` endpoint returns simplified tracker information with pet names, coordinates, and status.
- `/live/<tracker_id>` endpoint to control live tracking state (enable/disable real-time location updates).
- Health check endpoint at `/` for readiness and monitoring.
- HTML login form to supply Tractive credentials per browser session.
- Web interface to control live tracking with on/off buttons.
- Docker Compose setup for quick local orchestration.
- In-memory caching so the last known tracker data remains available if a fresh update fails.
- Automatic rate limiting protection (minimum 30 seconds between API requests).

## Authentication

1. Start the service (via Docker Compose or locally).
2. Open [http://localhost:8000](http://localhost:8000) in your browser.
3. Login with your Tractive username and password.
4. After login, you'll see a dashboard with all your trackers showing pet names, battery status, location, and live tracking status.
5. Click on any tracker to access live tracking controls and enable/disable real-time updates.

Credentials are stored only in server memory and associated with your browser session. Use the logout link or `/logout` endpoint to clear them.

## Running the Service

### Local Development

```bash
# Install dependencies
pip install -r requirements.txt

# Run in development mode
python3 main.py
```

The service will start on `http://localhost:5000` (Flask dev server).

### Production (Hypercorn)

```bash
hypercorn main:app --bind 0.0.0.0:8000
```

### Docker Compose

```bash
docker-compose up --build
```

The service will be available at `http://localhost:8000`.

## API Endpoints

### `GET /`
Dashboard page showing all trackers (for authenticated users) or health check (for API clients).

**Browser:** Displays tracker dashboard with pet names, battery status, and links to live tracking controls.

**API Response:**
```json
{"status": "ok"}
```

### `GET /summary`
Returns a simplified summary with essential tracker information for all pets.

**Response:**
```json
[
  {
    "pet_name": "Biba",
    "tracker_id": "RLFDOUTN",
    "model": "TG4XL",
    "coordinates": {
      "latitude": 61.49887,
      "longitude": 23.629791
    },
    "precision_meters": 30,
    "timestamp": 1760767158,
    "battery_percent": 47,
    "status": "OPERATIONAL",
    "live_tracking": null
  },
  {
    "pet_name": "Dysä",
    "tracker_id": "ULFRQHUT",
    "model": "TG4XL",
    "coordinates": {
      "latitude": 61.49887,
      "longitude": 23.629866
    },
    "precision_meters": 30,
    "timestamp": 1760767047,
    "battery_percent": 47,
    "status": "OPERATIONAL",
    "live_tracking": null
  }
]
```

**Fields:**
- `pet_name`: Name of the pet
- `tracker_id`: Hardware ID of the tracker device
- `model`: Tracker model number
- `coordinates`: Current GPS location (latitude/longitude)
- `precision_meters`: Position uncertainty in meters
- `timestamp`: Unix timestamp of the position report
- `battery_percent`: Battery level (0-100)
- `status`: Tracker operational status (e.g., "OPERATIONAL")
- `live_tracking`: Whether live tracking is currently active (boolean or null if not available)

**Error Responses:**
- `401`: Credentials not configured
- `404`: No trackers found for account
- `429`: Rate limit exceeded (returns cached data if available)
- `502`: Failed to retrieve tracker info (returns cached data if available)

**Note:** The API automatically caches responses and returns cached data if less than 30 seconds have passed since the last request, preventing rate limit issues.

### `GET /status`
Returns status for all trackers including device details, hardware info, position reports, and trackable object information.

**Response (success):**
```json
{
  "trackers": [
    {
      "details": {...},
      "hardware_info": {...},
      "position_report": {...}
    }
  ],
  "trackable_objects": [
    {...}
  ],
  "summary": [
    {
      "pet_name": "Biba",
      "tracker_id": "RLFDOUTN",
      "model": "TG4XL",
      "coordinates": {
        "latitude": 61.49887,
        "longitude": 23.629791
      },
      "precision_meters": 30,
      "timestamp": 1760767158,
      "battery_percent": 47,
      "status": "OPERATIONAL",
      "live_tracking": null
    }
  ],
  "metadata": {
    "last_updated": "2025-10-17T12:00:00+00:00",
    "stale": false
  }
}
```

The `summary` field provides quick access to essential tracker information: pet name, tracker ID, model, coordinates, precision, timestamp, battery level, and operational status.

**Error Responses:**
- `401`: Credentials not configured
- `404`: No trackers found for account
- `429`: Rate limit exceeded (returns cached data if available with `stale: true`)
- `502`: Failed to retrieve tracker info (returns cached data if available with `stale: true`)

**Note:** The API automatically caches responses and returns cached data if less than 30 seconds have passed since the last request, preventing rate limit issues.

### `GET /login`
Displays login form in browser.

### `POST /login`
Submit Tractive credentials via HTML form or JSON API.

**HTML Form Submission:**
- Content-Type: `application/x-www-form-urlencoded`
- Form fields: `username`, `password`
- Returns: Redirect to login page with success message

**JSON API Submission:**
```bash
curl -X POST http://localhost:8000/login \
  -H "Content-Type: application/json" \
  -d '{"username": "you@example.com", "password": "your-password"}'
```

**Request Body (JSON):**
```json
{
  "username": "you@example.com",
  "password": "your-password"
}
```

**Response (JSON):**
```json
{
  "status": "success",
  "message": "Credentials saved successfully."
}
```

**Error Response:**
- `400`: Missing username or password

### `GET /logout`
Clears stored credentials and redirects to login.

### `GET /live/<tracker_id>`
Displays live tracking control page for the specified tracker.

**Parameters:**
- `tracker_id`: Hardware ID of the tracker (e.g., `RLFDOUTN`)

### `POST /live/<tracker_id>`
Enable or disable live tracking for a specific tracker via HTML form or JSON API.

**HTML Form Submission:**
- Form field: `active` with value `"true"` or `"false"`
- Returns: Redirect to control page with success message

**JSON API Submission:**
```bash
# Enable live tracking
curl -X POST http://localhost:8000/live/RLFDOUTN \
  -H "Content-Type: application/json" \
  -d '{"active": true}'

# Disable live tracking
curl -X POST http://localhost:8000/live/RLFDOUTN \
  -H "Content-Type: application/json" \
  -d '{"active": false}'
```

**Request Body (JSON):**
```json
{
  "active": true
}
```

**Response (JSON):**
```json
{
  "tracker_id": "RLFDOUTN",
  "live_tracking": true,
  "message": "Live tracking enabled for tracker RLFDOUTN"
}
```

**Error Responses:**
- `400`: Missing 'active' field
- `401`: Credentials not configured
- `404`: Tracker not found
- `502`: Failed to set live tracking state

## Requirements

- Python 3.11+
- Flask 3.0+
- aiotractive 0.4.0+
- hypercorn 0.15.0+

