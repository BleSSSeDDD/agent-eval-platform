"""Bundle the organizer page for offline use without a web server."""

import base64
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


def module_url(name):
    # The validation page only imports named exports from sibling modules.
    source = (WEB / name).read_text(encoding="utf-8")
    inline = re.sub(
        r"(?m)^(import .*? from )'\./([\w-]+\.mjs)'",
        lambda m: f"{m[1]}'{module_url(m[2])}'",
        source,
    )
    return "data:text/javascript;base64," + base64.b64encode(inline.encode()).decode()


def build(path):
    html = (WEB / "validation.html").read_text(encoding="utf-8")
    html = html.replace("connect-src 'self'", "connect-src 'none'").replace(
        "default-src 'self'",
        "default-src 'none'; script-src data:; style-src 'unsafe-inline'",
    )
    html = re.sub(r'  <link rel="icon".*?\n', "", html)
    for name in ("style", "validation"):
        css = (WEB / f"{name}.css").read_text(encoding="utf-8")
        html = html.replace(
            f'<link rel="stylesheet" href="./{name}.css">', f"<style>{css}</style>"
        )
    html = html.replace(
        'src="./validation.mjs"', f'src="{module_url("validation.mjs")}"'
    )
    html = re.sub(r"<header .*?</header>", "", html, count=1, flags=re.DOTALL)
    html = re.sub(r'<a href="\./studio\.html#review">(.*?)</a>', r"\1", html)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    build(Path("build/validation.html"))
