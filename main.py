"""Entry point lokal untuk menjalankan FastAPI server (uvicorn)."""

from __future__ import annotations

import uvicorn

from api.index import app

__all__ = ["app"]


if __name__ == "__main__":
    uvicorn.run("api.index:app", host="0.0.0.0", port=8000, reload=True)
