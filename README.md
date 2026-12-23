# BYOK Project-Scoped RAG for Technical Manuals

> **Bring-Your-Own-Key** (BYOK) internal tool for querying project documentation and hardware/device manuals (`.pdf` and `.md`) using any OpenAI-compatible LLM.  
> Runs fully on CPU — no GPU, no PyTorch, no `sentence-transformers`.

---

## What This Is

A single-tenant, internal RAG (Retrieval-Augmented Generation) web app designed for teams that need to ask natural-language questions against a collection of technical manuals, datasheets, SOPs, or project docs — without sending those documents to a third-party service permanently.

**Key characteristics:**
- 🔑 **BYOK** — your API key (OpenAI, DeepSeek, Gemini-compatible, any OpenAI-compat endpoint) is stored server-side in SQLite, **Fernet-encrypted at rest**, and never logged. Save provider profiles once instead of re-entering keys.
- 📂 **Project-scoped** — each project has its own isolated document store, vector index, and chat history.
- 🧠 **Accurate** — parent-child chunking, hybrid BM25 + dense retrieval, multilingual reranking, and LangGraph-orchestrated CRAG (Corrective RAG) to minimise hallucinations.
- 🌐 **Multilingual** — `intfloat/multilingual-e5-small` embeddings and `ms-marco-MultiBERT-L-12` reranker handle mixed-language documents and queries.
- 💻 **CPU-only** — `fastembed` + `flashrank` run entirely on CPU; suitable for a small internal server or developer laptop.

---

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI["Vue 3 SPA\n(credential manager, project sidebar, chat)"]
    end

    subgraph Docker["Docker container · port 8000"]
        subgraph FastAPI["FastAPI (uvicorn)"]
            Routes["REST routes\n/api/projects/**"]
            SSE["SSE stream\n/api/projects/{id}/chat/stream"]
        end

        subgraph LangGraph["LangGraph CRAG workflow"]
            Rewrite["rewrite_query"]
            Retrieve["retrieve"]
            Grade["grade_documents"]
            Generate["generate"]
        end

        subgraph Storage["Storage (./backend/data  →  /app/data)"]
            SQLite[("aiosqlite\napp.db\n(projects, documents,\ncredentials, messages)")]
            Chroma[("ChromaDB\nvectordb/\n(embeddings)")]
            BM25["BM25 index\n(in-memory per project)"]
            Uploads["uploads/\n(raw PDFs & MDs)"]
        end

        subgraph Models["CPU Models (baked into image)"]
            E5["fastembed\nintfloat/multilingual-e5-small"]
            Reranker["flashrank\nms-marco-MultiBERT-L-12"]
        end
    end

    subgraph External["External (your key, your server)"]
        LLM["OpenAI-compatible LLM\n(gpt-4o, deepseek-chat, …)"]
    end

    UI -->|"REST (JSON)"| Routes
    UI -->|"SSE (stream)"| SSE
    SSE --> LangGraph
    LangGraph --> Storage
    LangGraph --> Models
    LangGraph -->|"resolved credential\n(SQLite default / header)"| LLM
    Routes --> Storage
```

### Retrieval Pipeline (per chat turn)

```mermaid
flowchart TD
    Q["User question"] --> RW["rewrite_query\n(LLM expands shop-floor shorthand)"]
    RW --> HY["Hybrid retrieval\nBM25 + dense (E5-small)\ntop-K child chunks"]
    HY --> RR["Multilingual rerank\n(ms-marco-MultiBERT-L-12)\ntop-N child chunks"]
    RR --> PC["Parent-chunk expansion\n(retrieve full parent sections)"]
    PC --> GR["grade_documents\n(LLM: relevant / not relevant per chunk)"]
    GR -->|"all relevant"| GEN["generate\n(streamed SSE answer + citations)"]
    GR -->|"some irrelevant"| GEN
    GEN --> DB[("SQLite\nsave assistant reply + citations")]
