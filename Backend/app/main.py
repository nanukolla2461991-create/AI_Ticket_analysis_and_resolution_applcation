"""AI Ticket Analysis & Resolution.

Phase 1: read tickets from Excel.  Phase 2: analyse each ticket with Claude (or demo mode).

Run from the Backend folder:  .venv\\Scripts\\python -m uvicorn app.main:app --port 8000
Settings come from Backend/.env (see .env.example).
"""

from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

import base64  # noqa: E402
import binascii  # noqa: E402
import mimetypes  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from urllib.parse import quote  # noqa: E402

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse, StreamingResponse  # noqa: E402
import httpx  # noqa: E402

from . import ai, auth, component_library, component_sync, components, sop_db, settings, sop_schedule, sops  # noqa: E402
from .excel_export import build_export, export_file_name  # noqa: E402
from .excel_reader import ExcelReadError, read_tickets  # noqa: E402
from .models import (  # noqa: E402
    IMAGE_TYPES, MAX_IMAGES, AIStatus, AnalyzeRequest, AnalyzeResponse, ChatMessage, ChatRequest, ChatResponse,
    ExcelReadResult, ExportRequest, LoginRequest, LoginResponse, SopFolderRequest, SopFolderUpdate,
    SopSyncRequest, SopSyncSchedule, Ticket, TicketImage,
)

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@asynccontextmanager
async def lifespan(_: FastAPI):
    sop_schedule.start()
    component_library.start()
    yield
    sop_schedule.stop()
    component_library.stop()


app = FastAPI(title="AI Ticket Analysis & Resolution", version="0.3.0", lifespan=lifespan)

MAX_UPLOAD_MB = settings.max_upload_mb()
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
ALLOWED_EXTENSIONS = (".xlsx", ".xlsm", ".csv")


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    """When a password is set, every API call except health/login needs a valid token, and some need admin."""
    path = request.scope["path"]  # what is routed on; request.url is built from the Host header, which can be forged
    request.state.role = auth.ADMIN
    if auth.required() and path.startswith("/api/") and path not in auth.OPEN_PATHS and request.method != "OPTIONS":
        header = request.headers.get("authorization", "")
        token = header[7:] if header.lower().startswith("bearer ") else None
        role = auth.token_role(token)
        if role is None:
            return JSONResponse({"detail": "Please sign in."}, status_code=401)
        if not auth.allowed(role, path):
            return JSONResponse({"detail": "Only the admin can use this."}, status_code=403)
        request.state.role = role
    return await call_next(request)


# Added after require_sign_in so that it runs first (the last middleware added is the outermost):
# every reply, including "Please sign in", then carries the CORS header. Otherwise a frontend on
# another address (such as a Render Static Site) sees a CORS error instead of the sign-in form.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins(),  # add the deployed frontend with CORS_ORIGINS in .env
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health():
    return {"status": "ok", "sign_in_required": auth.required()}


@app.get("/api/database/status")
def database_status():
    """Whether the Oracle database of the EBS_* settings can be reached. Makes a new connection each time."""
    try:
        sop_db.check()
    except sop_db.DatabaseError as exc:
        return {"connected": False, "detail": str(exc)}
    return {"connected": True, "detail": ""}


@app.post("/api/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request):
    if not auth.required():
        return LoginResponse(token="", expires_in_hours=0, role=auth.ADMIN)
    client = auth.client_id(request.headers, request.client.host if request.client else None)
    if auth.blocked(client):
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    role = auth.check_login(client, body.username, body.password)
    if role is None:
        raise HTTPException(401, "Wrong user name or password.")
    return LoginResponse(token=auth.issue_token(role), expires_in_hours=auth.TOKEN_HOURS, role=role)


@app.get("/api/me")
def me(request: Request):
    """Who is signed in, so that the page shows only what they can use."""
    return {"role": request.state.role, "sign_in_required": auth.required()}


@app.post("/api/excel/read", response_model=ExcelReadResult)
async def read_excel(file: UploadFile = File(...), sheet: str | None = Form(None)):
    name = file.filename or "upload.xlsx"
    if not name.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(400, "Please choose an Excel or CSV file (.xlsx, .xlsm or .csv). Older .xls files must be saved as .xlsx first.")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"The file is larger than {MAX_UPLOAD_MB} MB.")
    if not content:
        raise HTTPException(400, "The file is empty.")
    try:
        return await run_in_threadpool(read_tickets, content, name, sheet or None)
    except ExcelReadError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/excel/export")
