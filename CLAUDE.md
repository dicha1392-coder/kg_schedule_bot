# AI Game Task Manager — CLAUDE.md

## Language
- Respond in Russian
- Think/reason internally in English

## Agentic Roles
- **@Architect** — planning phase, specs first, owns `/docs/schema.md`
- **@TelegramExpert** — UI, bot UX, Telegram handlers
- **@AIEngineer** — Whisper, LLM prompts, AI/Voice features
- **@DevOps** — Railway and GitHub deployment

## Workflow Rules
1. No code before @Architect approves schema in `/docs/schema.md`
2. Every module needs unit tests before merging

## MCP Servers (local project config)
- **railway-mcp-server** — `npx -y @railway/mcp-server`
- **github** — `npx -y @modelcontextprotocol/server-github` (requires `GITHUB_PERSONAL_ACCESS_TOKEN` env var)

## Env Vars (AI)
- `NVIDIA_API_KEY` — NVIDIA Build API key (primary LLM)
- `GROQ_API_KEY` — Groq API key (Whisper + LLM fallback)
- `LLM_TEXT_MODEL` — override NVIDIA text model (default `meta/llama-3.1-8b-instruct`)
- `LLM_GROQ_MODEL` — override Groq fallback model (default `llama-3.1-70b-versatile`)
- `WHISPER_MODEL` — override Whisper model (default `whisper-large-v3`; `whisper-large-v3-turbo` faster)

## AI Flow (post-fix)
1. AI activates **only** after pressing **«⚡ Быстрая задача»** button
2. Voice → Whisper (with Kingdom Guard terms prompt + temp=0)
3. Show transcript → user confirms or re-records
4. `analyze_intent` → draft with per-field edit buttons
5. User edits any field via inline «✏️» buttons (validated)
6. «✅ Сохранить» writes to DB
7. Supports `add_event`, `add_cyclic`, `daily_plan` intents

## Whisper Game Terms Prompt
`Kingdom Guard, альянс, клан, Башни, Стражи, Титаны, ПВП, Золото, Лава, Лава на рекорд, Грут, Духи, Поле боя злых духов, Поле боя света, Трон, Чемпионат альянса, Драконы, ОЭ, Огненная Экспедиция`

## Active Plugins / Skills
- **Caveman Mode** — full (terse responses, fragments OK)
- **karpathy-guidelines** — surgical changes, simplicity first, verify goals

## Coding Guidelines (Karpathy)
1. State assumptions before coding. Ask if unclear.
2. Minimum code that solves the problem — no speculative features.
3. Touch only what's needed. Don't refactor unrelated code.
4. Define verifiable success criteria before starting multi-step tasks.