```

---

## Project Structure

```
technical-doc-rag/
├── backend/
│   ├── app/
│   │   ├── graph/
│   │   │   ├── nodes.py        # LangGraph nodes: rewrite, retrieve, grade, generate
│   │   │   ├── state.py        # TypedDict state shared across nodes
│   │   │   └── workflow.py     # LangGraph StateGraph definition
│   │   ├── config.py           # Settings (MODEL_CACHE_DIR, DATA_DIR, …)
│   │   ├── crypto.py           # Fernet encryption for stored API keys
│   │   ├── database.py         # aiosqlite helpers (projects, documents, messages, credentials)
│   │   ├── ingest.py           # PDF/MD parsing, parent-child chunking, embedding
│   │   ├── llm_factory.py      # ChatOpenAI from resolved credentials/headers
│   │   ├── main.py             # FastAPI app, all routes, SSE stream
│   │   └── retriever.py        # ChromaDB + BM25 hybrid retriever + reranker
│   ├── data/                   # Runtime data (bind-mounted; not in image)
│   │   ├── app.db              # SQLite (incl. encrypted credentials table)
│   │   ├── .credential_key     # Fernet key (generated if CREDENTIALS_SECRET unset)
│   │   ├── vectordb/           # ChromaDB persist directory
│   │   └── uploads/            # Raw uploaded files
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   │   ├── ByokSettings.vue    # Saved credential profiles (add/edit/default)
│   │   │   ├── ChatArea.vue        # Streaming chat + citation rendering
│   │   │   └── ProjectSidebar.vue  # Project list, create/delete, doc upload
│   │   ├── services/
│   │   │   └── api.ts              # Typed fetch wrappers for all REST endpoints
│   │   ├── types/
│   │   │   └── api.ts              # TypeScript types (Project, Document, Message, …)
│   │   ├── App.vue
│   │   ├── main.ts
│   │   └── style.css
│   ├── dist/                   # Vite production build (served by FastAPI)
│   ├── package.json
│   ├── tailwind.config.cjs
│   └── vite.config.ts
├── Dockerfile
├── docker-compose.yml
└── README.md
```

---

## Running the App

### Option A — Docker (recommended)

**Prerequisites:** Docker Engine ≥ 24, Docker Compose ≥ 2.

```bash
# 1. Clone
git clone <repo-url>
cd technical-doc-rag

# 2. Build & start (first build ~5 min; subsequent builds use layer cache)
docker compose up --build -d

# 3. Open in browser
open http://localhost:8000
```

> **On first build**, Docker downloads and bakes in the CPU embedding model (`intfloat/multilingual-e5-small`) and reranker (`ms-marco-MultiBERT-L-12`). These are stored in the **image layer** at `/app/model_cache`, so they are **not** re-downloaded on restarts or when you wipe `./backend/data`.

#### Stopping / Wiping Data

```bash
# Stop (keeps data)
docker compose down

# Stop and wipe ALL runtime data (projects, messages, vectors, uploads)
docker compose down
rm -rf backend/data
```

---

### Option B — Local Development (hot-reload)

For active development both backend and frontend support **live reload** — changes to source files are reflected in the browser **without manually rebuilding or restarting**:

#### Backend (Python 3.11)

```bash
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# MODEL_CACHE_DIR is required locally (container default /app/model_cache doesn't exist on host)
export MODEL_CACHE_DIR=./.cache
export DATA_DIR=./data

