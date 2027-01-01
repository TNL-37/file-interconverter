"""Formats matrix and capability discovery blueprint."""

from __future__ import annotations

from flask import Blueprint, Response, jsonify
from flask_limiter import Limiter

from config import Config
from extensions import get_runtime_hooks


def create_formats_blueprint(limiter: Limiter, active_settings: Config) -> Blueprint:
    """Build the GET /formats blueprint."""
    bp = Blueprint("formats", __name__)

    @bp.route("/formats", methods=["GET"])
    @limiter.limit(active_settings.ratelimit_formats)
    def formats() -> Response:
        """Return supported conversion matrix, warnings, limits, and feature flags."""
        return jsonify(get_runtime_hooks().get_formats_payload()())

    return bp
