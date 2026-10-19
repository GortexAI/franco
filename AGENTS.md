# AGENTS.md

Notes for coding agents working on Franco. Start with `CLAUDE.md`; it covers what Franco is and how it works.

## publik API
- Base URL: https://publikhq.com/api/v1 (OpenAI Chat Completions, Responses, Anthropic Messages)
- Models: publik-fast, publik-balanced, publik-smart only; never a vendor model name
- Key: per-install `pk_` from POST /installs, stored at the publik credential path; env PUBLIK_API_KEY / PUBLIK_API_BASE_URL override
- App token: publik-app-token.txt (public by design, committed) or PUBLIK_APP_TOKEN
- 402: show error.message plus error.top_up_url only
- Never print or log a key
- Docs: https://publikhq.com/llms.txt, https://publikhq.com/developers, https://publikhq.com/skills/api.md
- In Franco: `franco/publik.py` (module), `brain.provider: publik` (opt-in, never a fallback), `franco publik link|status`; the token file is `franco/publik-app-token.txt` so wheels carry it
