"""Health and readiness probe blueprint."""

from __future__ import annotations

from flask import Blueprint, Response, jsonify
from flask_limiter import Limiter

from extensions import get_runtime_hooks
from services.conversion import check_readiness


def create_health_blueprint(limiter: Limiter) -> Blueprint:
    """Build the liveness (/health) and readiness (/ready) blueprint."""
    bp = Blueprint("health", __name__)

    @bp.route("/health", methods=["GET"])
    @limiter.exempt
    def health() -> Response:
        """Return service liveness status."""
        return jsonify({"status": "ok"})

    @bp.route("/ready", methods=["GET"])
    @limiter.exempt
    def ready() -> tuple[Response, int]:
        """Return readiness status based on enabled conversion engine availability."""
        payload = check_readiness(get_runtime_hooks().get_settings())
        status_code = 200 if payload["status"] == "ready" else 503
        return jsonify(payload), status_code

    return bp
