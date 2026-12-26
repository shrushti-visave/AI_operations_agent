"""Uvicorn entry point; configure bearer tokens before starting the server."""

from autonomous_ops.api import create_app

app = create_app()
