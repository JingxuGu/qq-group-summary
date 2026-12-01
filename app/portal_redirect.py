from fastapi import FastAPI
from fastapi.responses import RedirectResponse

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@app.get("/{path:path}")
def redirect(path: str):
    # Only use fixed destinations; the Host header is not a redirect target.
    page = "/ui/privacy" if path == "ui/privacy" else "/ui"
    return RedirectResponse("https://10.48.9.41:18766" + page, status_code=307)
