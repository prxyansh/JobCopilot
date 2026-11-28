"""Local interactive HTML dashboard and static snapshot exporter."""

from copilot.dashboard.server import (
    build_overview_payload,
    create_dashboard_server,
    export_static_dashboard_html,
)

__all__ = [
    "build_overview_payload",
    "create_dashboard_server",
    "export_static_dashboard_html",
]
