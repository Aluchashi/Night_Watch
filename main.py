"""Uvicorn entry point; application routes live in nightwatch.api."""
from nightwatch.api import app

__all__ = ["app"]
