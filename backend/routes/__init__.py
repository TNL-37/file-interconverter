"""Flask blueprint registration helpers."""

from __future__ import annotations

from flask import Flask
from flask_limiter import Limiter

from config import Config
from routes.batch import create_batch_blueprint
from routes.convert import create_convert_blueprint
from routes.formats import create_formats_blueprint
from routes.health import create_health_blueprint
from routes.image_tools import create_image_tools_blueprint
from routes.jobs import create_jobs_blueprint
from routes.merge import create_merge_blueprint
from routes.pdf_tools import create_pdf_tools_blueprint


def register_blueprints(
    flask_app: Flask,
    limiter: Limiter,
    active_settings: Config,
) -> None:
    """Register all API blueprints onto flask_app."""
    flask_app.register_blueprint(create_health_blueprint(limiter))
    flask_app.register_blueprint(create_formats_blueprint(limiter, active_settings))
    flask_app.register_blueprint(create_convert_blueprint(limiter, active_settings))
    flask_app.register_blueprint(create_batch_blueprint(limiter, active_settings))
    flask_app.register_blueprint(create_merge_blueprint(limiter, active_settings))
    flask_app.register_blueprint(create_pdf_tools_blueprint(limiter, active_settings))
    flask_app.register_blueprint(create_jobs_blueprint(limiter, active_settings))
    flask_app.register_blueprint(create_image_tools_blueprint(limiter, active_settings))


__all__ = ["register_blueprints"]
