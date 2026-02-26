# AGENTS.md

## Commands
- **Run locally**: `python3 main.py` (dev mode) or `hypercorn main:app --bind 0.0.0.0:8000`
- **Run with Docker**: `docker-compose up --build`
- **Install dependencies**: `pip install -r requirements.txt`
- **No test suite currently exists**

## Architecture
- **Type**: Flask web application exposing Tractive pet tracker status
- **Entry point**: `main.py` - single-file application
- **Templates**: `templates/login.html` - HTML form for browser-based authentication
- **API endpoints**: `/` (health), `/summary` (simplified data), `/status` (full tracker data), `/login` (POST/GET), `/logout`
- **Authentication**: Session-based only; credentials stored in-memory, no environment variables
- **External API**: `aiotractive` library for Tractive tracker integration
- **Data storage**: In-memory credential store and status cache (no database)
- **Server**: Hypercorn ASGI server in production; Flask dev server for local testing

## Code Style
- **Python version**: 3.11+ (Dockerfile), local env uses 3.14
- **Imports**: Standard library first, then third-party (Flask, aiotractive)
- **Type hints**: Use typing module (`Dict`, `Any`, `Optional`) for function signatures
- **Error handling**: Custom exceptions (`CredentialsNotConfiguredError`), HTTP aborts with descriptive messages
- **Naming**: Snake_case for functions/variables, PascalCase for classes, private helpers prefixed with `_`
- **Async**: Use `asyncio.run()` to bridge sync Flask routes with async `aiotractive` calls
