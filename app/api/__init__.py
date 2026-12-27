from flask import Blueprint

api_bp = Blueprint('api', __name__)

from . import user_routes, calendar_routes, event_routes, push_routes, import_routes  # noqa: E402, F401
