from typing import Literal

from pydantic import BaseModel, Field


IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")  # what Claude and Gemini both read
MAX_IMAGES = 5


class TicketImage(BaseModel):
    """A screenshot attached to a typed ticket. Checked in main.analyze_ticket (size, valid base64)."""

    name: str = Field("", max_length=200)
    media_type: str
    data: str                     # base64, without a "data:...;base64," prefix


class Ticket(BaseModel):
    row: int                      # row number in the Excel sheet (1-based, as Excel shows it)
    id: str                       # from a Ticket ID column, or generated as T-0001...
    subject: str = ""
    description: str = ""
    other_fields: dict[str, str] = {}  # any extra columns, e.g. Priority, Category
    images: list[TicketImage] = []  # screenshots (typed tickets only; Excel tickets have none)


class ColumnMapping(BaseModel):
    id: str | None = None         # header text of the column used for each field
    subject: str | None = None
    description: str | None = None


class ExcelReadResult(BaseModel):
    file_name: str
    sheet: str
    sheets: list[str]
    header_row: int
    headers: list[str]
    columns: ColumnMapping
    tickets: list[Ticket]
    rows_read: int                # data rows below the header, including blank ones
    blank_rows_skipped: int
    warnings: list[str]


# ---- Phase 2: AI analysis -------------------------------------------------------------


class TicketAnalysis(BaseModel):
    """What Claude returns for one ticket. Also the structured-output schema sent to Claude,
    so the field descriptions double as instructions."""

    category: str = Field(description="Short area/category, e.g. 'Oracle EBS - Purchasing', 'EDI / ASN', 'Reporting'.")
    priority: Literal["Low", "Medium", "High", "Critical"] = Field(
        description="Business priority judged from impact and urgency described in the ticket.")
    summary: str = Field(description="One or two sentences restating the problem in plain language.")
    likely_root_cause: str = Field(description="The most likely cause, stated as a hypothesis.")
    resolution_steps: list[str] = Field(
        description="Ordered, concrete steps a support analyst should take to resolve the ticket (3-8 steps).")
    questions_for_user: list[str] = Field(
        description="Information to request from the ticket raiser if needed; empty list if none.")
    confidence: Literal["low", "medium", "high"] = Field(
        description="How confident the analysis is, given how much detail the ticket contains.")
    suggested_components: list[str] = Field(
        default_factory=list,
        description="Names of components from the provided reusable_components list that would help resolve "
                    "this ticket, copied exactly. Empty if none fit or no list was provided. Never invent names.")
    sops_used: list[str] = Field(
        default_factory=list,
        description="Names of the SOPs from the provided sops list that the resolution steps follow, copied exactly. "
                    "Empty if none apply or no list was provided. Never invent names.")


class ComponentFile(BaseModel):
    id: int
    file_name: str
    attachment_type: str = ""
    size_bytes: int | None = None


class ReusableComponent(BaseModel):
    """A component from the Reusable Component Assistant's library."""

    component_id: int
    name: str
    description: str = ""
    type: str = ""
    module: str = ""
    status: str = ""
    files: list[ComponentFile] = []


class SopMatch(BaseModel):
    """An SOP document that matches a ticket."""

    id: str
    name: str
    file_name: str
    folder: str = ""
    text: str = Field("", exclude=True)  # for the AI only; the page gets a download link instead


class ChatMessage(BaseModel):
    """One turn of the follow-up chat about a ticket: the analyst ("user") or the AI ("assistant")."""

    role: Literal["user", "assistant"]
    content: str = Field("", max_length=20_000)
    images: list[TicketImage] = []  # screenshots the analyst added to this message


MAX_CHAT_MESSAGES = 60


class AnalyzeRequest(BaseModel):
    ticket: Ticket
    # The follow-up chat so far, when the analyst asks for the solution to be updated from it.
    conversation: list[ChatMessage] = Field(default_factory=list, max_length=MAX_CHAT_MESSAGES)


class AnalyzeResponse(BaseModel):
    ticket_id: str
    row: int
    source: Literal["claude", "gemini", "demo"]
    model: str | None = None
    analysis: TicketAnalysis
    components: list[ReusableComponent] = []  # matches from the component library, best first
    components_note: str | None = None  # why there are none, e.g. the library isn't running
    sops: list[SopMatch] = []  # matching SOPs, best first
    sops_note: str | None = None  # why there are none; None when the SOP library is switched off
    sops_sent: bool = False  # whether the AI was given the text of these SOPs (SOP_SEND_TO_AI)


class ChatRequest(BaseModel):
    ticket: Ticket
    analysis: TicketAnalysis  # the solution being discussed
    components: list[ReusableComponent] = []  # the library matches shown with it
    messages: list[ChatMessage] = Field(min_length=1, max_length=MAX_CHAT_MESSAGES)  # ends with the analyst's turn


class ChatResponse(BaseModel):
    reply: str
    source: Literal["claude", "gemini", "demo"]
    model: str | None = None


class ExportItem(BaseModel):
    ticket: Ticket
    result: AnalyzeResponse | None = None  # None = not analysed yet


class ExportRequest(BaseModel):
    file_name: str = "tickets.xlsx"
    sheet: str | None = None
    items: list[ExportItem] = Field(max_length=10_000)


class LoginRequest(BaseModel):
    username: str = Field("", max_length=100)
    password: str = Field(max_length=200)


class LoginResponse(BaseModel):
    token: str
    expires_in_hours: int
    role: str


class AIStatus(BaseModel):
    mode: Literal["claude", "gemini", "demo"]
    model: str | None
    reason: str


class SopSyncSchedule(BaseModel):
    frequency: Literal["off", "hourly", "daily", "weekly"]
    time: str = Field("02:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")  # server time; for daily and weekly
    weekday: int = Field(0, ge=0, le=6)  # 0 = Monday; for weekly


class SopFolderRequest(BaseModel):
    path: str = Field(max_length=2000)  # on the computer that runs the backend


class SopFolderUpdate(BaseModel):
    active: bool


class SopSyncRequest(BaseModel):
    remove: list[str] = []  # ids of SOPs or components, gone from their source, to remove from Oracle
    folders: list[int] | None = None  # SOPs only: ids of the folders to save from; None = all
