# Tractive Tracker Flask Service

A Flask application that exposes Tractive tracker status information through HTTP endpoints.

## Features

- `/status` endpoint returns tracker details, hardware information, and the latest position report.
- Health check endpoint at `/` for readiness and monitoring.
- HTML login form to supply Tractive credentials per browser session.
- Optional environment-variable configuration for automated deployments.
- Docker Compose setup for quick local orchestration.
- In-memory caching so the last known tracker data remains available if a fresh update fails.

## Authentication Options

### Web Form (default workflow)

1. Start the service (via Docker Compose or locally).
2. Open [http://localhost:8000/login](http://localhost:8000/login) in your browser.
3. Submit your Tractive username and password.
4. Once saved, request the JSON API at `/status`.

Credentials entered through the form are stored only in server memory and are associated with your browser session. Use `/logout` or close the browser session to clear them.

### Environment Variables (automation / headless)

Set the environment variables before starting the service:

