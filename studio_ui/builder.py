"""
studio_ui/builder.py - 100% Self-Contained Offline HTML5 / CSS3 / SVG Assembler for HushFlow Studio
Loads clean CSS, HTML, and JS asset files and dynamically computes the strict SHA-256 CSP header.
"""

import base64
import hashlib
import os

from app_paths import get_resource_path

_STUDIO_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_asset(filename: str) -> str:
    local_candidate = os.path.join(_STUDIO_DIR, filename)
    path = local_candidate if os.path.exists(local_candidate) else get_resource_path("studio_ui", filename)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def build_studio_html(logo_data_uri: str = "") -> str:
    logo_html = (
        f'<img src="{logo_data_uri}" alt="HushFlow" class="brand-img" />'
        if logo_data_uri
        else '<div class="brand-fallback">HF</div>'
    )
    onboard_logo_html = (
        f'<img src="{logo_data_uri}" alt="HushFlow" class="onboard-img" />'
        if logo_data_uri
        else ""
    )

    styles_css = _load_asset("styles.css").rstrip()
    body_html = (
        _load_asset("body.html")
        .rstrip()
        .replace("__LOGO_HTML__", logo_html)
        .replace("__ONBOARD_LOGO_HTML__", onboard_logo_html)
    )
    script_js = _load_asset("app.js").strip()

    script_sha256 = base64.b64encode(hashlib.sha256(script_js.encode("utf-8")).digest()).decode("ascii")
    csp_policy = (
        "default-src 'none'; "
        f"script-src 'sha256-{script_sha256}'; "
        "style-src 'unsafe-inline'; "
        "img-src data:; "
        "connect-src 'none'; "
        "object-src 'none'; "
        "frame-src 'none'; "
        "base-uri 'none'; "
        "form-action 'none';"
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="UTF-8" />\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp_policy}" />\n'
        "<title>HushFlow</title>\n"
        "<style>\n"
        f"{styles_css}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        f"{body_html}\n\n"
        f"<script>{script_js}</script>\n"
        "</body>\n"
        "</html>"
    )
