"""The few plain HTML pages a person can land on in the gate itself.

Deliberately minimal and dependency-free: every dynamic value is escaped.
"""

from html import escape

from fastapi.responses import HTMLResponse

_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<style>
body {{ font-family: system-ui, sans-serif; background: #101114; color: #e8e8ec;
       display: flex; min-height: 100vh; align-items: center; justify-content: center;
       margin: 0; }}
main {{ max-width: 420px; padding: 28px 30px; border: 1px solid #2c2d33;
        border-radius: 12px; }}
h1 {{ font-size: 18px; margin: 0 0 12px; }}
p {{ font-size: 14px; line-height: 1.5; color: #b8b9c2; }}
a {{ color: #e8e8ec; }}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<p>{message}</p>
<p><a href="{link_href}">{link_label}</a></p>
</main>
</body>
</html>
"""


def page(
    *, status_code: int, title: str, message: str, link_href: str, link_label: str
) -> HTMLResponse:
    """Render a notice page; all arguments are HTML-escaped."""
    return HTMLResponse(
        _TEMPLATE.format(
            title=escape(title),
            message=escape(message),
            link_href=escape(link_href, quote=True),
            link_label=escape(link_label),
        ),
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )
