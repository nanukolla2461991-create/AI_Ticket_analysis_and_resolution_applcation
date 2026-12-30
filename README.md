# Ticket Reader

Phase 1 reads tickets from an Excel or CSV file and displays them. You upload a `.xlsx`, `.xlsm` or `.csv` file and the app finds the ticket columns. It then shows the tickets in a table you can search, with a detail panel for each ticket.

Phase 2 adds an AI-suggested solution for each ticket (see below).

## Excel format

The header row is found automatically: title lines above it are skipped, as long as the header is within the first 10 non-empty rows. If the first sheet has no ticket columns, the app uses the first sheet that does. Column names are matched without regard to case, spaces or punctuation.

| Field | Accepted column names (examples) |
|---|---|
| Subject | SUBJECT, Title, Summary, Short Description, Issue |
| Description | DESC, Description, Details, Problem, Long Description |
| Ticket ID (optional) | ID, Ticket ID, Ticket Number, Incident, Case Number, Request ID |

- At least a subject or a description column is required.
- Without an ID column, the app numbers the tickets `T-0001`, `T-0002` and so on.
- Rows with no subject and no description are skipped.
- Any other columns appear under **Other fields** in the detail panel.
- If a workbook has several sheets, you can pick the sheet in the summary bar.
- **CSV files** work the same way and are read as one sheet. The separator (comma, semicolon, tab or `|`) is detected from the header row. Files saved as UTF-8 and files saved by Excel on Windows are both read correctly.
- **Limits:** set these in `Backend/.env`, then restart the backend.
  - `MAX_UPLOAD_MB`: the largest file, 100 MB by default. Through the Cloudflare tunnel, uploads over 100 MB are refused before they reach the app.
  - `MAX_TICKETS`: the most tickets in one sheet or CSV file, 10,000 by default. All tickets are sent to the browser at once, so very large values can make the page slow.

The `samples/` folder has files you can try. `demo_tickets.xlsx` has 57 tickets.

## Phase 2: AI solutions

Open a ticket and click **Get solution**, or click **Analyse all** to analyse every ticket, three at a time. Each answer has:
- a category and a priority
- a short summary
- the likely root cause
- numbered resolution steps
- questions to ask the user
- a confidence level

**Export to Excel** downloads `<file> - AI solutions.xlsx`. It contains every ticket with its original columns, followed by:
- AI priority, with a colour fill
- category and summary
- likely root cause
- numbered resolution steps
- questions for the user
- confidence, and which AI produced the answer

Tickets that weren't analysed are marked "Not analysed". An **About** sheet records the source file, the export time and a "not verified" note. Text that starts with `=` is always written as plain text, never as a formula.

**Choosing the AI.** Copy `Backend/.env.example` to `Backend/.env`, set `AI_PROVIDER`, add that provider's key, and restart the backend.

| `AI_PROVIDER` | Key | Notes |
|---|---|---|
| `gemini` | `GEMINI_API_KEY` | Free key at https://aistudio.google.com/apikey. Default model `gemini-3.7-flash` (change it with `GEMINI_MODEL`). The free tier has daily limits, and Google may use free-tier data to improve its products. Don't send confidential tickets on the free tier. |
| `claude` | `ANTHROPIC_API_KEY` | Needs prepaid credit. Default model `claude-opus-5-5` (change it with `CLAUDE_MODEL`), with server-side refusal fallback turned on. |
| `demo` | none | Sample answers from simple keyword rules, labelled clearly on the page. |

If `AI_PROVIDER` is not set, the app uses Claude when its key is present, then Gemini, then demo mode.

## Reusable components

When you analyse a ticket, the backend also searches the company's reusable components for matches:

1. It searches with the ticket's subject and description and keeps the top 5 components.
2. It sends only the name, type, module, status and a short description of each component to the AI. File contents are never sent.
3. The AI names the ones that would help. Names it makes up are dropped.

The ticket's detail panel lists the matches, with the AI's picks first, marked "Recommended by AI". Each file has a download button. The table shows a "♻ N reusable" pill on each ticket with picks. The Excel export has a "Suggested reusable components" column.

**Component library.** With `COMPONENTS_SOURCE=oracle` in `Backend/.env`, the components come from this app's own Oracle tables, and the Reusable Component Assistant (RCA) does not have to run. The **Reusable components** tab (admin only) then has the same functions as RCA: search with filters, details, contents, the component's other files, and downloads of one file or all of them as a ZIP.

- **Tables.** Components share the tables with the SOPs: `XXDOY_COMMON_DOCUMENTS`, `XXDOY_COMMON_CHUNKS` and `XXDOY_COMMON_IMAGES`. The column `SOURCE` is `SOP` or `COMPONENT`. An SOP synchronisation never touches components.
- **Adding new components.** The **Component sync** tab (admin only) compares the app's tables with `PMS_LIVE`, where the components are kept, and lists new and changed files. **Synchronise now** or a schedule saves them: the original file, its text and its embeddings. Files that `PMS_LIVE` no longer has stay in the app unless you tick the box to remove them. `PMS_LIVE` is only read. Set `PMS_USER`, `PMS_PASSWORD`, `PMS_DSN`, `PMS_TABLE` and `PMS_HEADER_TABLE` in `Backend/.env`. A file that is replaced by one with the same name and exactly the same size is not noticed, because `PMS_LIVE` does not keep the date of a change. The same from the command line: `cd Backend; .\.venv314\Scripts\python -m app.component_import`, with `--remove` to also remove files. The search uses the changes a few minutes later, without a restart.
- **Search.** A keyword search and a search by meaning are combined, as in RCA. They run on a copy of the texts and embeddings in `Backend/data/components` (about 0.6 GB), which the backend makes from Oracle by itself. The copy contains company code, so protect that folder like the database.
- **Gemini.** If the app uses Gemini, what you type in the search (or the ticket text) is sent to Gemini to get better search words. File contents are never sent. If Gemini fails, the search works without it.

**Without `COMPONENTS_SOURCE=oracle`**, the app asks RCA, which runs as its own app, and the tab has no components. Start RCA on port 8001, without changing its files:

```powershell
cd "D:\RU app\reusable-component-assistant"
$env:PORT="8001"; $env:HOST="127.0.0.1"; .\.venv\Scripts\python.exe app.py
```

To use a different address, set `COMPONENTS_URL` in `Backend/.env`. Set it to an empty value to turn the feature off. If RCA isn't running, tickets are still analysed and the panel says why there are no components.

## SOPs

The app can show your own SOPs next to each ticket and, if you allow it, base its solutions on them. In `Backend/.env`, set `SOP_DIR` to a folder on this computer, such as `D:\SOP` or a SharePoint library synced with OneDrive, then restart the backend.

1. It reads the Word (`.docx`), PDF, PowerPoint (`.pptx`) and Excel (`.xlsx`) files in the folder and its subfolders. Zips, videos, CSV files and old `.doc` files are ignored. Identical copies are used once.
2. For each ticket, a search on this computer picks up to 4 matching SOPs. SOPs whose **file name** shares enough meaningful words with the ticket come first, so give SOP files descriptive names. Small spelling mistakes in longer words are forgiven. A ticket of only one to three words is also looked up in the SOP texts. Semantic search then adds up to 2 SOPs that are close in meaning but use other words.
3. What happens next depends on `SOP_SEND_TO_AI` in `Backend/.env`:
   - `false` (the default): the matches are only listed. The AI never sees them, so its steps don't follow them.
   - `true`: the text of those SOPs is sent to the AI with the ticket. The AI follows the ones that apply and names them. Names it makes up are dropped.

The detail panel lists the SOPs, each with a download link. The Excel export has an "SOPs" column. New and changed files are picked up within 30 seconds, without a restart.

**SOP library.** The **SOP library** tab lists every SOP. Search by name or content, click one to read its text, or download the file. It uses no AI, and SOP text is sent only to the browser of the person reading it.

**Find by screenshot.** In the library, choose or paste a screenshot to see the SOPs with similar pictures. It uses a second model on this computer (the image half of CLIP); the picture is not sent to an AI provider. It needs `vision_model.onnx` in `Backend/models/clip-vit-base-patch32`: download `onnx/vision_model_quantized.onnx` from https://huggingface.co/Xenova/clip-vit-base-patch32 and rename it. After a restart, the pictures are read in the background, which can take a minute. `SOP_IMAGES=false` turns it off.

**Oracle database (optional).** With `SOP_DB=true`, the SOP files, their text and pictures, and all embeddings are also kept in Oracle, in three tables: `XXDOY_COMMON_DOCUMENTS`, `XXDOY_COMMON_CHUNKS` and `XXDOY_COMMON_IMAGES` (shared with the reusable components). A fourth, `XXDOY_COMMON_SOP_FOLDERS`, lists the folders to synchronise from, and `XXDOY_COMMON_SOP_FOLDER_HIST` every change to that list. The embeddings are stored as BLOBs and the app compares them, so this also works with Oracle 19c, which has no vector search.
- Set `EBS_USER`, `EBS_PASSWORD`, `ORACLE_HOST`, `ORACLE_PORT` (1521 if not set), `ORACLE_SERVICE_NAME` and `SOP_DB_SCHEMA` in `Backend/.env`. Instead of the three `ORACLE_` settings, `EBS_DSN` (`host:port/service`) also works; it is ignored when any of them is set. If the database requires network encryption, also set `EBS_CLIENT_DIR` to a 64-bit Oracle client folder. Set `SOP_DB_TABLESPACE` to create the tables in another tablespace than the user's default one.
- Create the tables once: `cd Backend; .\.venv314\Scripts\python -m app.sop_db create`.
- `SOP_SOURCE=oracle` makes the app read the SOPs from these tables: search, library, downloads and pictures. Leave it out to read the folder. The app then works without `SOP_DIR`, for example on another computer; the two search models are still needed there.
- **Synchronising.** With `SOP_SOURCE=oracle`, changes in the folder reach Oracle only through the **SOP sync** tab. It lists new, changed, moved and missing files first; **Synchronise now** saves them (this needs `SOP_DB=true` and `SOP_DIR`). SOPs that are no longer in the folder stay in Oracle unless you tick the box to remove them, so `SOP_DIR` can be pointed to another folder safely. Only the admin account can synchronise.
- **More than one folder.** Under **Folders** on the **SOP sync** tab, add the full path of each folder, such as `D:\SOP` or `\\server\share\SOP`. The paths are on the computer that runs the backend, not on the one with the browser. The list is kept in Oracle. Until its first change, `SOP_DIR` is used; that change adds `SOP_DIR` to the list, and from then on only the list counts. Every folder can be disabled, enabled and removed, and **Folder changes** shows what was changed and when. Tick the folders that **Synchronise now** should save from (all are ticked at first); unticked folders are left as they are. The schedule uses every enabled folder. Subfolders are read as well. If a folder can't be reached, the others are still synchronised, and nothing is removed until it is back or disabled. Disabling a folder or taking it off the list leaves its SOPs in Oracle until you tick the box to remove them. The admin can add any folder that the backend's Windows account can open, and the documents in it become SOPs.
- **Schedule and history.** The same tab has a schedule (off, hourly, daily or weekly, in the server's local time) and a list of all runs. A scheduled run never removes SOPs. It needs the backend to be running; a missed run is done once when the backend starts again. Both are kept in `Backend/data/sop_sync.json`.
- Without `SOP_SOURCE=oracle`, the app updates the tables in the background whenever the folder changes, and SOPs that are no longer in the folder are removed from them.
- If the database can't be reached, the app keeps working from the folder. With `SOP_SOURCE=oracle` it goes on with the SOPs it has already loaded, without downloads; if it has not loaded any yet, tickets are still analysed, but without SOPs. `GET /api/sops/status` shows the result of the last update under `database`.

**Abbreviations.** `Backend/sop_synonyms.txt` lists words that mean the same, such as `PO = purchase order, purchase`. Searching for one form finds the others, in the library and for tickets. Edit the file to add your own; changes apply within 30 seconds.

- **Confidentiality:** with `SOP_SEND_TO_AI=true`, SOP text goes to the AI provider you chose. Don't use that with Gemini's free tier for internal SOPs. The SOP library is for the admin account only, but every user can download the SOPs that match a ticket, so set `ADMIN_PASSWORD` and `APP_PASSWORD` before sharing the app.
- **Semantic search** uses a small model (all-MiniLM-L6-v2) that runs on this computer and sends nothing out. It needs Python 3.11 to 3.14 (`onnxruntime` has no version for 3.15 yet; if `Backend/.venv` uses 3.15, make a second environment, `Backend/.venv314`, with Python 3.14, and `start-all.ps1` uses it) and two files, `model.onnx` and `tokenizer.json`, in `Backend/models/all-MiniLM-L6-v2`. On a computer where the Reusable Component Assistant has run, copy them from `%USERPROFILE%\.cache\chroma\onnx_models\all-MiniLM-L6-v2\onnx`. Without them, only the file-name search is used. `SOP_SEMANTIC=false` in `Backend/.env` turns it off. `GET /api/sops/status` shows whether it is in use. The first ticket after a restart takes a few seconds longer, while the SOPs are read.
- **Screenshots in SOPs are not read**, only text. Scanned PDFs have no text. `GET /api/sops/status` lists the files that could not be read.

## Run

Backend (Python 3.11 to 3.14; later versions work without semantic SOP search):

```powershell
cd Backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Frontend (Node 20 or later), in a second terminal:

```powershell
cd Frontend
npm install
npm run dev
```

Open http://localhost:5173. The dev server forwards `/api` requests to the backend on port 8000.

### Start everything with one command

After the one-time setup, run one of these from the project folder, or double-click the file:

```powershell
.\start-all.cmd      # local use: opens http://localhost:5173
.\start-share.cmd    # also builds the app and starts the Cloudflare tunnel (same as start-all.cmd -Share)
```

Each server opens in its own window, and closing a window stops that server. The script waits until each server answers. With `start-share.cmd`, it prints the `trycloudflare.com` link to share once the link opens, which can take up to 2 minutes. Every run is a fresh start: copies that are still running are stopped first. This signs everyone out, and sharing gives a new link every time.

### Start each server by hand

The setup above is needed only once. To start the servers without the script, open two PowerShell terminals, run one block in each, and leave them open.

1. Backend (port 8000):

   ```powershell
   cd D:\AI_Ticket_analysis_and_resolution_applcation\Backend
   .\.venv314\Scripts\python -m uvicorn app.main:app --port 8000
   ```

   It's ready when it shows `Uvicorn running on http://127.0.0.1:8000`, which takes about 30 seconds.

2. Frontend (port 5173):

   ```powershell
   cd D:\AI_Ticket_analysis_and_resolution_applcation\Frontend
   npm run dev
   ```

   It's ready when it shows `Local: http://localhost:5173/`.

Open http://localhost:5173. If passwords are set in `Backend/.env`, sign in as `admin` or `user` (see below). Press **Ctrl+C** in a terminal to stop that server. If a server fails with "port already in use", a copy of it is already running.

## Sharing with a password (Cloudflare tunnel)

There are two accounts. Set their passwords in `Backend/.env` and restart the backend:

| User name | Password setting | Can use |
|---|---|---|
| `admin` | `ADMIN_PASSWORD` | Everything |
| `user` | `APP_PASSWORD` | Everything except the **SOP library**, **SOP sync**, **Reusable components** and **Component sync** tabs |

A user still sees the SOPs and components that match a ticket and can download those. Every API call needs a sign-in, and the backend refuses the admin pages to a user. After 5 wrong passwords, that address is blocked for 15 minutes. With only `APP_PASSWORD` set, nobody is admin. Remove both to turn sign-in off; everyone can then use everything.

**One-time setup: get cloudflared.** No admin rights are needed. Download Cloudflare's standalone program to `%USERPROFILE%\cloudflared\cloudflared.exe`:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\cloudflared"
Invoke-WebRequest "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile "$env:USERPROFILE\cloudflared\cloudflared.exe"
```

If you have admin rights, you can instead run `winget install --id Cloudflare.cloudflared` and approve the UAC prompt. Then run `cloudflared` directly.

**Start everything.** Open a PowerShell terminal for each step and leave each one open.

1. Backend (port 8000). It takes about 30 seconds to start.

   ```powershell
   cd D:\AI_Ticket_analysis_and_resolution_applcation\Backend
   .\.venv314\Scripts\python -m uvicorn app.main:app --port 8000
   ```

2. Built frontend (port 4173). Run `npm run build` again only after code changes.

   ```powershell
   cd D:\AI_Ticket_analysis_and_resolution_applcation\Frontend
   npm run build
   npm run preview
   ```

3. Tunnel:

   ```powershell
   & "$env:USERPROFILE\cloudflared\cloudflared.exe" tunnel --url http://localhost:4173
   ```

   Find the `https://….trycloudflare.com` line in its output.

5. Share that link, the user name `user` and its password. Keep the admin password to yourself.

The link works only while this computer is awake and the servers and the tunnel are running. It changes every time the tunnel restarts, so share the new one each time. Press **Ctrl+C** in a terminal to stop that server.

## Tests

```powershell
cd Backend;  .\.venv\Scripts\python -m pytest
cd Frontend; npm test
```

## API

- `POST /api/excel/export`
  - Send JSON: `{file_name, sheet, items: [{ticket, result | null}]}`.
  - It returns the .xlsx file.
- `GET /api/ai/status` returns `{mode: "claude" | "gemini" | "demo", model, reason}`.
- `POST /api/ai/analyze`
  - Send JSON: `{"ticket": {row, id, subject, description, other_fields}}`.
  - It returns `{ticket_id, row, source, model, analysis, components, components_note}`. `analysis.suggested_components` holds the names of the components the AI picked.
- `GET /api/components/status` returns `{available, components, reason}`.
- `GET /api/components/files/{file_id}/download` streams a component file.
- `GET /api/components/stats`, `GET /api/components/search?q=&type=&status=&module=&page=&size=`, `GET /api/components/files/{file_id}` and `GET /api/components/{component_id}/zip` serve the **Reusable components** tab (admin only).
- `GET /api/sops?q=` returns `{sops: [{id, name, file_name, folder, snippet}], total, synonyms, note}`. Without `q` it lists every SOP.
- `POST /api/sops/pictures/search` (multipart `file`) returns `{matches: [{id, name, folder, thumbnail, similarity}], note}`.
- `GET /api/sops/{id}` returns one SOP with its text.
- `GET /api/sops/status` returns `{available, sops, unreadable, sent_to_ai, semantic, semantic_note, reason}`.
- `GET /api/sops/{id}/download` returns an SOP file.

- `GET /api/sops/sync` returns what synchronising would change; `POST /api/sops/sync` with `{remove: [ids]}` starts it. `PUT /api/sops/sync/schedule` with `{frequency, time, weekday}` sets the schedule. `/api/components/sync` and `/api/components/sync/schedule` do the same for the components.
- `POST /api/login` with `{username, password}` returns `{token, expires_in_hours, role}`. `GET /api/me` returns `{role, sign_in_required}`.
- All `/api/sops` addresses except `/api/sops/{id}/download` need the admin account.
- `GET /api/health`
- `GET /api/database/status` tries a new connection to the Oracle database (`EBS_*` and `ORACLE_*` settings) and returns `{connected, detail}`. Needs sign-in when a password is set. The **Backend** and **Database** buttons in the top bar use these two.
- `POST /api/excel/read`
  - Send it as multipart form data: `file` (required: `.xlsx`, `.xlsm` or `.csv`) and `sheet` (optional).
  - It returns the file name, the sheet, the sheet list, the detected columns, the tickets, the count of blank rows skipped and any warnings.