uvicorn app.main:app --reload --port 8000
```

`uvicorn --reload` watches `backend/app/**/*.py` and **automatically restarts** the server on any `.py` file change. No manual restart needed.

#### Frontend (Bun + Vite)

```bash
cd frontend
bun install
bun run dev        # starts Vite dev server on http://localhost:5173
```

Vite's **Hot Module Replacement (HMR)** instantly applies changes to `.vue`, `.ts`, `.css` files in the browser — typically in under 100 ms, without a full page reload. API calls are proxied from `localhost:5173/api/*` → `localhost:8000/api/*` via `vite.config.ts`.

> **Summary**: edit a `.vue` file → browser updates instantly (HMR). Edit a `.py` file → uvicorn restarts in ~1 s, browser reconnects automatically.

#### Building the Frontend for Production

```bash
cd frontend
bun run build      # outputs to frontend/dist/
```

FastAPI serves `frontend/dist/` as a static SPA at `/`. The Docker build runs `bun run build` automatically.

---

## First-Time Setup (In-App)

1. Open `http://localhost:8000`.
2. In the sidebar's **LLM Credentials** panel, click **+ Add credential** and enter a profile name, your **API Key**, **Model Name** (e.g. `deepseek-chat`, `gpt-4o-mini`), and optionally a custom **Base URL** for non-OpenAI providers. The first profile becomes the default; switch with **Use**.
3. Click **+ New Project** in the sidebar, give it a name.
4. Click **Upload Documents** and upload `.pdf` or `.md` files. Wait for `indexed` status.
5. Type a question and press **Enter** (or the send button). Citations appear below the streamed answer.

---

## API Endpoints

All endpoints are under `/api`. The SPA is served at `/`.

| Method | Path | Description |
|:--|:--|:--|
| `GET` | `/api/health` | Health check — returns `{"ok": true}` |
| `GET` | `/api/projects` | List all projects |
| `POST` | `/api/projects` | Create a project (`{"name": "…"}`) |
| `DELETE` | `/api/projects/{id}` | Delete a project and all its data |
| `GET` | `/api/projects/{id}/documents` | List documents in a project |
| `POST` | `/api/projects/{id}/documents` | Upload a document (multipart/form-data) |
| `DELETE` | `/api/projects/{id}/documents/{doc_id}` | Delete a document and its vectors |
| `GET` | `/api/projects/{id}/messages` | Load chat history |
| `DELETE` | `/api/projects/{id}/messages` | Clear chat history |
| `POST` | `/api/projects/{id}/chat/stream` | **SSE** — stream a chat response |
| `GET` | `/api/credentials` | List saved credentials (keys masked) |
| `POST` | `/api/credentials` | Create a credential profile |
| `PUT` | `/api/credentials/{id}` | Update a profile (blank `api_key` keeps the stored key) |
| `DELETE` | `/api/credentials/{id}` | Delete a profile (the next-oldest becomes default) |
| `POST` | `/api/credentials/{id}/default` | Make a profile the default |
| `GET` | `/api/credentials/{id}/models` | Model catalogue from the profile's base URL + stored key |
| `POST` | `/api/credentials/models/preview` | Model catalogue for an unsaved base URL + key (`{"base_url","api_key"}`) |

### Credential resolution for `/chat/stream`

Resolution order:

1. `X-API-Key` header (one-off override — wins over saved profiles)
2. `credential_id` in the JSON body (an explicit saved profile)
3. The **default** credential stored in SQLite

Optional headers still override the saved profile's values when present:

| Header | Description |
|:--|:--|
| `X-Model-Name` | Model identifier (e.g. `deepseek-chat`, `gpt-4o-mini`) |
| `X-Base-URL` | Custom OpenAI-compatible base URL |

### Credential storage

API keys are stored in the `credentials` table of `backend/data/app.db`, encrypted with **Fernet**. The encryption key comes from the `CREDENTIALS_SECRET` env var if set; otherwise a key file is generated once at `backend/data/.credential_key` (mode `600`). Losing that file makes saved keys unreadable — re-enter them. Keys are masked (`sk-…7890`) in all API responses and are never logged.

---

## Security & Deployment Notes

This app has **no built-in authentication**. For production use, deploy behind a reverse proxy with auth:

**Caddy:**
```caddyfile
manuals.internal.example.com {
    basicauth * {
        admin $2a$14$REPLACE_WITH_CADDY_HASH_PASSWORD
    }
    reverse_proxy 127.0.0.1:8000
}
```

**nginx:**
```nginx
server {
    listen 80;
    server_name manuals.internal.example.com;
    auth_basic "Internal Manual RAG";
    auth_basic_user_file /etc/nginx/.htpasswd;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
    }
}
```

---

## Known Limitations

| Limitation | Details |
|:--|:--|
| No OCR for scanned PDFs | PDFs with < 40 extractable characters/page on average are rejected at ingest (`status: failed`). Use a pre-OCR'd PDF or convert to Markdown first. |
| Bilingual retrieval is best-effort | Multilingual embeddings + reranker help, but retrieval quality degrades for heavily code-switched text. |
| Single conversation thread per project | One rolling chat history per project; no named threads or conversation branching. |
| No multi-user isolation | Single-tenant only. All users of the deployment share the same projects. |
| CPU-only models | Embedding and reranking are fast (< 1 s) on modern CPUs for typical query sizes, but indexing large documents (100+ pages) may take 30–60 s per document. |

---

## Tech Stack

| Layer | Technology |
|:--|:--|
| **Backend** | Python 3.11, FastAPI, uvicorn |
| **RAG orchestration** | LangGraph (`astream_events` v2 SSE) |
| **Embeddings** | `fastembed` + `intfloat/multilingual-e5-small` (CPU) |
| **Vector store** | ChromaDB (persistent, local) |
| **Keyword search** | BM25 (`rank_bm25`, in-memory per project) |
| **Reranking** | `flashrank` + `ms-marco-MultiBERT-L-12` (CPU) |
| **PDF parsing** | `pymupdf4llm` (table-aware Markdown extraction) |
| **Persistence** | SQLite via `aiosqlite` |
| **Frontend** | Bun, Vite, Vue 3, TypeScript |
| **Styling** | Tailwind CSS v3.4, Inter font, JetBrains Mono |
| **Deployment** | Docker (single image), Docker Compose |
| **License** | [MIT](LICENSE) |

---

## Code Conventions

- **Docstrings** — one line only, and only where behavior isn't obvious from the signature (contracts, security invariants, edge cases). Never restate the function name.
- **Comments** — don't narrate what the code does; use them only for *why* (precedence rules, stale-state invalidation, circular-import workarounds).
- **Commits** — [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`, `style:`, `chore:`, with an optional scope (`feat: list models from provider base URL`).
- **Tests** — backend: `cd backend && python -m pytest` (deps in `requirements-dev.txt`); CI runs the suite and `bun run build` on every push/PR to `master`.
