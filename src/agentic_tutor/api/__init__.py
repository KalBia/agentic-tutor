"""Web interface of the tutor: HTTP API (uploads, subjects, materials) and sessions over WebSocket."""

from agentic_tutor.api.app import create_app

__all__ = ["create_app"]