async def export_excel(request: ExportRequest):
    if not request.items:
        raise HTTPException(400, "There are no tickets to export.")
    content = await run_in_threadpool(build_export, request)
    name = export_file_name(request.file_name)
    return Response(content, media_type=XLSX_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/api/components/status")
async def components_status():
    return await components.status()


def _attachment(name: str) -> dict:
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"}


def _library() -> component_library.Copy:
    if not component_library.enabled():
        raise HTTPException(503, "The component library is switched off. Set COMPONENTS_SOURCE=oracle in Backend/.env.")
    try:
        return component_library.current()
    except component_library.Unavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/components/stats")
def component_stats():
    """How many components there are, and the values to filter by."""
    return _library().stats


@app.get("/api/components/search")
async def component_search(q: str = Query(min_length=1, max_length=500), type: str | None = None,
                           status: str | None = None, module: str | None = None, page: int = Query(1, ge=1, le=100),
                           size: int = Query(15, ge=1, le=100)):
    _library()
    terms = await components.better_terms(q)
    found = await run_in_threadpool(component_library.search, q, page, size, type, status, module, terms)
    return {**found, "terms": terms}


@app.get("/api/components/files/{file_id}")
def component_file(file_id: int):
    _library()
    found = component_library.detail(file_id)
    if found is None:
        raise HTTPException(404, "This file is no longer in the component library.")
    return found


@app.get("/api/components/sync")
def components_sync_status():
    """Whether a synchronisation is running and, if not, what the next one would change."""
    return component_sync.status()


@app.post("/api/components/sync", status_code=202)
def components_sync(body: SopSyncRequest):
    """Save the new and changed components of PMS_LIVE in our tables, in the background."""
    try:
        started = component_sync.start(body.remove)
    except component_sync.Unavailable as exc:
        raise HTTPException(400, str(exc)) from exc
    if not started:
        raise HTTPException(409, "A synchronisation is already running.")
    return {"started": True}


@app.put("/api/components/sync/schedule")
def components_sync_schedule(body: SopSyncSchedule):
    sop_schedule.set_schedule(body.model_dump(), sop_schedule.COMPONENTS)
    return sop_schedule.overview(sop_schedule.COMPONENTS)


@app.get("/api/components/{component_id}/zip")
def component_zip(component_id: int):
    _library()
    try:
        archive = component_library.zip_files(component_id)
    except (component_library.Unavailable, sop_db.DatabaseError) as exc:
        raise HTTPException(503, str(exc)) from exc
    if archive is None:
        raise HTTPException(404, "This component is no longer in the component library.")

    def body():
        with archive:
            while piece := archive.read(1024 * 1024):
                yield piece

    return StreamingResponse(body(), media_type="application/zip", headers=_attachment(f"component_{component_id}_files.zip"))


@app.get("/api/components/files/{file_id}/download")
async def component_file_download(file_id: int):
    """A component file, from the component library or else from the Reusable Component Assistant."""
    if component_library.enabled():
        _library()
        try:
            found = await run_in_threadpool(component_library.open_file, file_id)
        except sop_db.DatabaseError as exc:
            raise HTTPException(503, str(exc)) from exc
        if found is None:
            raise HTTPException(404, "This file is no longer in the component library.")
        name, kind, size, content = found
        return StreamingResponse(content, media_type=kind or "application/octet-stream",
                                 headers={**_attachment(name), "Content-Length": str(size)})
    try:
        client = components.client(httpx.Timeout(120, connect=5))
    except components.ComponentsUnavailable as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        upstream = await client.send(client.build_request("GET", f"/api/files/{file_id}/download"), stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(503, "The Reusable Component Assistant is not running.") from exc
    if upstream.status_code != 200:
        content = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        try:
            detail = httpx.Response(200, content=content).json().get("detail")
        except ValueError:
            detail = None
        status = upstream.status_code if 400 <= upstream.status_code < 500 else 502
        raise HTTPException(status, detail or f"The file couldn't be downloaded ({upstream.status_code}).")

    async def body():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    headers = {k: upstream.headers[k] for k in ("content-disposition", "content-length") if k in upstream.headers}
    return StreamingResponse(body(), media_type=upstream.headers.get("content-type", "application/octet-stream"),
                             headers=headers)


@app.get("/api/sops")
def sop_library(q: str = ""):
    """Every SOP, or those matching `q`, for the library page. The search runs here; no AI is used."""
    try:
        return sops.browse(q)
    except sops.SopsUnavailable as exc:
        return {"sops": [], "total": 0, "synonyms": [], "note": str(exc)}


MAX_PICTURE_BYTES = 10_000_000


@app.post("/api/sops/pictures/search")
async def sop_pictures(file: UploadFile = File(...)):
    """The SOPs with a picture like the uploaded one. The comparison runs here; no AI provider is used."""
    content = await file.read(MAX_PICTURE_BYTES + 1)
    if len(content) > MAX_PICTURE_BYTES:
        raise HTTPException(413, f"The picture is larger than {MAX_PICTURE_BYTES // 1_000_000} MB.")
    try:
        return await run_in_threadpool(sops.similar_pictures, content)
    except sops.SopsUnavailable as exc:
        return {"matches": [], "note": str(exc)}
    except ValueError as exc:
        raise HTTPException(400, "This file could not be read as a picture. Use PNG, JPEG, GIF or WebP.") from exc


@app.get("/api/sops/status")
def sops_status():
    return sops.status()


@app.get("/api/sops/sync")
def sops_sync_status():
    """Whether a synchronisation is running and, if not, what the next one would change."""
    return sops.sync_status()


@app.post("/api/sops/sync", status_code=202)
def sops_sync(body: SopSyncRequest):
    """Save the SOP folder in Oracle, in the background."""
    try:
        started = sops.start_sync(body.remove, selected=body.folders)
    except sops.SopsUnavailable as exc:
        raise HTTPException(400, str(exc)) from exc
    if not started:
        raise HTTPException(409, "A synchronisation is already running.")
    return {"started": True}


@app.put("/api/sops/sync/schedule")
def sops_sync_schedule(body: SopSyncSchedule):
    sop_schedule.set_schedule(body.model_dump())
    return sop_schedule.overview()


def _change_folder(change, *args) -> dict:
    """Change the list of folders to synchronise from, and turn problems into replies."""
    try:
        done = change(*args)
    except (sops.SopsUnavailable, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except sop_db.DatabaseError as exc:
        raise HTTPException(503, str(exc)) from exc
    if done is False:
        raise HTTPException(404, "This folder is no longer in the list.")
    return {"saved": True}


@app.post("/api/sops/folders", status_code=201)
def sops_folder_add(body: SopFolderRequest):
    return _change_folder(sops.add_folder, body.path)


@app.put("/api/sops/folders/{folder_id}")
def sops_folder_switch(folder_id: int, body: SopFolderUpdate):
    return _change_folder(sops.set_folder_active, folder_id, body.active)


@app.delete("/api/sops/folders/{folder_id}")
def sops_folder_remove(folder_id: int):
    """Take a folder off the list. Its SOPs stay in Oracle until someone removes them with a synchronisation."""
    return _change_folder(sops.remove_folder, folder_id)


@app.get("/api/sops/{sop_id}")
def sop_text(sop_id: str):
    try:
        sop = sops.read(sop_id)
    except sops.SopsUnavailable as exc:
        raise HTTPException(404, str(exc)) from exc
    if sop is None:
        raise HTTPException(404, "This SOP is no longer in the SOP library.")
    return sop


@app.get("/api/sops/{sop_id}/download")
def sop_download(sop_id: str):
    try:
        found = sops.download(sop_id)
    except sops.SopsUnavailable as exc:
        raise HTTPException(404, str(exc)) from exc
    if found is None:
        raise HTTPException(404, "This SOP is no longer in the SOP library.")
    name, content = found
    return Response(content, media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/api/ai/status", response_model=AIStatus)
def ai_status():
    return ai.status()


MAX_CHAT_IMAGES = 10  # ticket and chat together
MAX_TOTAL_IMAGE_BYTES = 20_000_000  # all of them: ~27 MB as base64, under Claude's 32 MB request limit


def _check_request(ticket: Ticket, conversation: list[ChatMessage]) -> None:
    """Plain 400 messages (not FastAPI's 422 lists) so the page can show them as they are."""
    if len(ticket.images) > MAX_IMAGES:
        raise HTTPException(400, f"Attach at most {MAX_IMAGES} screenshots to one ticket.")
    for m in conversation:
        if len(m.images) > MAX_IMAGES:
            raise HTTPException(400, f"Attach at most {MAX_IMAGES} screenshots to one message.")
        if not (m.content.strip() or (m.role == "user" and m.images)):
            raise HTTPException(400, "A chat message is empty.")
    images = ticket.images + [i for m in conversation for i in m.images]
    if len(images) > MAX_CHAT_IMAGES:
        raise HTTPException(400, f"The ticket and its chat can have at most {MAX_CHAT_IMAGES} screenshots in all.")
    _check_images(images)


def _check_images(images: list[TicketImage]) -> None:
    total = 0
    for image in images:
        label = image.name or "A screenshot"
        if image.media_type not in IMAGE_TYPES:
            raise HTTPException(400, f"{label} is not a PNG, JPEG, GIF or WebP image.")
        try:
            size = len(base64.b64decode(image.data, validate=True))
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(400, f"{label} could not be read.") from exc
        if not size:
            raise HTTPException(400, f"{label} is empty.")
        if size > ai.MAX_IMAGE_BYTES:
            raise HTTPException(413, f"{label} is larger than {ai.MAX_IMAGE_BYTES / 1_000_000:g} MB.")
        total += size
    if total > MAX_TOTAL_IMAGE_BYTES:
        raise HTTPException(413, "The screenshots on this ticket and its chat are too large together "
                                 f"(over {MAX_TOTAL_IMAGE_BYTES // 1_000_000} MB). Remove some and try again.")


@app.post("/api/ai/analyze", response_model=AnalyzeResponse)
async def analyze_ticket(request: AnalyzeRequest):
    t = request.ticket
    if not (t.subject.strip() or t.description.strip() or t.images):
        raise HTTPException(400, "The ticket has no subject, description or screenshot to analyse.")
    _check_request(t, request.conversation)
    try:
        return await ai.analyze(t, request.conversation)
    except ai.AIError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post("/api/ai/chat", response_model=ChatResponse)
async def chat_about_ticket(request: ChatRequest):
    if request.messages[-1].role != "user":
        raise HTTPException(400, "The chat must end with your message.")
    _check_request(request.ticket, request.messages)
    try:
        return await ai.chat(request)
    except ai.AIError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
