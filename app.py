"""HTTP adapter for the three RepoPulse workflows."""
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from services import LookupFailure, RepoPulse


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(timeout=10, follow_redirects=True, headers={"User-Agent": "RepoPulse"}) as client:
        app.state.service = RepoPulse(client)
        yield


app = FastAPI(title="RepoPulse", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


class Search(BaseModel):
    query: str = Field(default="", max_length=90)
    language: str = Field(default="", pattern=r"^[a-zA-Z0-9+#.-]{0,32}$")
    label: Literal["good first issue", "help wanted", ""] = "good first issue"
    repo: str = Field(default="", max_length=200)


class Comparison(BaseModel):
    repos: list[str] = Field(min_length=2, max_length=3)


class Repository(BaseModel):
    repo: str = Field(min_length=1, max_length=512)
    label: Literal["good first issue", "help wanted", ""] = "good first issue"


class Manifest(BaseModel):
    manifest: str = Field(min_length=1, max_length=65536)


@app.exception_handler(ValueError)
@app.exception_handler(LookupFailure)
async def error(request: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=getattr(exc, "status", 422))


@app.get("/", include_in_schema=False)
def index():
    return FileResponse("static/index.html")


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.post("/api/discover")
async def discover(body: Search, request: Request):
    return await request.app.state.service.discover(**body.model_dump())


@app.post("/api/compare")
async def compare(body: Comparison, request: Request):
    return await request.app.state.service.compare(body.repos)


@app.post("/api/report")
async def report(body: Repository, request: Request):
    return await request.app.state.service.report(body.repo, body.label)


@app.post("/api/audit")
async def audit(body: Manifest, request: Request):
    return await request.app.state.service.audit(body.manifest)
