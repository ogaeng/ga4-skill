# GA4 Skills (`ga4-skill`)

Agent skills that let **marketers — not developers —** connect to Google Analytics 4,
manage an event taxonomy, and analyze data in natural language.
No gcloud, no JSON editing: the agent runs the commands, you click and answer.

## Install

```bash
npx skills add ogaeng/ga4-skill
```

This works with Claude Code, Codex, Cursor, Gemini CLI, and the other agents
supported by the [Agent Skills CLI](https://github.com/vercel-labs/skills).

## What's included

| Skill | What it does |
|---|---|
| `ga4` | Router. Handles vague or multi-step GA requests ("take a look at our GA"), diagnoses your setup state, and delegates to the skills below in the right order. |
| `ga-auth` | Marketer-friendly OAuth login (browser click-through) and GA4 property selection. |
| `ga-taxonomy` | Turns your event-definition spreadsheet into a machine-readable taxonomy, and compares planned events against what GA4 actually collects. |
| `ga-use` | Natural-language analysis: event counts, users, sessions, top-N rankings, filters, period comparisons, funnels, cohorts, pivots — via the GA4 Data API. |

## Requirements

- **Python 3.10+** — the skills create an isolated virtualenv at `.ga4/venv` on first use (the agent does this for you).
- **A desktop OAuth client JSON** (`oauth_client.json`) created once by an admin in Google Cloud Console. `ga-auth` explains where to click, step by step.
- A Google account with **read access** to the GA4 property.

## Quick start

After installing, just tell your agent:

> "Connect Google Analytics" / "GA 연결해줘"

The `ga4` skill will walk you through login → property selection → (optional) event
taxonomy → analysis. Then ask things like:

> "Which pages got the most views last month?"

## Files it creates

Everything lives in a project-local `.ga4/` directory (override with the `GA4_DIR`
environment variable). **Add `.ga4/` to your `.gitignore` — it contains auth tokens.**

| File | Owner | Purpose |
|---|---|---|
| `token.json`, `config.json` | ga-auth | OAuth token and selected property |
| `taxonomy.json`, `taxonomy.md`, … | ga-taxonomy | Parsed event taxonomy artifacts |
| `venv/` | shared | Isolated Python environment |

## Notes

- Location-independent: commands in the skill docs use a `{SKILLS_DIR}` placeholder and
  scripts resolve sibling-skill paths from their own installed location, so the skills
  work wherever your agent installs them (`.claude/skills`, `.agents/skills`, ...).
  Most heavily tested with **Claude Code**.
- All API access is **read-only** (`analytics.readonly` + `spreadsheets.readonly`).

## 한국어 안내

마케터가 개발 지식 없이 GA4에 연결하고, 이벤트 정의서를 관리하고, 자연어로
분석할 수 있게 해주는 에이전트 스킬 4종입니다. 설치 후 에이전트에게
"GA 연결해줘"라고 말하면 온보딩이 시작됩니다.

## Maintenance

This repository is a **distribution snapshot** — issues and feature requests are
welcome here, but changes land via releases from the private working repository.
Do not send PRs against generated files.

## License

[MIT](./LICENSE)
