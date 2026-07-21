# GA4 Skills (`ga4-skill`)

Agent skills that let **marketers — not developers —** connect to Google Analytics 4,
manage an event taxonomy, and analyze data in natural language.
No gcloud, no JSON editing: the agent runs the commands, you click and answer.

```
"Which pages got the most views last month?"
  → the agent picks the metrics, queries the GA4 Data API, and explains the result.
```

## What's included

| Skill | What it does |
|---|---|
| `ga4` | Router. Handles vague or multi-step requests ("take a look at our GA"), diagnoses your setup state, and delegates to the skills below in the right order. |
| `ga-auth` | Marketer-friendly OAuth login (browser click-through) and GA4 property selection. |
| `ga-taxonomy` | Turns your event-definition spreadsheet into a machine-readable taxonomy, and compares planned events against what GA4 actually collects. |
| `ga-use` | Natural-language analysis: event counts, users, sessions, top-N rankings, filters, period comparisons, funnels, cohorts, pivots. |

The four work together and are meant to be installed as a set.

## Install

```bash
npx skills add ogaeng/ga4-skill
```

Installs into the current project. Useful variations:

| Command | Effect |
|---|---|
| `npx skills add ogaeng/ga4-skill -g` | Install globally (available in every project) |
| `npx skills add ogaeng/ga4-skill -a claude-code` | Install for one agent only |
| `npx skills list` | Show what's installed |
| `npx skills update` | Pull the latest release |
| `npx skills remove ogaeng/ga4-skill` | Uninstall |

Works with Claude Code, Codex, Cursor, Gemini CLI, and the other agents supported by
the [Agent Skills CLI](https://github.com/vercel-labs/skills).

## Setup

Installing the skills is not enough on its own — Google requires an OAuth client
before anything can read your analytics data. There are two roles:

### Step 1 — Administrator (once per organization)

Someone with edit access to a Google Cloud project creates a **desktop OAuth client**
and hands the downloaded JSON to everyone who'll use the skills. This takes about
five minutes and is never repeated.

**Full walkthrough: [`skills/ga-auth/references/admin-setup-guide.md`](./skills/ga-auth/references/admin-setup-guide.md)** — it covers
enabling the two Analytics APIs, the consent screen (including the test-user step
most people miss), and creating the client.

You can also just ask your agent: *"Set up the GA4 OAuth client for our org"* — the
`ga-auth` skill walks through it interactively.

### Step 2 — Each user (once)

Put the JSON from Step 1 in your project, then let the agent take over:

```bash
mkdir -p .ga4
cp ~/Downloads/client_secret_XXXX.json .ga4/oauth_client.json
```

Then tell your agent:

> **"Connect Google Analytics"** / **"GA 연결해줘"**

It creates the Python environment, opens the browser for login, lists the GA4
properties you can access, and saves your choice. From there you're ready to ask
questions.

> A desktop OAuth client's `client_secret` is not a real secret (desktop apps can't
> hide one), so the same file can be shared with everyone in the organization.

### Requirements

- **Python 3.10+** — an isolated virtualenv is created at `.ga4/venv` on first use (the agent handles this).
- A Google account with at least **Viewer** access to the GA4 property.

## Using it

Ask in plain language; the agent translates to GA4 queries.

> "Which pages got the most views last month?"
> "Compare signups this month vs last month"
> "Show the checkout funnel for the last 30 days"
> "Parse our event taxonomy sheet and tell me which planned events aren't firing"

If a request is vague or spans several steps, the `ga4` router figures out where you
are and what's needed next.

## Files it creates

Everything lives in a project-local `.ga4/` directory (override with the `GA4_DIR`
environment variable).

> ⚠️ **Add `.ga4/` to your `.gitignore`** — it holds your auth token.

| File | Created by | Purpose |
|---|---|---|
| `oauth_client.json` | you (Step 2) | The org's OAuth client |
| `token.json`, `config.json` | ga-auth | Login token and selected property |
| `taxonomy.json`, `taxonomy.md`, … | ga-taxonomy | Parsed event taxonomy |
| `venv/` | shared | Isolated Python environment |

## Troubleshooting

**"Access blocked: app is in testing mode"** — the account you're logging in with
wasn't registered as a test user on the consent screen. The administrator adds it
under **OAuth consent screen → Test users**. (Not needed for Workspace orgs using
an Internal consent screen.)

**"Google hasn't verified this app"** — expected for your own unverified client.
Choose **Advanced → Continue**.

**A script fails with a missing Python module** — ask the agent to run the status
check; it reports exactly what's missing and installs it.

**The agent ignores the skills** — name one directly: *"Use the ga-use skill to…"*.

## Notes

- Location-independent: skill docs use a `{SKILLS_DIR}` placeholder and scripts resolve
  sibling-skill paths from their own installed location, so the skills work wherever
  your agent installs them (`.claude/skills`, `.agents/skills`, …). Most heavily
  tested with **Claude Code**.
- All API access is **read-only** (`analytics.readonly` + `spreadsheets.readonly`).
  Nothing is ever written back to Google Analytics.
- The agent answers in whatever language you write in, and translates error hints
  rather than pasting them raw.

## 한국어 안내

마케터가 개발 지식 없이 GA4에 연결하고, 이벤트 정의서를 관리하고, 자연어로 분석할 수
있게 해주는 에이전트 스킬 4종입니다. 한국어로 물으면 한국어로 답하며, 오류 메시지도
그대로 붙여넣지 않고 뜻을 풀어서 설명합니다.

1. **설치** — `npx skills add ogaeng/ga4-skill`
2. **관리자 1회 준비** — 조직의 Google Cloud 프로젝트에서 데스크톱 OAuth 클라이언트를
   만들어 JSON을 배포합니다. 자세한 절차는 위 관리자 가이드에 있고, 에이전트에게
   "GA4 OAuth 클라이언트 설정해줘"라고 요청해도 됩니다.
3. **사용자 1회 준비** — 받은 JSON을 `.ga4/oauth_client.json`에 두고 에이전트에게
   **"GA 연결해줘"**라고 말하면 로그인·속성 선택까지 안내합니다.
4. **분석** — "지난달 조회수 상위 페이지 알려줘"처럼 평소 말로 물어보면 됩니다.

`.ga4/`에는 인증 토큰이 들어가므로 반드시 `.gitignore`에 추가하세요.

## Maintenance

This repository is a **distribution snapshot** generated from a private working
repository. Issues and feature requests are welcome here, but please don't send PRs
against the generated files under `skills/` — they're overwritten on each release.

## License

[MIT](./LICENSE)
