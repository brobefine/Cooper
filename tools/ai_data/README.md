# Cooper Static AI Insights Generator

Pre-generates compact editorial cards (spoiler-free pitch, mood tags, viewer consensus, pros/cons, and spoiler-gated deep breakdown) into static sharded JSON files hosted in a GitHub branch (`ai-data`).

## Why Static JSON?
- **Zero API keys on user devices:** end users never paste Gemini/OpenAI keys.
- **Zero client-side VPN needed:** Cooper fetches plain static JSON from GitHub/CDN and caches it locally in SQLite for 14 days.
- **Zero server cost:** GitHub Actions runs incrementally once a night (e.g. 40 titles/day) within free quotas.

## Sharded Layout
```text
ai/
  moods.json                          # Global mood tag index for local recommendations
  en/movie/{tmdb_id // 1000}/{id}.json
  en/tv/{tmdb_id // 1000}/{id}.json
  ru/movie/{tmdb_id // 1000}/{id}.json
  ru/tv/{tmdb_id // 1000}/{id}.json
```

## Local Run
```bash
export AI_API_KEY="your_gemini_or_openai_compatible_key"
# Provide TMDB_API_KEY directly, OR COOPER_API_URL + COOPER_API_TOKEN:
export TMDB_API_KEY="your_tmdb_key"
# Optional overrides:
# export AI_API_BASE_URL="https://generativelanguage.googleapis.com/v1beta/openai"
# export AI_MODEL="gemini-3.5-flash-lite"

python tools/ai_data/generate_ai_data.py --out-dir ./ai_output --langs en,ru --limit 25
```

## GitHub Actions Setup
Add repository secrets in **GitHub Settings → Secrets and variables → Actions → Secrets**:
1. `AI_API_KEY` (works with Gemini OpenAI-compatible API, Groq, OpenRouter, or OpenAI)
2. Either `TMDB_API_KEY` **or** both `COOPER_API_URL` and `COOPER_API_TOKEN`

Optional repository variables (**Settings → Secrets and variables → Actions → Variables**):
- `AI_API_BASE_URL` (defaults to `https://generativelanguage.googleapis.com/v1beta/openai`)
- `AI_MODEL` (defaults to `gemini-3.5-flash-lite`)

Then run `.github/workflows/update-ai-data.yml` manually or let the nightly schedule build the `ai-data` branch. Cooper reads `https://raw.githubusercontent.com/brobefine/Cooper/ai-data/ai` by default (override via `COOPER_AI_DATA_CDN` in `env.local.json`).
