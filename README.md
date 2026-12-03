# AgentRelay

Minimal, self-hosted Telegram-to-[CWA](https://github.com/kymuco/chatgpt-web-adapter) bridge. Each owner runs one local host and connects it to **their own existing ChatGPT conversation**. No central server, separate memory database, Telegram webhook, or browser extension.

> **Experimental:** CWA is an unofficial integration using a private, changing consumer ChatGPT protocol. It is not an OpenAI-supported API and may be incompatible with provider terms; review the applicable conditions before use.

## Quick start — Windows, one file

Prerequisites: **Python 3.10–3.14** on PATH and internet access for the first installation. On Windows 10/11, `curl.exe` is normally preinstalled. You do **not** need to install the CWA browser extension, run an auth wizard, or install Node.js system-wide.

```powershell
git clone -b feat/telegram-cwa-mvp https://github.com/kymuco/agent-relay.git
cd agent-relay
.\start.cmd
```

Or simply double-click **`start.cmd`** in the project folder. It calls `bootstrap.py`, which:

1. Creates `.venv` and installs packages from `requirements.txt` (only re-installs when requirements change or the package is missing).
2. Uses an existing Node.js 24+ if available. Otherwise downloads **portable official Node.js 24** to `.runtime/node.exe` (Windows x64/ARM64), checks the archive against the official SHA-256 manifest, and adds it to `PATH` **only for this process**. No administrator rights or machine-wide Node installation.
3. Copies `.env.example` to `.env` **only if missing**, then stops so you can fill it in. It never overwrites your bot settings.
4. Requires your existing local `auth_data.json` (manual authorization) and runs `agent_relay.py`. Nothing reads Chrome cookies or logs your session data.

On subsequent launches, double-click `start.cmd` again: it reuses `.venv`, `.runtime/node.exe`, `.env`, and `auth_data.json`. Setup-only mode: `start.cmd --setup-only` (does not launch the bot or require credentials). The Node runtime is still used internally by CWA, but installation is automated and private to AgentRelay.

If you prefer **manual** setup, this also remains supported:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# Fill .env and place auth_data.json; requires Node.js 24+ on PATH
.\.venv\Scripts\python.exe agent_relay.py
```

Create your own Telegram bot with [@BotFather](https://t.me/BotFather), add it to **one private group**, then fill `.env`:

- `TELEGRAM_BOT_TOKEN` — your bot token, stored locally.
- `TELEGRAM_CHAT_ID` — negative numeric group ID.
- `ALLOWED_USER_IDS` — *numeric* Telegram user IDs allowed to invoke the bot (typically you and your friend).
- `CWA_CONVERSATION_ID` — ID from your own existing `https://chatgpt.com/c/<id>` conversation. For Project chats, extract the last `/c/<id>` component.
- Optionally set both `PEER_BOT_USERNAMES` and `PEER_BOT_IDS` for your friend's bot. Otherwise **no other bots** can invoke it.

**Authorization:** visit `https://chatgpt.com/api/auth/session` **in your already signed-in browser**, save the complete returned JSON locally as `auth_data.json` next to `agent_relay.py`. This contains credentials. Do not send it to friends, Telegram, GitHub, or issues; do not paste it into this chat. CWA's auth parser supports this raw session JSON (`accessToken` and `sessionToken`), so there is no conversion step. A standalone GET outside your authenticated browser may return an unauthenticated response. You can also choose a previously created CWA `auth_data.json` and point `CWA_AUTH_FILE` at it.

Then rerun **`start.cmd`** to launch the bot. If you deliberately chose manual setup and already have Node.js 24+ on PATH, you can instead run:

```powershell
.\.venv\Scripts\python.exe agent_relay.py
```

The bot now responds only in the allowlisted Telegram group, to `@YourBot`, human Reply, or a configured `BOT_ALIASES` name from allowlisted users. It ignores **all private messages**, anonymous senders, other groups, and strangers in your group. Each person runs the same program with their own `.env` and `auth_data.json`. The bootstrap script never authenticates automatically; it only installs dependencies and starts the bot.

### Bot-to-bot

Telegram's bot-to-bot group delivery depends on BotFather configuration (Bot-to-Bot Mode). For text `@mentions`, privacy mode may also need adjustment; check Telegram's current bot settings. On **both PCs**, configure the other bot's numeric ID **and** username as an allowlisted peer. Never exchange tokens or session files. Peer bots activate via explicit `@mention` or `/relay@Peer` command, and chains stop after one bot-to-bot hop.

### Group awareness and controlled bot-to-bot handoff (v0.2)

- Ordinary text from configured `ALLOWED_USER_IDS` and verified peer bots is retained in an **in-memory buffer** (default 30 messages) when Telegram delivers it, even without an @mention. No ChatGPT request is made for an ordinary unaddressed message. The buffer is sent to your **own selected ChatGPT conversation** as untrusted quoted context only on the next authorized invocation; both users should consent to sharing group context with both ChatGPT accounts.
- Human messages still require `@BotUsername`, a Reply, or optional `BOT_ALIASES`. Automatic spontaneous responses to casual chat are intentionally **off**.
- The AI can deliberately hand the floor to a configured peer by including `[[handoff:PeerBotUsername]]` anywhere in its answer. AgentRelay validates that the username is allowlisted, removes the marker, and adds a Telegram `/relay@PeerBotUsername` command mention, which Telegram delivers under bot-to-bot command rules. A leading `@PeerBotUsername` in a human-triggered model reply is also normalized to that command. **A response to another bot cannot hand off again**, so there is no automatic ping-pong.
- Configure `PEER_BOT_USERNAMES` **and** `PEER_BOT_IDS` on both PCs; in BotFather enable Bot-to-Bot Communication Mode and disable Group Privacy for group-context delivery. Telegram delivery is still subject to server-side rules.
- Example: human says `Рагна, обсуди с Mirri эту идею`; Ragna may reply `Мой аргумент... [[handoff:MirriMmannnBot]]`, and the relay emits a message starting with `/relay@MirriMmannnBot`. Mirri can reply once, then stops.

### Security & limits

- **Default deny:** one `TELEGRAM_CHAT_ID`, explicit human IDs, explicit peer bot IDs/usernames, plus `@mention`/Reply. This is enforced **before** a request goes to CWA. Public Telegram bot profiles and private `/start` messages do not grant model access.
- Both `.env` and `auth_data.json` are ignored by Git. Verify `git status` before pushing. The existing ChatGPT conversation may contain **private history** that could leak into group replies: choose the conversation consciously. Keep the group private.
- First-run Telegram backlog is skipped. Each processed update is recorded before attempting CWA to prevent automatic replay of ambiguous writes; a crash at that moment can lose an update. No automatic CWA retries, file uploads, auto-responses to ambient chat, or autonomous conversations.
- Allowed unaddressed group text is buffered locally (last `GROUP_CONTEXT_LIMIT=30` entries by default) and passed to ChatGPT **only when an addressed turn occurs**. Group history is in RAM, truncated per message, and lost at restart. For a more natural call, set `BOT_ALIASES=Ragna,Рагна` on the owner PC and `BOT_ALIASES=Mirri,Мирри` on the peer PC. Disable this context with `GROUP_CONTEXT_LIMIT=0`. Model context-window limits still apply even though ChatGPT retains the chat history.
- Telegram has a 4096 UTF-16-unit text limit; replies are split into safe plain-text chunks. The program requires connectivity and a running PC. Full live E2E testing still requires each owner's credentials and bot token.

### Why Node.js is still used

CWA `BrowserlessHTTPClient` executes a JavaScript protocol module under **Node.js 24+**. `start.cmd` can download a portable Node binary automatically, so no system-wide installation is required. This is **not** a Node-free CWA transport. Node is never downloaded from Telegram or ChatGPT; the archive is retrieved from the official Node.js distribution host and checked against its published SHA-256 checksum. A truly Node-free version would require separate CWA engineering.

Offline tests (no credentials used):

```powershell
python -m unittest discover -s tests -v
```

MIT licensed. CWA, Telegram, and ChatGPT are separate products.


### Ongoing bot-to-bot Reply dialogue (opt-in)

New in v0.3: to let two separate assistants keep replying to each other, both
owners set \`PEER_REPLY_MODE=on\` and optionally
\`PEER_REPLY_WINDOW_SECONDS=900\` in their existing \`.env\`. A configured,
verified peer initiates with \`/relay@TargetBot\`; then the assistants continue
using **Telegram's native Reply** on each other's messages. **/reply is not a
Telegram command.** An addressed human message can trigger an initial
\`[[handoff:PeerBot]]\` marker (or a leading \`@PeerBot\`) to start a session.
A bot's message without a direct Reply or addressed /relay command is ignored.

There is no fixed **message-count** limit, but an interaction has a fixed
wall-clock window (15 minutes by default, 60–7200 seconds supported) and
does not persist across program restarts. To stop, a permitted human types
\`/stoprelay\` in the shared group; both running bots should see this with Group
Privacy off. The responding model may end the dialogue with
\`[[stop_dialogue]]\`. Session expiry and CWA request failure stop further Reply
routing; no automatic retry of ambiguous conversation writes.

When a reply contains multiple Telegram chunks, only its last chunk is sent as a
direct Reply, preventing multiple parallel triggers. This is experimental;
check both bot logs and agree on sharing chat messages with both ChatGPT accounts.
Using GPT-6 High can generate long runs of substantial latency and usage.


### Telegram multimodal bridge (experimental v0.4)

- Images: allowed humans can send photo or image-document; their bytes are passed to
  the existing CWA conversation. Image generation is requested by normal prompts
  ("Рагна, нарисуй ..."), and ready generated images are retrieved through CWA's
  canonical \`get_generated_images\` and verified \`handoff_generated_artifact\`.
  If generation is not ready, send \`/images@YourBotUsername\` later in the same
  running process. No fabricated public image URLs.
- Files: PDF (extractable text, max 80 pages), DOCX, UTF-8 TXT/MD/PY/JSON/CSV/
  JS/TS and other listed source files are read as untrusted document content in
  the model prompt. Scanned PDFs require OCR and are rejected with an explanation.
  CWA-generated sandbox file links are sent back using CWA's verified artifact
  handoff, restricted to filenames/extensions and a 10 MB limit.
- Voice: a Telegram voice message is transcribed by the supplied
  \`cwa_dictate.py\` via the ChatGPT dictation endpoint. Responses to voice
  messages are spoken via supplied \`cwa_tts.py\` (Read Aloud AAC), then converted
  to OGG/Opus using FFmpeg for Telegram \`sendVoice\`. Text responses are also
  retained. To request a voice reply to text, send \`@YourBot /voice расскажи ...\`.
  \`VOICE_REPLY_MODE=off|on_voice|always\` controls automatic speech.
- Formatting: a restricted safe Markdown-to-Telegram-HTML renderer supports
  bold, italics, code blocks, inline code, blockquotes, headings and HTTP links;
  escaping prevents arbitrary model-written HTML from being sent as markup.

Set \`MEDIA_ENABLED=on\`, \`MEDIA_AUTO_REPLY=on\`, \`VOICE_REPLY_MODE=on_voice\`
and \`MAX_MEDIA_MB=10\` in each owner's \`.env\`; group and user allowlists
still apply. CWA module files are included in the repository for reproducibility.
Audio processing requires FFmpeg (Windows installation example:
\`winget install Gyan.FFmpeg\` and restart the PowerShell session).
No new browser extension is required. These ChatGPT endpoints are unofficial and
may change without notice. Inbound documents are sent to the owner's ChatGPT
conversation; users should agree on group sharing and avoid sending secrets.
The local isolated tests mock external requests; successful live Telegram/CWA
image generation, voice and PDF handling remain to be verified by each owner.

### Fix: continuous peer Reply without typed /reply

When `PEER_REPLY_MODE=on`, **either** a verified peer's `/relay@Bot`
command **or** its ordinary `@Bot` mention starts a native Telegram Reply
session. Replies are sent with Bot API `reply_parameters.message_id`; there
is no literal `/reply` command in the message body. Subsequent direct
Replies within the session are accepted without another @mention. The
existing session timeout, `/stoprelay`, actor allowlists and
`[[stop_dialogue]]` behavior still apply.

### Literal /relay@Bot handoff on every active peer turn

For active bot-to-bot conversations (`PEER_REPLY_MODE=on` on both hosts),
AgentRelay now **writes a real visible** `/relay@PeerBot` command at the beginning
of each outgoing bot reply. This is not left to the language model and is
not the literal `/reply` command. Native Telegram Reply metadata is also
attached. When the answer is split into chunks, only the final chunk is
directed to the peer to prevent multiple independent replies.

For example: Ragna sends `/relay@mirrimmannnbot 3/6, твой ход`,
Mirri sends `/relay@ragnacobot 4/6, продолжаем`. Verified bot identity,
conversation timeout, allowed chat, `/stoprelay` and
`[[stop_dialogue]]` still govern routing. With `PEER_REPLY_MODE=off`, no
automatic peer command is inserted.

### Unsolicited GIFs, MP4s, and other unsupported media

Telegram often sends animated GIFs as MP4 documents. AgentRelay now filters
unsupported documents, animations, videos, stickers, and audio from metadata
before download or CWA submission. In regular group chat these are **ignored
silently**, even with `MEDIA_AUTO_REPLY=on`. An explicitly addressed unsupported
attachment receives one explanatory reply instead of an exception.

To prevent auto-replies to ordinary photos, voice and supported documents too,
set `MEDIA_AUTO_REPLY=off` in the existing local `.env` and restart.
The shipped `.env.example` now defaults to `off`; it never overwrites
an existing `.env`.

### Natural spoken answers: /voice and /both (v0.5)

- With `VOICE_REPLY_MODE=on_voice`, `@YourBot /voice Привет` sends **only a Telegram voice message**. `@YourBot /both Привет` sends the **text and voice**. A regular addressed text message remains text-only.
- A Telegram voice input (when accepted by the ordinary addressed-message or `MEDIA_AUTO_REPLY` gate) produces **voice only** by default. If `MEDIA_AUTO_REPLY=off`, voice inputs still need an addressed caption or a Reply to the bot; it is not an ambient listener.
- With `VOICE_REPLY_MODE=always`, ordinary human turns remain text+voice (prior behavior); explicit `/voice` requests voice-only. `VOICE_REPLY_MODE=off` disables voice synthesis, including explicit requests.
- Commands can also target the bot: `/voice@YourBotUsername` and `/both@YourBotUsername`. In a group with two bots, a bare `/voice` does not automatically address either bot. This prevents unintended double replies.
- For speech delivery the model receives **per-turn guidance** to use the listener's language, natural spoken sentences, brief responses, and no Markdown, URLs, code fences, emojis, or delivery markers. The model's generated text stays in the private CWA conversation but is **not sent to Telegram** when voice-only TTS succeeds.
- If TTS synthesis or Telegram voice delivery fails, voice-only mode falls back to **one text answer**. No extra CWA send or automatic retry of uncertain voice delivery occurs.
- Bot-to-bot `/relay@Peer` traffic remains text-only even if `VOICE_REPLY_MODE=always`.

### Reply to someone else's photo or GIF

An authorized human can address the bot in a **text reply** to a previous
Telegram photo, image document, or GIF/MP4 animation:
`@ragnacobot Что происходит на этом GIF?`. AgentRelay reads one
`reply_to_message` level and attaches the quoted photo to CWA. GIF and MP4
replies yield up to three small JPEG frames sampled from the first six seconds
through FFmpeg. Frame samples are **not video understanding**: no audio,
unseen motion, or events outside the sampled seconds are available.
All downloads retain the 10 MB limit and safe Telegram-domain handling.
Unaddressed replies remain silent even with `MEDIA_AUTO_REPLY=on`; ordinary
unaddressed GIFs continue to be ignored. GIF support requires FFmpeg on the
host. If Telegram omits media identifiers in the quoted message, the bot
cannot retrieve those bytes.

### Emergency /stop and /resume (Ragna and Mirri independently)

Send `/stop@ragnacobot` to stop Ragna or `/stop@MirriMmannnBot`
to stop Mirri. Send corresponding `/resume@...` to resume; bare `/stop`
and `/resume` are understood by **each bot** in the group. Only allowlisted
human Telegram IDs can control the bot; peer bots and model output cannot.
Control commands are never sent to ChatGPT. They bypass per-turn cooldown
and are accepted while a separate worker is waiting on CWA/TTS. An in-flight
CWA submission cannot be reliably cancelled, but its response is invalidated:
no new Telegram text, voice, image, or document should be sent from that
generation after the stop has been processed. Network sends already underway
cannot be recalled or guaranteed to be cancelled. Work queued before stop
is invalidated even if resume happens quickly.

Stop state is persisted in `CONTROL_FILE=.agent-relay-control.json` and
survives process restart. The stopped bot discards new requests until resume.
Unlike `/stoprelay` (which only closes a bot-to-bot session), `/stop`
disables all AI responses and aborts session continuity.

### Smart Catch-up after offline downtime

With `CATCHUP_MODE=smart` (default), a previously launched bot drains
Telegram updates waiting at startup **without calling CWA for each old
mention**. It gathers up to 100 recent trusted text/caption messages from
the selected group (within `CATCHUP_MAX_AGE_MINUTES=180`), including subsequent
human and peer messages to determine whether earlier questions were resolved.
It requests exactly one read-only *recovery review* in its existing CWA
conversation, and sends **at most one** plain Telegram reply if the model
returns a valid `{"decision":"reply","text":"..."}` JSON object.
If it returns `{"decision":"silent","text":""}`, it stays silent.
The reply never adds `/relay@` or a handoff marker, so no automatic old
bot-to-bot conversation is restarted.

Historical commands and action requests are redacted from the review prompt,
and are NEVER replayed as actions. Old attachments are not downloaded.
A model instruction asks for zero tools, but CWA Direct HTTP does not
provide a hard no-tools switch; do not rely on this text-only instruction
as a security boundary for connected external tools. If this matters to
your setup, set `CATCHUP_MODE=off` until you have a tool-disabled
read-only model path. An emergency `/stop` or `/resume` sent while
offline is applied silently in chronological order before catch-up.
A first-ever launch retains the old protective behavior (skip backlog).
`CATCHUP_MODE=off` also drains and skips old messages instead of replaying
all past mentions, but it does not summarize them. Newly arriving messages
still receive normal responses.

A human can send `/catchup@YourBot` to retry the stored startup review
if it produced no reply (the in-memory snapshot disappears at restart).
New messages arriving **after** startup are processed normally. Telegram
may not deliver every group message, depending on privacy settings.
Only retained Telegram Bot API updates can be reviewed; full historical
group chat backfill is not available.

### Fast daily startup (no start.cmd, no double Ctrl+C)

After your initial setup, launch AgentRelay directly from PowerShell:

```powershell
cd W:\dev\agent-relay
.\.venv\Scripts\python.exe .\agent_relay.py
```

With an active `(.venv)`, `python agent_relay.py` works too. The new
`.\run.ps1` does the same single-process launch, provided your PowerShell
script policy allows local scripts. If in doubt, use the direct Python command
above: no batch process, no CMD `Terminate batch job? [Y/N]` prompt.
The bot now adds the previously installed `.runtime/node.exe` to PATH itself.
No bootstrap, dependency check, or Node version probe runs at every start.

`Ctrl+C` stops the bot with a single clean shutdown line. Active pending
worker output is invalidated without persisting a Telegram `/stop` state.
`start.cmd --setup-only` remains the initial setup and update command.
Legacy `start.cmd` still exists but may show Windows batch termination prompts.

#### Logs

```ini
LOG_LEVEL=normal
LOG_FILE=logs/agentrelay.log
```

At `normal` the console reports start, stop, catch-up summary, emergency
pauses, and important failures — **not every reply or update**. Use `debug`
temporarily for update IDs and per-reply diagnostics; `quiet` shows just
warnings/errors. The diagnostic file is rotated (three files of up to
512 KiB each), logging event metadata but never Telegram message bodies,
CWA prompts, or credentials. Set `LOG_FILE=off` to disable file logging.

### Ragna + local Codex CLI (experimental, opt-in)

AgentRelay supports explicit, authorized delegation from Ragna to Codex CLI.
Only allowed humans in the configured Telegram group can start local work.
Ordinary messages, peer bots, historical catch-up, and model output cannot start work.

1. Install and sign into the official Codex CLI on this PC; check: `codex --version`.
2. Prepare a separate, disposable or trusted Git checkout with NO `.env`,
   `auth_data.json`, private keys, credentials or private files.
3. Add to AgentRelay's LOCAL `.env` (do not commit this file):

    WORK_ENABLED=on
    WORK_PROJECTS=demo=W:\dev\agentrelay-codex-sandbox
    WORK_STATE_FILE=.agent-relay-work.json
    WORK_TIMEOUT_SECONDS=600
    WORK_MAX_ROUNDS=2

4. Start Ragna with `python agent_relay.py`.
5. In the Telegram group, as an allowed human:

    /work@ragnacobot start demo Найди один небольшой баг и исправь его, затем запусти тесты.

Use `/work@ragnacobot status` to inspect current work and
`/work@ragnacobot stop` to interrupt it. The global `/stop@ragnacobot`
also cancels local work. `/resume` never automatically replays stopped work.

Ragna uses her EXISTING CWA ChatGPT conversation to plan and review each
Codex iteration. Codex receives only bounded delegation text and is
launched non-interactively with `exec --json --sandbox workspace-write`
and `--ask-for-approval never`. At most two coding iterations are permitted
by default. Codex work changes files in the selected local workspace;
there is NO automatic git push, commit, merge, or system-wide shell API.
Inspect git diff before accepting changes.

Security: The operator-selected workspace is a routing allowlist, not
an OS security boundary. Verify Windows Codex sandbox enforcement on your
installed Codex version. Codex prompts forbid network publishing, touching
secrets, and leaving the workspace, but text alone cannot enforce that.
Existing CWA chats may also have live connected tools; the Gateway cannot
hard-disable those ChatGPT connectors by prompting alone. Never opt in
for a checkout containing secrets or for a machine session with excessive
rights. Child Codex processes do NOT inherit AgentRelay's Telegram and CWA
environment variables, and a CMD npm launcher is bypassed for safer argv.

Work status is saved to `.agent-relay-work.json` and never automatically
replayed after an interruption/restart. CWA and Codex work is serialized
through one worker; `/work status`, `/work stop` and `/stop` bypass it.
Mocked CI tests cover this flow; live Codex + Telegram testing is still required.

#### Separate local-execution authority

WORK_ALLOWED_USER_IDS is REQUIRED when WORK_ENABLED=on. Set it to only
your own Telegram numeric user ID. These IDs must also appear in
ALLOWED_USER_IDS, but the two fields are intentionally independent:
someone allowed to chat with Ragna is not automatically allowed to
modify your local files. Unauthorized /work commands are ignored.

Example in local .env: WORK_ALLOWED_USER_IDS=123456789

#### Python test runner and work timings

On Windows, Codex's own shell may not resolve `python` or `py`, even when
AgentRelay is started in an activated `.venv`. The gateway now supplies
an exact trusted Python executable to the Codex worker, defaulting to
the Python running AgentRelay itself. To override, configure an existing
absolute interpreter path in local `.env`:

    WORK_PYTHON=W:\dev\agent-relay\.venv\Scripts\python.exe

Codex is told to use that executable for tests, and to create files
directly in the configured project workspace, not a nested alias folder.
OS sandbox rules may still block an external interpreter; verify this
on your local Windows version rather than disabling isolation.

With `LOG_LEVEL=debug`, log entries now separate **Ragna decision latency**
from **Codex execution duration**. Normal logging only shows the final
total duration and the number of Codex rounds. The 2-round budget is a
maximum, not a requirement: Ragna can finish after the first round.
Set `WORK_MAX_ROUNDS=1` for simpler tasks at the cost of losing an
automatic correction pass. `CATCHUP_MODE=off` skips startup catch-up
and its additional ChatGPT review request, if that trade-off is desired.

Successful orchestration means the workflow finished, **not** that tests
passed: check Codex's exact test results. A report of zero tests passed
must not be treated as a verified implementation.

### CWA request lifecycle diagnostics (debug)

`LOG_LEVEL=debug` now reports each actual outbound CWA **chat turn** (not
low-level HTTP calls) with a local request number, purpose (`chat`,
`catchup`, `work#N.planM`, `work#N.final`), dispatch time, completion
status, and duration. It does **not** print prompt text, model response,
conversation IDs, auth data, or exception messages. Normal logs remain quiet.
The local rotating file also includes these debug events. This is useful
for seeing whether a slowdown is in Ragna/CWA or the subsequent Codex task.
Note: this does not capture CWA-internal tool invocations or HTTP retries.

### Ragna background GitHub developer + coordinator (opt-in)

The primary Telegram/ChatGPT Ragna conversation remains responsive while a
**separate Ragna-work coordinator** delegates an authorized task to a
**separate GitHub developer ChatGPT conversation**. Both are persistent:
their IDs are saved in `.agent-relay-work-chats.json` (ignored by Git).
Each lane has its own BrowserlessHTTPClient instance. The main Ragna chat,
work coordinator, developer, and catch-up all explicitly request
`model="gpt-6", reasoning_effort="high"` on every ChatGPT send.
An existing conversation's historical creation model cannot be retroactively
changed. The CWA request flags are explicit but platform/server model
selection has not been independently attested.

To try the new worker route, provide a **real GitHub repository you own**
and a dedicated clean local checkout of that very repository with a matching
GitHub `origin`. Do NOT authorize a directory with secrets or unrelated data.

    WORK_ENABLED=on
    WORK_EXECUTOR=github
    WORK_ALLOWED_USER_IDS=<your-numeric-telegram-user-id>
    WORK_PROJECTS=demo=W:\dev\your-separate-github-test-checkout
    WORK_REPOS=demo=<owner>/<actual-repository-name>
    WORK_CHAT_STATE_FILE=.agent-relay-work-chats.json
    WORK_LOCAL_VERIFY=off

Then launch `python agent_relay.py` and send:

    /work@ragnacobot start demo Create a small harmless feature in a new
    branch and report its exact GitHub commit SHA. Do not merge or publish.

The worker conversation is **created lazily on the first task**, not at
process startup. The coordinator gives the worker one authorized task;
the developer is instructed to use its GitHub connector and return strict
`status`, `repository`, `branch`, `commit_sha`, `summary` JSON. An unavailable
connector or required new approval is a **blocked** result, never success.
AgentRelay independently compares the claimed branch/SHA with the remote
ref through `git ls-remote` using the local checkout's allowlisted GitHub
origin. No worker statement alone is treated as proof.

With `WORK_LOCAL_VERIFY=off` (default) no checkout, local code execution
or Codex run occurs. A successfully verified GitHub branch is reported to
Ragna and you for review. With `WORK_LOCAL_VERIFY=on`, AgentRelay first
rejects a dirty working tree, fetches the EXACT branch and SHA, switches
the separate checkout to that commit, and invokes Codex with a `read-only`
sandbox to attempt tests. This opt-in may execute UNTRUSTED REPO CODE;
only use it in an isolated machine/workspace that you control. A sandbox
or prompts alone cannot guarantee arbitrary test code is harmless.
Run the new GitHub mode in a separate disposable checkout, not in AgentRelay
or another sensitive project.

Background work is independent from ordinary Ragna chat, but CWA's shared
account and private protocol have not been verified for simultaneous
high-effort requests on the user's Windows system. Cancellation discards
any late response; it cannot reverse a GitHub commit already produced by
the remote worker. No automatic retry after ambiguous CWA writes, no
automatic merge/push-to-default-branch, and no automatic resumed task on restart.
Only your explicitly listed `WORK_ALLOWED_USER_IDS` can start or stop local
tasks, independently of other people allowed to chat with Ragna.

**Tool boundary:** consumer ChatGPT connectors might be present in the new
worker conversation, but CWA's Direct HTTP path does not independently
guarantee connector execution/approval parity with the website. Validate
the first real branch creation and GitHub SHA before trusting live execution.

### Natural conversation and Telegram Rich Messages (opt-in)

Ragna now favors natural short replies in everyday chat; for technical
explanations, use structured formatting without forcing headings everywhere.

Enable natural work with `NATURAL_WORK_ENABLED=on` only when both
`WORK_ENABLED=on` and `WORK_EXECUTOR=github` are already configured.
An authorized human can address Ragna, use an imperative, and name a
single allowlisted project alias or its repository short name:

    Рагна, создай калькулятор и тесты в github-workspace

Questions such as 'Рагна, как думаешь, стоит ли создать калькулятор?'
remain ordinary conversation. Ambiguous project references and
unaddressed group chat cannot trigger work. The classifier deliberately
does not treat 'да, давай' or old quoted messages as authority.
The explicit /work command remains available for other phrasings.

While a GitHub job is running, the allowed human can add requirements:

    Рагна, учти деление на ноль
    Рагна, добавь ещё тест ошибок

The Host stores amendments durably until the next worker checkpoint.
The existing persistent coordinator and developer chats attempt the
update on the SAME task branch, and the remote SHA is verified again.
The allowed number of developer passes is WORK_MAX_ROUNDS (default 2).
If an amendment arrives too late or the iteration budget is exhausted,
the job is marked needs_review, and unprocessed changes are explicitly
reported; they are not silently claimed to have been implemented.
No cancelled/ambiguous CWA sends are replayed automatically, and
stopping AgentRelay cannot undo a remote commit already created.

Telegram supports native Rich Messages. Set TELEGRAM_RICH_MODE=auto
to send only structured Markdown replies (headings, lists, code blocks,
tables) using sendRichMessage with rich_message.markdown. Ordinary chat
and inter-bot handoffs keep their existing sendMessage HTML behavior.
Default off is conservative: if Telegram rejects a rich send, AgentRelay
does not automatically resend because an ambiguous write may already
have been delivered. Set the option back to off if needed.

Both options are independent. They add no new CWA model, auth or agents.
All CWA conversations still explicitly request gpt-6 and high.
All local work still requires numeric user and project/repository allowlists.

### Generated images in Telegram (async readback)

Natural requests such as 'Рагна, сгенерируй картинку кота',
'Рагна, сделай мне изображение города' or 'Рагна, нарисуй кота'
now trigger the image-delivery path when MEDIA_ENABLED=on.
The ChatGPT send still requests GPT-6 High; actual image generation is
up to the product's available capabilities. AgentRelay cannot assume
an image was created from the assistant's text alone.

After the CWA chat turn, AgentRelay polls CANONICAL read-only image
observations in a separate CWA client for a bounded period (about
71 seconds total). This does not block normal Ragna replies. Once a
new ready image is observed, its generated artifact bytes are verified
through CWA handoff, then sent as Telegram photo or document.
An immediate empty observation is NOT proof the image failed.
If no ready artifact appears, Ragna reports that it was not confirmed;
the user can later check with /images@ragnacobot without rerunning
generation. The command only checks the image already requested.
Images observed in the conversation before the request are excluded.
The read-only polling does not run image generation again.

Important: if Telegram upload completion is ambiguous, the image is
marked as already attempted and is NOT automatically sent a second
time. A later generation request supersedes any previous monitor;
the initial image may still be present in ChatGPT history.
The monitor stops on /stop, /resume epoch change, or AgentRelay shutdown.
Use LOG_LEVEL=debug for intent recognition, discovery counts and
transfer outcome without logging prompts, generated content or tokens.

This path is experimental because the CWA readback and generated
artifact handoff depend on changing ChatGPT consumer endpoints.
MEDIA_ENABLED=off disables image delivery; MAX_MEDIA_MB limits size.

### Telegram typing presence + GitHub live progress (opt-in)

Use CHAT_TYPING=on to show Telegram's native 'typing...' while the
main Ragna conversation is waiting for CWA to answer. One ephemeral
sendChatAction typing signal is emitted immediately and refreshed at
most once per four seconds, then stopped on reply, error or /stop.
This is not a background GitHub progress indicator. Typing is not
shown for the entire developer job. Telegram itself clears it after
at most five seconds or after a bot message.

Use WORK_LIVE_PROGRESS=on with the existing GitHub work backend to
create ONE editable status message at task admission. WorkProgress
persists the real Telegram message ID in WORK_PROGRESS_FILE, and
changes that exact message using editMessageText/HTML as the Host
advances through its actual states: coordinator planning, developer
working, remote SHA check, optional local test, final review and
completed/failed/needs_review/stopped. No fake percentages and no
new ChatGPT request. The already existing single final result report
is still sent as a separate notification so completion is visible
even if the status message has scrolled out of view.

Status contents are safely HTML escaped and bounded. A failure
to edit a status message does not lead to a duplicate message or
automatic resending of a potentially successful write. /work stop
and /stop mark the active card stopped. On restart, an interrupted
job's old card is marked interrupted, never resumed automatically.
Task progress isn't simulated while no work is happening.

WORK_LIVE_PROGRESS works independently of TELEGRAM_RICH_MODE; it
uses standard HTML sendMessage/editMessageText for broad client
compatibility. Normal Rich Messages for model responses are unchanged.
CHAT_TYPING and WORK_LIVE_PROGRESS are both off by default; enable
one or both in .env. They don't require another model, new CWA
conversations or a Codex API key.

### Three Telegram work-card detail levels (when WORK_LIVE_PROGRESS=on)

New GitHub tasks have a single task card, updated in place.
On success, the compact card itself shows the result, confirmed commit
and any test count explicitly reported by the trusted GitHub Developer.
AgentRelay no longer duplicates the entire Coordinator transcript into
the group after a successful card edit.

Inline buttons below each card:

- Подробнее: edit the SAME card with bounded Developer summary, filenames,
  test results, remote branch/SHA, and verification details.
- Свернуть: return the SAME card to its compact format.
- Журнал: send a separate agentrelay-work-N.txt with saved Host stage
  events, time stamps, a bounded Developer report, and verification metadata.
- GitHub: link to the specific verified commit, shown only for validated
  repository/commit identifiers and verified remote SHA.

Buttons are display-only and never start, stop, merge or modify tasks.
Telegram callback_query updates are independently checked against the
numeric allowlisted human user, the configured group chat, the exact
original Telegram card message_id, and a persisted task ID. Other
users/bots or fake/stale callbacks receive no document and cannot edit
the card. Repeated journal downloads have a 20-second cooldown.

The task-card state file also stores a bounded history of the last
30 task cards, so their buttons survive AgentRelay restart and continue
working after another job begins. Older records are pruned in FIFO ID
order; initial legacy cards without buttons remain as they were.
History is local data and never grants execution authority.

Technical journal contents are intentionally narrow: no CWA secrets,
full prompts, raw source code, or unfiltered model/tool transcripts.
Developer-reported test success is shown naturally in the user card;
the technical journal separately records its source as Developer and
the Host's own remote SHA verification.

If a Telegram status-card edit fails or a card ID was not captured,
AgentRelay sends one concise fallback result instead of retrying
an ambiguous edit. This avoids a missing completion while keeping
ordinary successful task completions to one updated card.

Tip: if WORK_LIVE_PROGRESS=off, AgentRelay continues using ordinary
plain result messages; no callback UI is emitted.

### Task Conversation v1: Reply-to-card and confirmed stop

With WORK_LIVE_PROGRESS=on and the GitHub backend enabled, replying to
an actual Ragna task card binds that Telegram message to the card's exact
persisted work ID, not the most recent task. Telegram sender/bot IDs and
the exact card message_id must match. Replies to arbitrary messages,
forwards or other assistants cannot acquire task authority.

- 'Reply' -> 'Что там?' responds immediately from saved Host state,
  without any ChatGPT model request.
- 'Reply' -> 'Рагна, почему использовала unittest?' routes a normal
  GPT-6 High conversation question to Ragna with bounded, read-only
  context about precisely that card. Questions do not become a new
  work request; they do not call Developer/Coordinator.
- 'Reply' -> 'Добавь ещё проверку деления на ноль' is admitted into
  the existing human amendment queue only when the exact bound task is
  active, the caller is in WORK_ALLOWED_USER_IDS, and the project matches.
  The card shows queued amendments, and existing WORK_MAX_ROUNDS bounds
  whether the Developer will apply them. Late changes are not claimed
  as completed. An old task's Reply can NEVER amend a newer task.
- An explicit Reply mentioning a different allowlisted repository is
  rejected without forwarding it to CWA or GitHub.
- 'Reply' -> 'Останови работу' explains that the Stop button must
  be used; arbitrary text does not stop the task.

While active, a card includes the Telegram button 'Остановить задачу'.
Pressing it shows 'Да, остановить' and 'Отмена' instead of immediately
stopping. Only authorized work users can request/confirm. Confirmation
is bound to the original exact card, task ID and requesting numeric
Telegram human ID; it expires after 60 seconds. WorkState.stop compares
the expected task ID atomically. Old buttons can never stop a later work.
Stop cancels further AgentRelay steps but cannot roll back an existing
remote GitHub commit.

Telegram card edits for buttons and amendment counts are asynchronous,
so a slow Telegram API should not hold up polling or /stop.
No new agents, model providers, repositories, permissions, or automatic
merges are introduced by this feature. Normal conversation and ordinary
peer-bot routing are unchanged.

Manual smoke test: create one tiny work task; while in progress Reply
to its card with a question and then an explicit amendment. Verify the
pending count and resulting review. Press Stop on a fresh long-running
task, cancel once, then confirm; check it never changes a different task.

## Native Agency 0.1 (NA-00 / NA-01)

Baseline: 37ee20b9; 159 passing tests in Actions run 45049284308.
This branch introduces main-assistant action proposals without execution.
The primary ChatGPT turn still returns natural text; no extra classifier or CWA
send. A single final [[agentrelay_action]] JSON trailer carries version 1, a
fresh turn token, action and arguments, followed by [[/agentrelay_action]].
The Host removes it before Telegram/TTS and records a local observation only.
Supported: start_work, get_work_status, get_work_result, amend_work.

To test, use ACTION_MODE=observe and ACTION_OBSERVE_READ_ONLY_ACK=on with a
**dedicated test conversation/account whose write-capable native connectors
are disabled or read-only**. The acknowledgement is an operator statement,
not verification of provider permissions. A prompt alone cannot prevent
native connector writes. Do not test against write-capable main chats.
Keep WORK_ENABLED=on and existing project mappings for discovery.
Observe mode bypasses legacy natural and Reply-based work classification,
blocks explicit /work start too, and never sends proposals to executors.
/stop, /resume, /work status, ordinary Telegram conversation, media and
peer dialogues remain available. No proposals admitted from peers, ambient
media, historical catch-up or users without work permissions. Observe is
about AgentRelay work, not disabling all ChatGPT capabilities.

The local journal .agent-relay-action-observations.json records the last 100
eligible turns: no_action/proposed/rejected, source IDs and proposed arguments.
No full prompt/response or turn token is stored. Arguments can contain sensitive
project details; keep the file local, ignore custom paths in Git, never execute
journal entries. Use separate state files per bot.

Manual smoke: discuss a change, explicitly forbid changes, request a task,
agree to a prior concrete plan, ask about an existing task via Reply. Compare
the journal to expected intent. Verify no new task/Coordinator/Developer call.
Check both bot profiles and /stop during CWA. ACTION_MODE=off restores legacy
behavior, without work-state migration. NA-02 admission, execution, result
feedback and shared tasks are NOT implemented by NA-01.

## NA-01.1: response integrity

This experimental branch pins CWA commit 0c0af75e (PR 259) instead of the
older PyPI build. Run start.cmd after pulling so bootstrap installs changed
requirements in .venv (Git and network access required). Main chat and catch-up
request verify_final_text=True by default. It adds a read, not a model turn;
if the completed message cannot be verified, the existing no-replay error path
is used. Native Agency observe always verifies; CWA_VERIFY_FINAL_TEXT=off is
an escape hatch for ordinary legacy chat only. Empty asynchronous responses
retain the existing media lifecycle. No automatic fallback generation.

Telegram HTML delivery uses source chunks, preferring complete paragraphs and
fenced blocks; oversized or unclosed blocks use literal text. Rich Messages
remain opt-in via TELEGRAM_RICH_MODE=auto. Use off if Telegram Rich rendering
introduces artifacts. No automatic retry of a possibly delivered Telegram
message. No live Telegram or authenticated CWA test is implied.

## NA-02: action admission dry-run

In ACTION_MODE=observe, each proposed action is evaluated by action_policy.py
against Host-owned source identity, current stop generation, configured GitHub
project and current task/card binding. ACTION_AUTO_PROJECTS is an explicit
comma-separated subset of configured project aliases (empty by default).
Bounded reads can be allowed; starts require an idle worker; amendments require
the exact active task and Reply binding for auto eligibility. Writes to projects
without auto eligibility are classified ask; unknown or out-of-scope actions are
denied. No confirmation button is required for eligible proposals. Ask is a
classification only; no approval endpoint exists yet. No execution path is
connected. Journal decisions (allow/ask/deny), proposal digest, source digest
and generation are diagnostic only, never reusable grants. A digest binds the
proposal to the current source, not proof of semantic intent or prior consent.
Recheck permissions, scope, task identity, expiry and generation at any future
dispatch. Native connector restrictions are still an operator prerequisite.

## NA-03: native background execution (opt-in)

The default remains ACTION_MODE=off. First use observe with a dedicated test
chat, verify actual canonical delivery and review proposed actions/decisions.
Only after accepting those smoke tests, set ACTION_MODE=execute,
ACTION_EXECUTE_ACK=on, ACTION_OBSERVE_READ_ONLY_ACK=on, WORK_ENABLED=on,
WORK_EXECUTOR=github, WORK_LOCAL_VERIFY=off and an explicit ACTION_AUTO_PROJECTS
allowlist. Use a disposable repository first. Native main/coordinator writes
must be disabled; optionally set WORK_DEVELOPER_AUTH_FILE to separate worker
credentials. Never commit auth files. These are operator prerequisites, not
proof of provider permissions. GitHub native connector writes cannot be
technically sandboxed by AgentRelay prompt instructions; use appropriately
restricted GitHub credentials/repository protections. No local checkout/tests
of untrusted worker code in execute mode.

The main assistant proposes start_work/amend_work from an addressed human text
turn; attachments, forwarded text and explicit quotes cannot grant writes.
Host re-evaluates exact scope, current task, source and generation before
reservation. A persistent SQLite one-shot claim keyed by bot/chat/message and
update prevents replay even if the observation journal has rotated. A claim
is not a queue; after a crash there is no replay. Journal allow remains only
a policy decision; the WorkState reservation and Host acknowledgement record
actual acceptance. Keep separate state per host, never delete/reset claim
files casually, and ignore custom database/auth paths in Git. Claim storage
is intentionally not rotated. The emergency stop fences future dispatch and
output; it cannot revoke an already submitted native connector operation.
One native background worker remains reserved until it returns, even after
stop/resume. Each accepted new task gets a host-assigned unique branch
agentrelay/bot-<id>/<uuid>; legacy work branches remain compatible. Existing
Coordinator, Developer, status cards, bounded amendments and remote SHA
verification are reused. The worker receives the original request and task;
prompt scope is not a technical guarantee of correct intent or isolation.
Ask/deny never dispatch. No confirmation UI yet. No /work start bypass in
native modes; /work status, /work stop and emergency /stop remain available.
Native read actions and feedback into the main chat are deferred to NA-04.
Return to ACTION_MODE=observe (or off) after stopping existing tasks. No
merge, release or live execution is implied by offline tests.

## NA-04: durable task feedback

GitHub task evidence now lives in the existing WorkState JSON, independently
of Telegram status-card delivery. The current task and up to 30 preceding
terminal task snapshots are retained. Verified remote SHA and Developer claims
are distinct fields. Evidence is checkpointed before the final coordinator
review; a failed review or interrupted task does not imply a successful task.
A later report may replace earlier evidence; this is not a full event journal.
Legacy tasks without retained repository identity are not guessed or migrated.

In native modes, at most three recent repository-bound task snapshots are
included in the next addressed, work-authorized human chat turn. Exact card
Replies select only the corresponding task. Peer turns and other users do not
receive this new context. The main model is told that reports are data, not
authority. The retained data may be sensitive; protect local state files.

In execute mode, get_work_status and get_work_result read the exact retained
work_id after fresh policy and source checks. Results require terminal status;
a missing report is reported as missing, not as success. The Host answers
read proposals directly, without a second model turn or worker call. Observe
remains dry-run, but its normal chat context may contain existing task facts.
No new task is initiated by a result, no automatic model call is triggered
by completion, and no history is replayed on restart. The repository mapping
must still match; old results without identity and expired history are unavailable.
Worker-reported tests are not independent verification. Native connector scope
and natural-language intent remain dependent on provider permissions and
operator smoke checks; live execution is still opt-in.

## NA-05: symmetric named agents

An optional AGENT_PROFILE (safe lowercase slug) gives each instance its own
state namespace under .agent-relay-profiles/<profile>/. AGENT_NAME is the
human-facing display name, and BOT_ALIASES lists the actual address names.
The default, unnamed mode retains existing state paths. Ragna's historical
aliases are retained only for the actual legacy Ragna bot usernames; new
profiles have no implicit Ragna aliases. Both named agents use the same code.

Named profiles isolate Telegram cursor, stop state, tasks and history,
work conversations, cards, action observations, dispatch claims and logs.
An OS process lock prevents two simultaneous instances of one named profile.
A local SQLite ownership registry binds each profile to its Telegram bot ID,
group and main CWA conversation; coordinator/developer lanes cannot overlap
with each other or any named profile's chat. A mismatch is rejected, not silently
rebound. Legacy unnamed instances and different checkouts/hosts are outside
this local registry; do not run the same bot or chat from multiple hosts.
All new named-profile GitHub tasks (including legacy explicit work commands)
use unique bot-ID/UUID branches. Task IDs remain local to each agent.

For two independent instances in one checkout, create .env.ragna and .env.yuki
from .env.example, set AGENT_PROFILE=ragna or yuki and AGENT_NAME=Ragna or Yuki,
provide different Telegram tokens and CWA_CONVERSATION_ID values, and configure
BOT_ALIASES, peer identity and WORK_* allowlists separately. With a profile,
CWA_AUTH_FILE=auth_data.json resolves to the profile's own auth_data.json;
explicit alternate auth paths remain supported. For example, start from two
separate PowerShell terminals after completing dependency setup:

    $env:AGENTRELAY_ENV_FILE = ".env.ragna"
    .\start.cmd

and:

    $env:AGENTRELAY_ENV_FILE = ".env.yuki"
    .\start.cmd

The shell environment takes precedence over the selected file; avoid stale
variables and never commit credentials. Run initial setup once, not concurrently.
Custom state/log paths outside the profile namespace are rejected (legacy
defaults in copied .env files are remapped). Existing unnamed state is NOT
migrated automatically. Stop the old instance before adopting a named profile;
keep its files as backups and do not assume old task IDs, cursor, stop state or
claims have migrated. New profile starts with fresh state and retains the usual
first-launch backlog skip. Do not use this as a way to bypass a stopped task.
Do not delete ownership or claim files to fix configuration mistakes.

Separate state and conversation ownership are not remote connector permission
isolation. Main/coordinator native write restrictions and operator smoke tests
still apply. No shared task ledger, cross-host lease, agent-to-agent work
delegation or live parallel Telegram experiment is implied by this milestone.

### NA-05.1: Windows and resource lifecycle hardening

The Host tracks background card, image, work and typing threads. Shutdown
fences new managed threads and waits a bounded time for pending operations;
only after a successful drain is the named profile lease released explicitly.
A timeout retains the lease until a subsequent successful shutdown or OS
process exit. This does not cancel already-submitted remote calls. The polling
worker exits after shutdown instead of waiting indefinitely on an empty queue.
Logging and SQLite test handles are closed before temporary directory cleanup.
Card tests wait for thread completion, not only an in-memory field change.
CI runs on Linux and Windows with Python 3.11 and 3.14 and repeats with an
explicit profile environment variable. Live Telegram/CWA tests remain manual.

### NA-01.2: canonical turn identity correction

CWA now verifies the exact submitted user message ID, not the inherited
conversation user_id. Transient final read failures may trigger at most three
read attempts; no new generation or write is issued. Native modes continue
to require canonical verification. Debug logs expose fixed stage/reason codes
without raw exceptions, response bodies or credentials. After pulling, run
start.cmd --setup-only to refresh dependencies; if an older same-version CWA
is retained, reinstall the pinned Git dependency explicitly. Live verification
is still required.

### NA-03.1 — Direct Delegation

Native `start_work` accepts optional `delegation: "direct" | "coordinated"`.
Ragna chooses the direct route for clear bounded tasks; complex work may keep
Coordinator. Omitted route defaults to coordinated (legacy compatibility).
Direct uses the same Developer lane and original human scope, isolated branch,
claim, stop fence, remote SHA verification, bounded amendments, work history and
card. Host finalizes directly from observed evidence and the worker report;
no Coordinator planning or review request is sent. No new permissions and no
retry/fallback after an ambiguous write. GitHub remains the source of code.

### NA-06.1 — Capability Registry

The immutable Host registry in `capability_registry.py` describes the four
existing native capabilities, their stable IDs, legacy action names, input
schemas, scope, executor, effects and constraints. The same argument definitions
validate the model trailer and Host policy. Per eligible human turn the Host
advertises a fresh catalog with configured projects, auto-write policy, mode and
worker availability. This is a configuration snapshot, not live GitHub connector
permission proof, a reservation, or an execution grant. Admission, claim and
stop-generation checks remain authoritative. Existing v1 action names, direct
and coordinated routes, settings and task history are unchanged. No new executor,
local code writing, CI dispatch, plugin loading or remote delegation is enabled.

### NA-06.2 — GitHub CI observation

Set `WORK_CI_VERIFY=on` to enable read-only GitHub Actions observations after
Host verifies the task branch and SHA. Public repositories can be observed without
a token; for private repositories optionally set a fine-grained `WORK_CI_TOKEN`
with Actions read access to the explicitly allowed repositories. Never send the
token in Telegram or commit it. The Host uses fixed GitHub API GET endpoints,
rejects redirects, bounds responses and verifies each run's exact SHA and branch.
`WORK_CI_WAIT_SECONDS=60` bounds polling (0 = one snapshot; HTTP socket timeouts
are separate). Stop/generation checks fence further requests; no dispatch/rerun.
CI is separate from worker-reported tests and remote SHA verification. All visible
runs succeeding means passed, not proof all required checks were triggered.
No registered workflow is not_configured; no matching runs visible is not_run.
Failed/incomplete/pending/unavailable/not_run finalize as needs_review while
preserving the verified commit; not_configured and passed can complete normally.
No automatic code repair, local fallback, or later refresh is enabled yet.
Disabled by default for compatibility. Old task records are unchanged.

### NA-06.3 — Local Workspace

Set `WORK_WORKSPACE_ROOT` to an existing dedicated absolute directory outside
AgentRelay and every configured project checkout; leave empty to disable.
Requires GitHub work and `WORK_LOCAL_VERIFY=off`. For each verified final SHA,
Host validates the local clone root and origin, fetches that SHA (not a moving
branch), and creates a unique detached worktree. It checks HEAD and clean status
with checkout hooks, external filters, symlink creation and submodule recursion
disabled for those commands. LFS files remain pointers; submodules are not
initialized. No project scripts, tests or Codex are launched. The primary
checkout's branch/index/files are untouched; Git object and worktree metadata
are shared. Workspace evidence is a snapshot with an ID relative to the root,
not a guarantee of later directory state or an execution sandbox. A failed
preparation preserves verified commit/CI and finalizes as needs_review. Stop
fences subsequent Git commands but may leave partial materialization. No automatic
cleanup, deletion, reuse, replay, or refresh of historical tasks; the operator
must manage retained worktrees and disk usage. Existing trusted Git configuration
and credentials are required; Git credential helpers/transport can still run.

### NA-06.4 — Local Execution

Opt in with `WORK_LOCAL_TESTS=demo=unittest` (multiple entries separated by
semicolons; supported presets: unittest, pytest). Requires a configured GitHub
project and WORK_WORKSPACE_ROOT, with WORK_LOCAL_VERIFY=off. **Tests execute
repository code with the Host user's OS permissions. A worktree and a fixed
command are NOT a sandbox. Only enable trusted repositories and code.**
Host rechecks worktree identity, shared Git directory, detached HEAD, exact SHA
and clean status before executing the fixed Python preset; no shell, no model
commands, no installation. Uses WORK_PYTHON or the active interpreter. Unittest
requires a nonzero test count; pytest must be installed by the operator.
Run when CI is disabled, not configured, not run or unavailable; do not duplicate
passed CI or mask failed/incomplete/pending CI. A successful local fallback can
complete a task with unavailable/not-run CI while preserving that CI evidence.
Local failure, timeout, no tests, output limit or unverifiable execution requires
review. Uses WORK_TIMEOUT_SECONDS, polls stop permission, attempts process-tree
termination, bounds captured output, and persists only exit status/count/time,
not raw logs. This is best-effort process management, not OS isolation; no
protection against malicious child processes or network/file access. No automatic
retry, source repair, dependency install, or Codex invocation yet.

### NA-06.5 — Codex Diagnostics

Opt in with `WORK_CODEX_DIAGNOSTICS=demo` (comma-separated subset of aliases
configured in WORK_LOCAL_TESTS). Requires installed/authenticated Codex CLI.
The Host invokes Codex at most once after unsuccessful local execution; never
on success or skipped local execution. `WORK_DIAGNOSTIC_TIMEOUT_SECONDS=180`
(10–600) bounds the CLI call. Exact clean detached workspace revalidation is
required before and after diagnostics. The existing CodexRunner uses read-only
sandbox and never approval; the diagnostic prompt prohibits modifying source,
rerunning code, installing dependencies, external connectors and network commands.
These instructions are not independent OS/network isolation. Only opt in for
trusted repositories and Codex configuration; Codex can process repository
source and a bounded failure excerpt, which may contain sensitive data despite
best-effort redaction of known environment secrets. No raw test output is saved
in task history, cards or console. Structured category/summary/recommendation
is a model report tied to the failed execution and exact SHA, not evidence of a
fix. Missing CLI, failure, invalid report or changed workspace preserve the
original local failure and needs_review. Stop prevents further stages and uses
existing best-effort Codex process termination. No automated repair, replay,
new native action, or additional permission is enabled. Disabled by default.

### NA-06.5.1 — Intelligent Execution Routing (supersedes automatic local fallback)

Developer receives a per-project configuration catalog and returns a bounded
verification object with route and reason; local/hybrid also require an exact
operator-configured preset. Host checks the final verified SHA and independently
admits the plan. Cloud is preferred; missing workflow, unavailable CI or slow
CI alone never triggers local preparation or execution. Cloud requires observed
successful CI; local requires successful local tests, with no cloud claim; hybrid
requires both, with local deferred until cloud passes. None means Developer
reports execution unnecessary, not a passed check. Unavailable or denied plans
require review. For older reports without a plan, only read-only CI observation
is allowed; if CI is disabled, the legacy completed status means commit-only,
not verified tests. If enabled and not passed, review is required. No additional
model call or workflow creation. WORK_LOCAL_VERIFY=on is retired and rejected;
WORK_WORKSPACE_ROOT and WORK_LOCAL_TESTS now permit but do not trigger local
execution. All new records separate plan, admission and observed evidence. Local
presets still execute trusted repository code with the Host user's OS permissions.

### NA-06.6 — Autonomous Feedback Loop

`WORK_FEEDBACK_PROJECTS=demo` enables automatic repair for configured GitHub
project aliases. No fixed repair iteration cap; WORK_MAX_ROUNDS still controls
legacy Codex and initial human-amendment handling, not autonomous repairs.
A confirmed CI failure or local failed/no-tests result can trigger one new
Developer turn with the exact prior evidence, original human scope and earlier
amendments. Developer may return unchanged (intentional failure, unrelated issue,
no meaningful progress), blocked, or a new commit. No coordinator call per repair.
Pending/missing/unavailable checks and ambiguous tool responses never auto-retry.
Each new commit must have the previous SHA as its sole parent, with a source tree
not previously seen in this repair loop. Independent read-only GitHub Git commit
metadata is required (public repository or WORK_CI_TOKEN with Contents: read).
No local checkout to verify ancestry. Required checks may not be weakened; an
unadmitted or weakened plan stops without further execution. On identity failure
or repeated tree, the prior historical verified SHA is retained; the branch may
have moved. Stop, shutdown, and interrupted tasks fence further calls, no replay.
Late human amendments remain queued for review rather than silently applied by
repair. Up to 12 recent verified SHAs, compact per-round verification outcomes
and attempt count are retained in feedback records; full commit history stays
in the branch. No raw test logs are persisted;
opt-in permits bounded redacted failure context to be sent to Developer, which may
still contain sensitive data. Repeated trees are a deterministic no-progress guard,
not a guarantee of semantic progress for every different tree. Local execution
remains separately opted in. No merge, force push, release, install, or permission
expansion. No new CI workflows are automatically created.

### NA-06.7.1/2 — Artifact Protocol & GitHub Repository Artifacts

`WORK_ARTIFACT_PROJECTS=demo` opts a configured project into artifact metadata and
immutable GitHub file links in the configured Telegram group. This is not an
authorization to share arbitrary repository content or local files. Developer may
return up to five distinct `artifacts` declarations with source github_repository,
canonical repository-relative path, required boolean, delivery link. Host uses
read-only Git commit and tree metadata for the final independently verified SHA;
no clone, blob download, worktree, execution, redirect, arbitrary URL or write.
Only regular Git blobs are registered; symlinks, directories and submodules are
not deliverable. Git blob SHA and size describe the Git object, not a downloaded
file or resolved Git LFS content. Artifact IDs are deterministic for source,
repository, commit and path; task state/history associates them with work IDs.
Required declarations survive repair rounds. Missing required artifacts result
in needs_review; failed verification withholds locators. Optional unavailable
items remain visible as limitations. Metadata observations are historical, not
permanent availability promises. Private repositories may need WORK_CI_TOKEN
with Contents: read; GitHub links retain normal GitHub access checks. Truncated,
oversized or unavailable tree metadata fails closed. Registry is retained with
existing profile-scoped task history (30 prior tasks), no new disk cache.
Telegram cards, journals and Host result reads expose registered locators. Actual
byte download, SHA-256 of payload, Actions archives, native CWA files, local
outputs, and artifact transfer across hosts are later adapters, not implemented.

### NA-06.7.3 — GitHub Actions Artifacts

Existing WORK_ARTIFACT_PROJECTS and WORK_CI_VERIFY=on enable this source; no new
setting or automatic workflow creation. Developer declares source github_actions,
exact upload-artifact name, required boolean, delivery link. Host uses only an
admitted cloud/hybrid plan with passed CI evidence for the final verified SHA.
It rechecks each observed run's repository, head repository, SHA, branch, success
and attempt before and after listing metadata. Only first-attempt runs supported:
per-run artifact listings do not prove which attempt produced an archive. No
implicit rerun, local fallback, guessing a name, or selecting ambiguous matches.
Up to 20 observed runs and 100 artifacts per run, no incomplete pagination;
missing, expired, ambiguous or unavailable required outputs need review.
Archive metadata records exact run ID, artifact ID, archive size, creation and
expiry, and optional GitHub-reported SHA-256 digest (not Host-computed). Links
are normal GitHub authenticated archive links, not signed redirects. Expired
links are withheld when views are regenerated; old Telegram messages cannot be
revoked automatically. No archive download/extraction or inspection of files
inside an archive; no guarantee of continued availability or contents. Private
repos may require Actions: read on WORK_CI_TOKEN. Required declarations survive
feedback revisions by source+locator. Repo artifact links remain compatible.

### NA-06.7.4 — Native ChatGPT Artifacts

`NATIVE_ARTIFACT_REGISTRY=on` with `MEDIA_ENABLED=on` enables native CWA
artifact receipts in ordinary explicitly addressed human chat turns. Native files
are independent of GitHub jobs, with source cwa_native and turn identity instead
of a commit SHA. Use actual sandbox links with unique ASCII basenames. Existing
CWA PR14.0 handoff is reused; Host checks returned conversation, filename, size,
SHA-256 and destination before sending bytes through existing Telegram transport.
Supports DOCX, XLSX, PPTX, PDF, ZIP and existing text/image extensions; up to
three files per turn within MAX_MEDIA_MB (1–10 MiB). No native delivery from
peer, catchup or action-trailer turns; image-intent turns retain the existing
image monitor and legacy media path (not native receipts).
CWA resolves a unique conversation-owned filename, not a per-message file ID:
this is not proof of which exact model message created the file. Reuse of names
can fail closed; ask for unique names. Canonical final text is required in opt-in
mode. Durable SQLite receipts beside the profile cursor record claims before
retrieval and send, byte evidence and Telegram message ID on acknowledgement.
No payload cache, signed URL, product file ID, credentials or absolute path in
receipts. No automatic retry or replay, even after interruption. Recent five
receipts are supplied only to the same human in the same bot/group/conversation.
Claim history is retained without automatic cleanup. This increment does not
integrate native creation into background Developer jobs or implement manual
resend / cross-host artifact transfer. When disabled, legacy media behavior stays.

### NA-06.7.4.1 — Native artifact read recovery

With NATIVE_ARTIFACT_REGISTRY=on, native file delivery retries temporary
discovery/transport/HTTP errors at delays 0, 2, 5, 10 seconds. New temporary
destination per read; no CWA write or Telegram send retry. Fixed stage/reason/HTTP
codes logged and persisted on failure, no raw exception/body/locator. Pinned CWA
does not expose curl exit code. Integrity, ambiguous identity, size, forbidden
locator and local publication failures are terminal. For addressed human turns,
a random host-generated marker is appended before the single CWA send. On an
eligible ambiguous failure, read the public canonical snapshot via read client;
require exact conversation, unique user marker, current completed visible final
and nearest user ancestor. Never execute recovered actions, peer handoffs or voice.
Only linked native files or existing image monitor may be delivered. No model replay.
Bounded synchronous recovery in the turn handler; existing image background monitor
unchanged. Unconfirmed result reported to human. No restart replay. CWA unchanged.

### NA-06.7.5 — Local Runner Artifacts

Existing WORK_ARTIFACT_PROJECTS plus WORK_WORKSPACE_ROOT and WORK_LOCAL_TESTS
opt in to this source; no new command capability or automatic local fallback.
Developer declares source local_runner, exact ASCII basename, required boolean,
delivery retain. Must use admitted local/hybrid verification. Only for authorized
local computation, existing preset executes committed code. Host creates a fresh
<workspace_id>.artifacts sibling directory under WORK_WORKSPACE_ROOT and passes
its path to the child via AGENTRELAY_ARTIFACT_DIR only for declared outputs.
Tests should use that variable only if present, and must not write generated
files into the checkout. After successful execution, Host revalidates the clean
detached worktree, reads only declared regular single-link files, checks
size (1 byte to 10 MiB per file), computes SHA-256. No directory scan, arbitrary local
path, symlink/reparse point/hardlink retrieval, automatic cleanup or execution
of artifacts. Final records bind SHA and workspace to successful execution;
required unavailable outputs need review. Failed and superseded run directories
are retained locally but never registered as final output. Files remain mutable;
metadata is an observation, not immutable storage; future delivery must recheck
bytes. Local file links and Telegram transfer are deferred to NA-06.7.6.
Local tests are trusted code running with the Host user's permissions, not
an OS sandbox, and may themselves access or modify other resources. Limits bound
Host collection, not disk writes of the child. Operator owns cleanup/retention.

### NA-07.1 — Durable Event Runtime

When work is enabled, the Host creates a local SQLite journal next to
`WORK_STATE_FILE` (suffix `.events.sqlite3`). Named profiles inherit their
existing isolated work-state paths; journal identity is bound to Telegram bot
ID. Do not share these files between processes or reset them independently.
No new settings, model calls, network events, autonomous dispatch or authority
are introduced.

Every new persisted WorkState transition captures one Host event:
work.accepted (local reservation), work.started (running phase, not proof of
remote submission), work.completed, work.failed, work.needs_review,
work.interrupted or work.stopped. Repeated running stage updates and result
checkpoints do not emit new lifecycle events. Terminal status is immutable
through update(), so a Telegram presentation error cannot undo finalized work.
Legacy snapshots are not backfilled; a legacy active task marked interrupted
on startup produces a real new transition. Status alone is not proof of tests,
remote writes or achievement of a goal; commit evidence is included only when
the retained verified result matches the work identity. No raw task text,
model summaries, logs or credentials are copied into the event payload.

The event outbox is written in the same atomic JSON replacement as WorkState.
SQLite append is idempotent on the persisted event UUID, with a monotonic
local read cursor. After a successful SQLite transaction, acknowledged events
are dropped from memory and from the next JSON write. If the process exits
before that write, restart replays the same IDs, not the work. Delivery is
retried on WorkState changes, startup and the existing Telegram polling loop;
temporary append failures retain the outbox. Startup journal initialization
or invalid persisted state can fail closed. This protects against process
interruption, not arbitrary disk corruption or independent deletion of files.
No automatic rotation: monitor disk usage; keep JSON and journal backups
together. Custom state paths must be ignored in Git. This is a local event
producer, not yet a mission scheduler, consumer acknowledgement protocol or
cross-host federation. Emergency stop still fences work; events are historical
facts, never permission to act. Existing work is never automatically replayed.

### NA-07.2 — Decision Scheduler (observe only)

Work-enabled hosts classify up to 100 journal events per existing Telegram
polling iteration, without extra threads, CWA calls, external actions or new
environment variables. Completed, failed and needs_review events are potential
cognition candidates; accepted and started are ignored; interrupted requires
reconciliation; stopped is ignored. A candidate is only an observation, not
a pending executable wake or proof that a result is correct. All historical
events, including ones recorded before this upgrade, can be classified for
diagnostics; none can authorize a later action. Future mission admission must
bind fresh events explicitly, not replay these observations.

The scheduler cursor and classification rows commit in one SQLite transaction
in the existing `.events.sqlite3` journal. Restart or failed transactions do
not duplicate decisions. The scheduler pauses observation while emergency
stop is active (event outbox delivery can continue); resume does not replay
work or authorize cognition. Temporary observation errors do not prevent
Telegram polling. No new permissions, mission state, model wakeup, peer
transport or automatic work execution. No additional configuration required.

### NA-07.3 — Mission State & Grant (observe only)

Opt in by adding `MISSION_ALLOWED_USER_IDS=<your numeric Telegram user ID>`
to the existing named profile environment (e.g. .env.ragna). These IDs must
also be in WORK_ALLOWED_USER_IDS and ALLOWED_USER_IDS. Requires named profile,
GitHub work and Native Agency observe or execute mode. Project must be in
WORK_PROJECTS, WORK_REPOS and ACTION_AUTO_PROJECTS. No implicit owner or
permission migration. Empty disables mission commands and invalidates existing
active grants on refresh. Ordinary work settings are unchanged.

Use explicitly addressed, non-forwarded human Telegram commands (replace the
bot username and project alias):

    /mission@ragnacobot start demo 60 10 3 12 | Implement a small tested CLI | CLI works; tests pass
    /mission@ragnacobot status
    /mission@ragnacobot revoke <exact mission_id>

Limits are minutes (1–1440), decision turns (1–100), tasks (1–30), and total
worker turns (1–200). Goal and criteria are mandatory. One active mission per
profile; a fresh owner command is required after expiry/revocation/invalidation.
The grant is immutable, bound to bot identity, owner, group, message, exact
repository and emergency-control generation. A duplicate message cannot
create another grant. The lifecycle is refreshed on polling/status/start/revoke;
changing control generation (including /stop then /resume), owner, group or
repository invalidates it. Any configured mission owner may revoke the exact
active grant. No grant automatically resumes. Historical startup backlog
commands do not create grants; only fresh messages reach the handler.

Mission rows live in the existing work event SQLite database, with a unique
active-mission constraint. Goals and criteria may be sensitive; keep local
state private. Commands do not trigger CWA, developer, Codex, peer messages
or GitHub writes. Budgets are stored but not spent; counters are zero until
later execution stages. No historical WorkState/decision rows are linked to a
mission, no automatic wakeups, no new merge or delegation permission. The
mission is a recorded planning envelope, NOT a grant usable by any existing
dispatcher. Status/revoke work while paused; a new mission cannot be created
while paused. No live verification implied by offline tests.

### NA-07.4 — Autonomous Cognition (initial observation)

Opt in with MISSION_COGNITION=on and MISSION_COGNITION_READ_ONLY_ACK=on
in the named profile, in addition to mission owner configuration. Only enable
if the main CWA account has no mutating native tools/connectors; a prompt and
the acknowledgement are not a technical sandbox. Uses a separate CWA client
with main auth, a separate persistent mission conversation, canonical final
text verification and the existing profile conversation ownership checks.

Only a NEW mission created while enabled arms a durable initial observation
in the same transaction as its grant. The Host polling loop reserves one
decision before starting a managed background thread; no human follow-up is
needed. Exactly one attempt, even if max_decisions is larger. Earlier missions
and unrelated WorkState events do not trigger cognition. The current mission
scope and generation must still be valid when the result is stored. /stop,
revocation and expiry prevent acceptance of stale results, but cannot recall
an already submitted remote request. A claimed turn interrupted by restart
is never retried automatically; disabling cognition discards unclaimed turns.
The decision budget counts the reservation even on failure or interruption.

Use /mission@BOT status to see cognition state, decision and proposed task.
No additional Telegram publication or executor call follows the turn.
Supported decisions: propose_task, wait, propose_finish, escalate. All are
observations only, never actual task creation, verified completion or a grant
for external writes. Existing developer, coordinator and main chat remain
separate. Multi-step missions, mission-bound work events, automatic execution
and result integration are later stages. The persistent mission conversation
may contain earlier mission context; the current grant is authoritative.

### NA-07.5.1 — Autonomous task admission preview

No new environment settings. With NA-07.4 cognition enabled and the existing
Native Agency execute configuration, an authorized mission owner may create a
NEW diagnostic mission using the explicit command:

    /mission@ragnacobot start-admission demo 60 10 3 12 | Implement CLI | tests pass

Normal start and pre-upgrade missions never arm admission. The initial
cognition proposal is checked against the live immutable mission, configured
project/repository, generation, expiry, budget, supported github.develop
capability and executor availability. The preview uses direct delegation
to minimize worker turns. Busy executors defer observation; once observed,
the result is immutable audit data in mission_admission, with a deterministic
digest bound to the mission and task. Status reports eligible_preview, deny
or ignore. No tasks or worker turns are spent; no executor, native dispatch
claim, synthetic human message, branch creation, extra CWA call or GitHub
write is introduced. Eligibility at one instant is not a reservation, semantic
proof of scope or permission to execute later. Revocation/expiry invalidate
the grant, even if an old diagnostic record remains visible. Future execution
requires a fresh explicit grant and live admission, not replay of this audit.

### NA-07.5.2 — Developer Dispatch (single task pilot)

Set MISSION_EXECUTION=on only alongside the existing mission cognition and
Native Agency execute configuration. Use a NEW explicit owner command:

    /mission@ragnacobot start-execute demo 60 10 3 12 | Implement CLI | tests pass

Old start/start-admission missions cannot dispatch. One task and one Developer
turn are conservatively charged at durable reservation, even if the launch
fails. The Host re-evaluates the live grant and capability, holds the same
native worker lock and control generation lock as ordinary work, persists a
unique dispatch claim, then reserves WorkState and binds the exact work ID.
The mission ID is persisted in WorkState and lifecycle events. A crash between
stores can lose a launch, never automatically replay it. Startup marks
unfinished claims interrupted. WorkState remains the source of result evidence;
dispatch metadata is not mission completion proof. No automatic next task.

Reuse the existing direct GitHub Developer and verification pipeline. For
this pilot, only one Developer round, no automatic repair, Coordinator or
Codex diagnostics, and no amendments to mission work. Existing configured
CI/local verification and artifacts remain available; local tests execute
trusted repository code with the operator's OS permissions, not in a sandbox.
The original goal/criteria remain the human scope ceiling; proposal text and
native connector permissions are not a technical semantic sandbox. Restrict
Developer credentials to the intended repositories. Stop/revoke/expiry fence
later phases and result acceptance; they cannot recall a remote call already
submitted. Status reports the reserved budget and branch/work identity. No
merge or peer delegation. Full result reconciliation, worker budgets beyond
one reservation, and subsequent cognition are future stages.

### NA-07.5.3 — Mission Result & Budget Binding

No new settings or commands. A separate bounded consumer scans the durable
Host event journal and attaches terminal evidence only to the exact mission,
work ID, project, repository and reserved branch. It saves the result and
cursor in one SQLite transaction. It never calls CWA or dispatches a worker.
Results remain historical observations even for expired/revoked grants;
they cannot revive permission. Existing missions with exact retained WorkState
snapshots can be recovered without replay. If the snapshot was already lost
or conflicts, only matching terminal event facts are stored (event_only);
missing tests/artifacts are not invented. Unbound claims cannot be guessed.

New mission terminal events include bounded normalized WorkState result
evidence in the same durable outbox as the event, surviving history rotation.
This includes worker report and artifact metadata; keep the journal private.
Ordinary work events are unchanged. The result distinguishes verified SHA
from reported claims and carries exact local/CI evidence when available.
No result certifies goal achievement or current branch head.

A durable worker-turn ledger preserves the one reservation already charged
by each dispatch. Earlier claims are migrated as legacy_reserved, not
invented invocation evidence. New first reservations move to
invocation_started immediately before invoking the existing Developer pipeline,
then report_returned if it returns a parsed report. Failed/ambiguous calls
are not refunded or replayed. These are Host milestones, not measured token
consumption or proof of remote submission. Existing one-task/one-turn ceiling,
disabled repair, and no continuation remain unchanged. /mission status
displays result provenance, SHA, test summary and artifact count.

### NA-07.5.4 — Autonomous Continuation (one post-result observation)

No new environment settings. Existing mission cognition/execute opt-in and
read-only acknowledgement apply. A fresh owner command opts in to both the
existing one-task pilot and one post-result planning turn:

    /mission@ragnacobot start-execute-review demo 60 10 3 12 | Implement CLI | tests pass

At least two decision turns are required. For an existing active execution
mission with an exact bound result and remaining decision budget, its original
owner can explicitly arm a single review using:

    /mission@ragnacobot review <mission_id>

Old grants never automatically gain a review. The separate review permission
is persisted with its exact owner/message identity; it cannot revive an
expired or revoked grant. New opted-in missions wait for returned dispatch
and matching completed/failed/needs_review evidence. Stopped/interrupted
dispatches are left for recovery, not automatically reviewed. The scheduler
uses the same mission CWA lane, not a new concurrent client. It atomically
claims one review bound to the terminal event and charges one decision.
It supplies the initial decision, original criteria, stored Host evidence
and remaining budgets, marking worker content as untrusted data. Same
canonical response and strict JSON checks as the initial turn.

Review results are proposals only. No second Developer task, repair, merge,
formal mission completion, or further automatic wake follows a review.
A claimed review interrupted by restart is never replayed. Revocation,
expiry, generation change and disabling execution prevent acceptance of
late results; remote calls already submitted cannot be recalled. Status
shows the review state and decision, while the original full decision
remains stored. This closes one feedback observation loop, not a multi-task
execution loop. Future integration and goal evaluation remain separate.

### NA-07.6.1 — Mission Integration Branch (first checkpoint)

No new settings. The existing cognition and execution opt-ins apply. A new
explicit owner command starts one task and one automatic result review with
a mission-specific branch:

    /mission@ragnacobot start-integrate demo 60 10 3 12 | Implement CLI | tests pass

A mission ID deterministically names its branch under agentrelay/<agent>/mission-<id>.
The immutable grant and integration record are created together. Host reserves
that exact branch before dispatch, checks its absence with a read-only
ls-remote and matching origin, and instructs the existing Developer to refuse
an already existing branch. Host does not create or push any ref itself.
The absence check is not an atomic remote reservation; the connector and
remote permissions are still the write boundary. An ambiguous attempt is
never replayed. No old mission or branch is adopted automatically.

The first Developer writes directly to the mission integration branch (no
separate scratch branch or merge is needed in this pilot). Terminal evidence
and the historical integration checkpoint are bound in the same SQLite
transaction, with exact mission/work/repo/branch identity. An observed_head
is a completed Host work record with a verified SHA; needs_review may retain
a verified SHA that requires attention; unverified has no verified head.
A planned/reserved branch is not proof that a remote ref exists. After a
crash, consult the dispatch status too; no claim is replayed. Historical
checkpoint does not assert current branch head, passing tests or completion
of the whole goal. Status and read-only cognition show the recorded checkpoint.

Initial base pinning and parent/ancestry validation are NA-07.6.2. No further
writes, automatic repairs, integration of additional tasks, default-branch
merge or goal completion are enabled by this command. Existing modes remain
unchanged and a new mission is required to opt in.

### NA-07.6.2 — Base Commit & Dependency Control (first link)

New start-integrate grants require a pinned base. Before invoking Developer,
Host checks branch absence, observes the remote default branch and exact SHA
using read-only Git, reads the exact base commit tree via GitHub, and persists
a write-once base record against the bound work ID. The first worker must
create its branch from that SHA, not a moving default ref, and create exactly
one nonempty commit with that SHA as sole parent. Before accepting work,
Host independently checks GitHub commit metadata, rechecks the remote branch
SHA, and persists the lineage proof. A required but missing proof cannot
advance the integration checkpoint. Tests and artifacts continue to be
verified by the existing pipeline. No second task is authorized.

Historical integration grants remain unpinned; no retroactive proof or
automatic adoption. This verifies Git identity and parentage, not semantic
preservation of all code or current ref after observation. Read-only
preflight and recheck are not atomic remote write locks. The Developer
connector must obey scope and actual remote permissions remain essential.
If GitHub metadata cannot be read (private repositories may need existing
WORK_CI_TOKEN configuration), the attempt fails closed and is not replayed.

### NA-07.6.2.1 — Cognition Failure Recovery

New mission commands authorize at most one extra read-only decision per
initial/review phase, only on a confirmed format rejection after a canonical
response with validated conversation identity. All attempts count against
the original max_decisions. Format codes distinguish length, JSON, fields,
action, reason and task. Transport, canonical read, send and identity
failures are separately classified and never automatically repeated.
Only fixed codes are persisted/logged, never raw rejected text, exception
messages or secrets. Original failure and recovery lifecycle remain recorded
even when the effective decision is recovered. No extra Developer call
or new execution grant follows a review recovery.

For an existing active mission with a failed review and matching terminal
evidence, its original owner may authorize one fresh evaluation using:

    /mission@ragnacobot retry-review <mission_id>

This includes legacy turn_failed (unknown cause), not a diagnosis of format.
No retry of known transport/identity failures. No recovery after expiry,
revocation or budget exhaustion. Ready claims are durable; claimed recovery
is interrupted on restart and never replayed. There is no recursive retry.
No new environment settings. Old grants do not acquire auto-recovery.
The prompt-only tool restrictions remain unchanged, not a sandbox.

### NA-07.6.3.1 — Failure Evidence Propagation

Mission-local test attempts now capture the existing transient bounded
runner output (up to 4000 characters). Host retains only structured hints:
up to eight qualified unittest or pytest test identifiers, failure/error
labels, allowlisted exception names and a fixed assertion/exception kind.
No raw stdout, traceback, assertion values, parameter reprs, arbitrary
exception messages or absolute paths are persisted or sent to mission
cognition. Known environment secret redaction is best-effort; test identifiers
are still repository-controlled data, not instructions. Only use trusted repos.
Output can be misleading or incomplete; this is not proof of a root cause.

The record is validated against the exact SHA, workspace, preset, execution
status, timestamp, exit code and test count. It is included in the WorkState
checkpoint and terminal event, then existing Mission Evidence binding and
review prompt. The status command reports capture and entry count only.
Non-mission work and normal chat do not acquire this diagnostic payload.
CI logs are not fetched. Timeout/unsupported output can be not_captured
or unparsed, never fabricated. No new test run, model call, repair or
permission is introduced; old failed results without this evidence stay
unknown. A prior escalation is not automatically reinterpreted or replayed.

### NA-07.6.3.2 — Continuation Admission (preview only)

The original owner of an active, base-pinned integration mission with a
returned first task, verified lineage, exact bound terminal evidence and
observed review can explicitly request one continuation preview:

    /mission@ragnacobot continue-preview <mission_id>

An existing propose_task is reused without a model call. An escalation can
be re-evaluated in one new read-only cognition turn (one decision reserved
at claim, even if remote preflight fails). Wait/finish are not converted into
tasks. The original review and original grant are unchanged. At least one
decision for a future result review, one task and one worker turn must remain.
No automatic promotion of existing missions and no revival after expiry.

The preview binds mission, event, prior work, result and review digests,
generation, repository, branch, exact parent SHA and owner message. Host
checks the remote branch without writes before planning and again after a
new model turn. Network calls are outside the control lock. Admission is
persisted only against a still-live matching checkpoint and current budget
and executor availability. The result is an audit snapshot, NOT a write
ticket; remote head can change again. Identical previous task text is
rejected, not a semantic duplicate detector. No retry on failed preview or
after interrupted claim. No second Developer, tests, branch writes, repairs
or finish are executed. No new settings.

### NA-07.6.3.3 — Sequential Developer Dispatch (second task only)

    /mission@ragnacobot continue-execute <mission_id>

Original owner only; requires a still-active base-pinned integration mission
and exact eligible continuation preview. This is a new explicit amendment
for exactly one additional task, not a retroactive grant or generic permission.
The original grant, first result, review and preview remain unchanged.
Host reserves task 2 and worker turn 2 atomically, binds a fresh Work ID,
rechecks the remote branch at the pinned predecessor immediately before
Developer, and instructs Developer to continue that existing branch with
one nonempty direct child. No new branch, merge, rebase or force push.
Host independently checks branch/SHA and sole parent/tree; the prior
admitted verification route and preset must be preserved. Prior required
repository artifacts are carried forward where metadata permits. Previous
result is supplied as DATA ONLY, not authority. Local tests remain configured
Host actions. A terminal result is bound independently from task 1 and only
verified lineage advances the historical integration checkpoint. Failed
preflight or ambiguous calls are never replayed. Ready unclaimed permission
can survive restart, but reserved/bound work is interrupted. No task 3,
new cognitive review, auto repair or formal mission finish yet. No new
settings. Remote checks are not atomic locks, prompt restrictions are not
a sandbox, and Git lineage does not prove semantic correctness.

### NA-07.6.3.3.1 — Mission Grant Renewal (first checkpoint)

    /mission@ragnacobot renew <mission_id> <minutes 1..1440>

The original owner may renew the latest expired integration mission only
after task 1 returned with verified lineage and an observed eligible
continuation preview, before any second-task permission exists. The original
grant and preview are immutable; an append-only renewal ledger records fresh
owner message, prior/new expiry, and the rebound preview. Effective expiry
is evaluated by Host against the latest renewal, with the same original
generation, owner, chat, repo, goal, criteria and budget. No renewal of
revoked/invalidated missions or after a control generation change. No pending
or ambiguous cognition/worker is resumed. Revocation also closes an expired
mission against future renewal. No new model call, work reservation or Git
operation at renewal. The prior remote observation timestamp is preserved;
continue-execute is still required and rechecks the actual remote head before
Developer. This narrow first-checkpoint renewal does not yet recover arbitrary
interrupted missions or renew live missions.

### NA-07.6.3.4.1 — Accumulated Cognition

    /mission@ragnacobot review-accumulated <mission_id>

Original owner, active mission, exactly two returned tasks with matching
terminal evidence and a verified two-commit lineage. One read-only CWA turn
on the existing mission lane, charged at durable claim. Both results,
original criteria, earlier decisions, remaining budget, renewal metadata
and exact lineage are provided chronologically. Earlier failures are
historical, not a substitute for latest-SHA evidence. Worker summaries
and artifact metadata are not semantic verification. No fresh remote
read, test run, third task or formal completion. The accumulated decision
is persisted independently of earlier reviews. Revocation, expiry,
checkpoint mismatch and interrupted claims fail closed; no automatic
retry. Unverified second commits and expired missions after task 2
remain recovery work for later stages.

### NA-07.6.3.4.2 — Generalized Task Ledger (read model)

    /mission@ragnacobot ledger
    /mission@ragnacobot ledger 2

A unified ordered read model exposes task identity (mission ID + ordinal),
predecessor, proposal, branch/base, lifecycle, work/event IDs, exact terminal
result, lineage proof, review and worker reservations. The SQLite
mission_task_ledger and mission_task_attempt_ledger views migrate the first
two legacy slots logically, without copying, mutating or deleting the
original evidence. Subsequent legacy transitions appear in the same
transaction snapshot. Unknown initial reservation timestamps stay unknown.
Ready second tasks are not charged. The accumulated review now consumes
the common read model for its existing two-task scope. Older reviews and
their checkpoint digests remain valid.

Native schema slots 3..30 and per-task attempts are present for the next
stage (within the existing mission limits). There is deliberately no
runtime writer, admission or execution route for native tasks yet. Old
budget counters and grant checks remain authoritative; ledger counts
are observational and status reports discrepancies. Ledger pages are
read-only, six entries per page; no model calls, no external actions,
no third task or formal completion. No new settings.

### NA-07.6.3.4.3 — Autonomous Continuation Grant (preview only)

    /mission@ragnacobot start-autonomous demo 1440 20 10 20 | goal | criteria
    /mission@ragnacobot autonomous-preview

New explicit owner opt-in only. Immutable bounded_sequential grant in the
original mission body, with the same owner, chat, generation, deadline,
repository, isolated integration branch, criteria and budgets. One direct
GitHub Developer turn per task, no merge, peer delegation or formal finish.
Existing start-integrate grants are not upgraded. The existing first-task
execution and first-result review run as before. The next-task evaluator
reads the common ledger, requires a gap-free verified historical lineage,
matching returned work, event, proposal, and observed review, exact
budget accounting and one reserved future review decision. A stopping
decision is not permission to create another task; repeated task text
is rejected. A candidate binds the grant, full ledger digest, counters,
prior event and exact parent. Preview is read-only (except existing
expiry refresh); it never claims a remote observation or reserves work.
Manual continuation and first-checkpoint renewal are not supported on
this new grant type yet. Automatic continuation, native task writes,
remote preflight/dispatch and formal goal evaluation are later stages.
This is an authority envelope, not a semantic sandbox for model text.

### NA-07.6.3.4.4.1 — Autonomous Dispatch (second task)

New start-autonomous missions (including active grants created by .4.3)
automatically reserve task 2 after a verified first terminal result and
observed propose_task review. The immutable admission snapshot is recorded
in mission_autonomous_dispatch in the same SQLite transaction as task and
worker-turn reservations. It cites the original owner grant, not an
invented Telegram amendment or continuation-preview record. The same
second-task executor, exact branch/base checks, direct one-turn Developer,
lineage, inherited verification and terminal binder are reused. No
additional cognition or human command is required.

Reservation precedes network preflight so a crash or mismatch cannot
cause repeated remote attempts. The existing worker checks the remote
head before Developer; a failed check consumes the reservation and stops
without a Developer call. Startup interrupts previously reserved/bound
tasks; no replay. A later task still requires a new implementation stage.
The ledger exposes the autonomous proposal and source, without copying
legacy results. Old non-autonomous grants retain the explicit workflow.
Automatic second-result review, third and later tasks, grant renewal and
formal completion remain disabled for autonomous missions in this stage.

### NA-07.6.3.4.4.2 — Continuous Cognition (second result)

An active bounded_sequential mission with a returned verified automatic
second task now claims one accumulated review without an extra Telegram
command. The original grant and immutable automatic admission are checked
against the first reviewed result, second terminal result, exact lineage,
budget and current Host policy. The checkpoint digest excludes only the
latest review itself so claim/debit and completion do not change it.
The original grant message is the source; no fabricated manual preview.
The existing accumulated cognition lane, strict decision schema, generation
fence and restart/no-replay semantics are reused. Legacy missions still
require the explicit review-accumulated command. No third execution, formal
finish, automatic retry or fresh remote verification is added here.

### NA-07.6.3.4.4.3 — Autonomous Loop Control

For bounded_sequential grants, tasks 3..30 now use native ledger rows and
immutable per-task admission records. Each task reserves one worker turn
and each returned verified result may claim one accumulated observation.
All prior task admissions bind the exact ledger prefix and grant; current
budget, last review, parent, branch and remote verification gate execution.
First/second task and legacy manual workflows remain unchanged. No repeated
reservation after a crash, no formal finish, no merge or peer delegation.
A stop/wait/escalate/finish proposal, invalid/unverified checkpoint, or
exhausted budget prevents more dispatch. Native task result binding uses
the same event cursor transaction and exact branch/SHA verification.
The existing persistent cognition lane sees chronological full task evidence.
No automatic retry or repair of unverified commits; interrupted reservations
remain charged. A stopped proposal leaves the mission active until revoked,
expired or future formal goal evaluation. Existing autonomous grants apply
within their original limits; non-autonomous grants are not widened.

### NA-07.6.3.4.4.4.1 — Artifact Scaling

Worker reports and ordinary revision merges remain limited to five
declarations. Mission continuations use a separate Host-only aggregate
(maximum 150 locators = 30 tasks × 5 declarations). Only required
repository paths from the previous verified result are inherited;
Actions/local outputs are not carried to a different SHA. The fresh
report retains its original five-item validation. All accumulated
repository metadata is re-observed at the exact new verified SHA;
availability, links and test outcomes are never inherited. Persisted
artifact validators accept the bounded aggregate, with at most five
non-repository records, while retaining per-item identity checks.
No required path is silently dropped on overflow. Telegram cards and
keyboards show at most ten artifact entries; the full result and
downloadable work journal retain the complete bounded list.
Post-lineage stages distinguish declarations, verification admission,
mission accumulation and result checkpoint. This change does not replay
a failed work, recover old results, or alter mission budgets/permissions.
Durable post-commit checkpoints and verification recovery are later steps.

### NA-07.6.3.4.4.4.2 — Durable Post-commit Checkpoint

For integration missions, the independent exact child/tree/parent proof
and the normalized ready Developer report (original verification proposal,
at most five declared artifacts and bounded summary) are saved atomically
in SQLite before artifact accumulation, admission or test execution.
The immutable digest binds grant, task, proposal, branch, work ID,
predecessor evidence and commit identity. Reports are untrusted claims;
this checkpoint is not test evidence, execution authority or goal proof.
The old terminal result and task ledger remain unchanged, including their
historical digests. An optional separate first failure observation records
only a bounded Host stage and error class, no raw exception text.
Read-only command: /mission@ragnacobot post-commit [task number].
Older lineage without a report is explicitly legacy_lineage_only;
no reports or test results are reconstructed by guessing.
Crash after checkpoint can leave verification incomplete; this stage
does not resume it, issue Developer calls, widen grants, or modify the
failed terminal record. Verification recovery is the next stage.

### NA-07.6.3.4.4.4.3 — Verification Recovery (native local route)

One verification-only attempt for the latest autonomous native task (3..30)
with a failed/interrupted terminal event, preserved direct-child lineage and
an admitted predecessor local preset. The exact history and proposal must
match; only repository artifact declarations are supported. A durable
post-commit report permits an automatic attempt; a legacy lineage-only task
requires the original owner to name the exact mission, task and SHA and
explicitly declare up to five additional required paths:
    /mission@ragnacobot recover-verification <mission_id> <task_no> <sha> | path; path

Host claims the attempt before network/test operations, rechecks remote HEAD,
parent/tree, admits the original local preset, prepares a fresh exact-SHA
workspace, runs tests and re-observes required artifacts. It checks remote
identity again before success. Failure/interruption does not replay or advance
the mission. A successful observation is stored separately, linked to the
original terminal event (not a fabricated event), and overlays the effective
ledger result. Original WorkState/event/native terminal rows remain unchanged.
No new task/worker debit, Developer call, repository write or formal finish.
The usual accumulated review can then claim one cognition turn.
This stage does not support first/second task recovery, cloud/hybrid recovery,
non-repository artifacts, retry after a claimed attempt, or expired grants.

### NA-07.6.5.1 — Regression Evidence

Read-only Host observations for each exact verified integration task, including
historical tasks of the active mission. Independent GETs check both commit
identities, the direct parent and both tree IDs; full untruncated recursive
trees are compared by path, type, mode and object SHA. Test and verification
configuration groups use path heuristics, not semantic analysis.
Counts and digests cover all leaves (including symlinks and gitlinks);
directories are not counted. At most 20,000 tree entries and 12 safe path
samples per group; the existing 4 MiB remote response limit still applies.
Unavailable/invalid trees are explicitly unknown. No blob downloads or code
execution. A separate SQLite record per task is claimed before reads, never
replayed after interruption, and does not alter ledger or grant digests.
Latest unobserved task is prioritized before cognition; older active history
is backfilled by subsequent ticks. No model or worker budget is charged.
Observation does not gate execution on semantic test preservation; cognition
receives compact exact-SHA counts and digest. No live HEAD assertion.
Read-only command: /mission@ragnacobot regression [task number].

### NA-07.6.5.2 — Verification & Artifact Continuity

Read-only projection of the persisted mission ledger, including original terminal
results and distinct verification recovery overlays. Existing exact-SHA validators
bind local execution, CI, verification plan and artifact metadata to each result.
Historical checks remain historical; missing or mismatched records are unknown.
Required repository artifact locators are tracked across successive tasks, without
carrying their old availability onto a new SHA. Local and Actions artifacts remain
attempt-specific. Recovery attempts retain their state and evidence digest without
promoting failed attempts. No new SQLite state, tests, worker calls or network reads
are needed to render the history. No fresh download, rehash, live availability or
HEAD assertion; this is metadata continuity, not content or semantic validation.
Read-only command: /mission@ragnacobot verification [task number].

### NA-07.6.5.3 — Final Project Snapshot

One durable read-only observation per latest verified integration checkpoint.
Host reads the exact remote branch ref before and after reading the initial
and final commit identities and recursive Git trees. Mismatch/changed ref is
recorded without promoting a foreign commit; API failures remain unknown.
Net path/type/mode/object changes are compared against the original pinned
base, with the existing regression groups, limits and digests. Required
repository artifact paths are checked against final regular-file Git objects
and matched to saved blob identities when available. No blob downloads or
fresh test execution. Latest result digest binds the snapshot to saved tests;
no implication of semantic correctness. Separate SQLite state survives restart;
claimed attempts are interrupted rather than replayed, and old snapshots stay
historical. No worker/cognition budget debit, authority change or formal finish.
Two matching ref reads are not an atomic lock or a current HEAD guarantee.
Read-only command: /mission@ragnacobot snapshot.

### NA-07.6.5.4 — Accumulated Evidence Manifest

Deterministic versioned projection of the durable ledger and Host observations.
Binds goal/criteria, task identity, lineage, verification and recovery history,
regression observations and final snapshot through canonical SHA-256 digests.
Cross-checks regression requests against verified task identities, adjacent tree
leaf digests, snapshot checkpoint/HEAD/base/final tree and required Git blobs.
Separates conflicts from coverage gaps. Historical failures remain historical;
only the latest admitted verification route determines its verification gaps.
Unknown optional CI/local evidence is explicitly a limitation, not a failure.
The same persisted facts regenerate the same manifest digest after restart.
No additional database, remote reads, worker/model calls or authority. Digests
are not signatures or semantic evidence. Consistency means no detected conflict,
not proof of complete evidence or goal satisfaction. No formal finish.
Read-only command: /mission@ragnacobot manifest.

### NA-07.7.1 — Goal Evaluation Contract

Read-only deterministic v1 contract bound to the current persisted evidence
manifest and original goal/criteria. Criteria retain original order and text
with C01..C08 identities and text digests. Typed evidence catalog distinguishes
Host observations, missing observations, worker reports and manifest context.
Records carry digests; bounded samples are not exhaustive content evidence.
The strict response parser rebuilds the contract from Host data, rejects stale
manifest/contract digests, unknown or duplicate criteria/evidence IDs, missing
criteria, invalid statuses, and over-limit responses. Non-unknown assessments
must cite at least one observed Host record; citation validity is not semantic
entailment. Unknown may cite missing evidence or no references. A valid result
is assessment-only, including when all criteria are marked satisfied. No model
call, storage, scheduler, new grant, completion admission, or formal finish.
Read-only command: /mission@ragnacobot goal-contract.

### NA-07.7.2 — Goal Evaluation Cognition

Existing autonomous missions require explicit owner /mission@ragnacobot
 evaluate-goal after a verified propose_finish checkpoint and settled regression
and snapshot observations. A durable ready/claimed attempt binds exact contract,
manifest, intent, event and budget; claim charges one existing cognition decision.
Only one attempt per mission in this stage. Claimed attempts are interrupted on
restart and never replayed. The existing mission CWA lane receives one canonical
read-only assessment prompt; strict validation occurs against current Host data
at persistence, with generation/expiry/checkpoint fencing. Review decisions and
bounded failure diagnostics are now typed evidence; recorded decisions are not
proof of their truth. No Developer, merge, new grant, or completion transition.
Historical task admission accounting excludes the separate evaluation debit;
total budget still includes it. Read result: /mission@ragnacobot goal-evaluation.

### NA-07.7.3 — Completion Admission Preview

Explicit owner-only /mission@ragnacobot completion-preview revalidates the live
mission grant, stopping checkpoint, exact saved evaluation (reparse original
schema and compare normalized result/digest), all criterion statuses, manifest
consistency/coverage, and idle executor. If those checks pass, one bounded GitHub
ref GET runs off the Telegram polling thread under the native worker lock; local
identity and control are rechecked afterward. A changed or unavailable ref,
expired grant or stale assessment fails closed. Technical readiness is separate
from formal authority: every preview remains blocked for formal finish in this
stage, including with a matched HEAD. No budget debit, CWA, Developer, write,
completion grant, or lifecycle transition. The preview is not persisted or
reusable as a ticket; repeat commands explicitly request new observations.

### NA-07.7.4 — Durable Mission Completion

- `/mission@ragnacobot complete <mission_id>`: explicit original-owner completion-only authorization for the latest mission. A 120-second claim is bound to the exact original grant, evaluation, manifest, checkpoint and generation. A mission expired by deadline can be completed only if its evaluation was durably observed before expiry, scope and owner are unchanged, and fresh HEAD and all gates pass. No development grant is extended or reactivated. Revoked/invalidated missions are not eligible.
- `/mission@ragnacobot completion`: saved completion summary. `status` also reports the durable completion. `completion-preview` remains non-authorizing.
- `/mission@ragnacobot start-autonomous-complete` (same arguments as start-autonomous): explicit original opt-in to one automatic goal evaluation and automatic completion, within original mission budgets and deadline. Existing start-autonomous behavior remains unchanged.
- Claim before network I/O, one bounded remote HEAD read, revalidation under control and SQLite transaction, immutable completion record plus lifecycle transition to completed in that transaction. No replay after interruption, no extra worker/commit, no merge or semantic certification. Remote observation is not an atomic lock against third-party branch writes.

### NA-07.7.5 — bounded goal recovery

Preserve the original evaluation row format and archive the previous attempt
with a digest and source identity before arming a second attempt. At most two
attempts per mission, with one debit per actual claim (including interrupted
claims). `/mission@ragnacobot goal-recovery` reports attempt history and next
allowed route; `retry-goal <mission_id>` explicitly authorizes a second read-only
assessment after failure/interruption or a changed contract on the same stopping
checkpoint. No same-contract retry after a valid negative/unknown assessment.
New start-autonomous-complete grants explicitly opt in to one automatic format
repair; existing grants are not widened. Ambiguous transport and restart never
automatically replay. No retry after terminal state, generation change or budget
exhaustion. `goal-evaluation C03` shows the full reason for a single criterion.
Only the latest valid assessment can pass completion admission. A blocked HEAD
or missing evidence is diagnostic, not an authorization for new work. Continuing
development after propose_finish requires a separate future admission design.

### NA-07.8.1 — accumulated cognition recovery

`/mission@ragnacobot retry-accumulated <mission_id> <task_no>` explicitly permits
one new read-only accumulated decision for the latest failed-format checkpoint
(task 2..30) within the live original grant and remaining cognition budget.
New start-autonomous-complete grants opt in to one automatic format retry per
checkpoint; existing grants are not broadened. Original failed review, source,
checkpoint and digest remain archived. No additional Developer invocation for
that same task. Historical admission validation counts the extra charged attempt
at its exact ledger prefix. The retry has its own identity; late original
responses cannot complete it. Transport failures and claimed restart interruption
are not automatically retried. Strict parsing remains; accumulated task format
errors distinguish excessive length, empty task, invalid type and unexpected task.
A successful recovered decision is subject to all ordinary dispatch/HEAD gates.

### NA-07.8.2.1 — Source Evidence

`/mission@ragnacobot source-acquire <mission_id>` explicitly authorizes one
read-only acquisition at the latest active autonomous stopping checkpoint.
The project must be enabled in WORK_ARTIFACT_PROJECTS. Only matching required
repository artifacts from the confirmed final snapshot are eligible; no arbitrary
paths or ref input. Up to 8 regular UTF-8 text files, 48000 bytes each, 100000
bytes total; hidden and credential-like paths excluded. Re-read exact commit
identity and tree, fetch by Git blob SHA, verify Git object hash and byte length,
store content and SHA-256 in a durable observation. No file execution, test rerun,
Developer or CWA call, budget debit or grant extension. Claim before network I/O;
no automatic replay after interruption. `source-evidence` shows metadata/digests
only. A valid current bundle enriches the goal contract (F01...); the original
assessment is retained and becomes stale. No automatic re-evaluation in this
stage. This is content evidence, not proof of semantic correctness or per-test
execution. File contents are untrusted data in the assessment prompt.

### NA-07.8.2.2 — structured unittest evidence

Mission unittest runs now collect bounded per-test outcomes (up to 256 distinct
started test IDs) from a Host-owned unittest callback launcher. Failed subtests
are attributed to the enclosing test; setup errors, duplicate or incomplete IDs,
count/exit inconsistencies and oversized details do not become complete detailed
evidence. Legacy aggregate records remain unchanged. The runner is not a sandbox;
repository code can affect its own interpreter and output. No raw test logs in
detailed evidence.

`/mission@ragnacobot test-acquire <mission_id>` authorizes one distinct local
unittest rerun of the active stopping checkpoint, with matching Source Evidence,
original admitted local unittest route and configured project. Recheck remote
branch and commit, materialize a new detached workspace, use the existing runner
and time/output limits, recheck clean workspace and remote HEAD. Preserve original
result and budget; no Developer or model invocation, no commit. A failed rerun
is new contrary evidence, not an erased result. Incomplete/interrupted attempts
are not replayed automatically. `test-evidence [page]` displays ten test IDs per
page; observed rerun evidence V01 enriches the goal contract without automatic
re-evaluation. Completion is blocked if an explicit rerun was attempted but is
not a current passed observation. No deadline extension.

### NA-07.8.2.2.1 — Post-Mission Verification, test-only v1

`/mission@ragnacobot post-test-acquire <mission_id>` explicitly authorizes
one existing Local Runner unittest rerun of the latest expired stopping mission
(expired by deadline only). The Host atomically records a separate immutable
60-minute grant and the one-shot test claim, binding original grant digest,
owner/chat/generation, exact stopping checkpoint and new authorization message.
The original mission remains expired; its grant and budgets are not renewed.
Remote/workspace checks, configured unittest scope, cancellation and result
fencing remain enforced. No automatic replay after interruption or expiry.
`post-verification` reports the grant and attempt state. Ordinary `test-acquire`
still requires an active mission. No Developer, writes, merge, reactivation,
additional source/scope acquisition, goal assessment or completion authority is
introduced by this test-only version. Later verification lanes require their own
explicit admission. Test details retain the post-verification grant identity.

### NA-07.8.2.3 — complete per-commit scope evidence

`/mission@ragnacobot scope-acquire <mission_id>` authorizes one read-only
observation of the latest verified stopping checkpoint (active or expired by
deadline). Separate immutable request, at most 60 minutes, fenced by owner,
chat, generation, original grant and exact checkpoint. No local code execution,
Developer, repository writes, reactivation, or goal turn. Re-read Git commit
identities and full untruncated recursive trees; compare each adjacent pair and
require the original regression comparison digest to match. Retain every changed
leaf path including object type, mode and old/new SHA, including transient edits.
At most 256 changes and 96000 UTF-8 JSON bytes; over-limit data is unavailable,
not a misleading partial observation. Required artifacts are a reference set,
NOT a machine-authorized allowlist or proof of scope compliance. Q01 adds complete
path deltas and historical budget facts to the goal contract. `scope-evidence [page]`
shows eight changes per page. No automatic replay after interruption or expiry.

### NA-07.8.2.4.1 — post-expiry goal assessment

`/mission@ragnacobot post-retry-goal <mission_id>` explicitly admits one
remaining goal turn for the latest owner-authorized deadline-expired stopping
mission. Requires current observed Source, Test and Scope bundles, verified
stopping checkpoint, a prior observed assessment, a different contract for
that same checkpoint, original decision budget and original two-attempt limit.
Atomically archive the previous assessment and charge the new claim before CWA
I/O. The request binds all three bundle digests, original grant, owner/chat,
generation, prior assessment and a separate 60-minute deadline. No scheduler
reactivation or automatic replay after a failed/ambiguous/interrupted turn.
The original mission remains expired; no developer, test or repository write
permission, and no completion authority. Ordinary retry-goal remains active-only.
A successful assessment is not completion; completion admission for this new
authority type is intentionally a separate stage.

### NA-07.8.2.4.2 — post-mission completion

The existing owner-only `completion-preview` and `complete <mission_id>`
commands now support a deadline-expired mission with a persisted post-expiry
assessment. Revalidate its original and post-goal authority, historical
assessment time window, exact contract, all three current evidence bundle
digests, original budget and criteria. A consumed assessment grant may be
expired; it is historical evidence, not fresh authorization. A separate manual
completion claim (120 seconds) is still required, with fresh remote HEAD
observation (maximum age 15 seconds), repeated local checks and atomic
completion record/lifecycle update. The completion record retains both
assessment identities and the post-goal authority. No new CWA, tests, Developer,
repository writes, merge or reactivation. Preview is not a completion ticket.

### NA-07.8.2.4.3 — autonomous evidence before goal evaluation

New opt-in command: `/mission@ragnacobot start-autonomous-evidence` with the
same arguments as `start-autonomous-complete`. Requires configured GitHub
artifact scope and local unittest preset. The original grant explicitly permits
one Source read, at most one fallback unittest rerun and one Scope read.
After verified propose_finish, the Host collects evidence in that order,
reusing valid detailed final native unittest results rather than running again.
Each claim uses the original owner message only in its explicitly opted-in
lane; the existing per-mission unique constraints and restart fences apply.
The goal gate requires current source, passing detailed tests and complete
scope evidence, and a bounded contract (220000 UTF-8 JSON bytes). No new
cognition charge for acquisitions. A failed/interrupted/unavailable acquisition
blocks the evaluation; no automatic replay, no post-expiry acquisition and no
automatic retry of a valid partial assessment. Existing commands and legacy
grants retain their old behavior. `auto-evidence` is read-only diagnostic.

### NA-07.8.2.4.4 — source evidence resilience

Configure an optional read-only `WORK_CI_TOKEN` for GitHub API limits.
Within a single admitted source claim, immutable blob GETs can retry at most
three times per distinct blob. Network errors and HTTP 500/502/503/504 use
bounded backoff; 429 or rate-limited 403 respect numeric Retry-After/reset
headers. Wait at most 60 seconds per retry, otherwise stop with a recorded
not-before time. Auth/format/integrity/size errors do not retry. Each blob
attempt is durably reserved before I/O; restart interrupts the claim, never
replays it. Commit/tree reads remain on existing observation paths.
`source-recover <mission_id>` explicitly authorizes one new source read for
the latest active opt-in mission after a transient/legacy blob failure, with
exact same checkpoint, no scope change, no model or development call. Old
attempt is archived, old message fenced, original grant/deadline unchanged.
A successful recovery allows the original automatic scheduler to continue.

### NA-07.8.2.4.5 A/B — goal cognition isolation and diagnostics

Each admitted Goal Evaluation now requests a fresh ordinary persistent CWA
conversation (`conversation=None`, `temporary=False`, canonical verification
on). Controller/coordinator/developer/main lanes are never attached or
updated. Known lane IDs and repeated evaluation IDs in the running process
are rejected. This isolates conversation history, not account-level memory
or personalization. The canonical contract and attempt/decision ceilings
remain unchanged. No transport retry, no additional assessment authority.
`goal-diagnostics` locally reconstructs the current prompt and shows byte and
character counts, contract/prompt digests and evidence category sizes. It is
not a past request trace or token estimate. Dispatch logs record actual
prompt size/digest; stream failure logs indicate ambiguity and presence of
body preview without exposing the body. Context compaction and read-only
reconciliation of submitted requests are separate future work.


### NA-07.8.2.4.5 C0 — isolated CWA size probe

Stop AgentRelay before the live experiment to avoid concurrent account traffic.
From the checkout using its existing virtual environment and selected profile:

```powershell
python cwa_size_probe.py
python cwa_size_probe.py --execute
# Optional single-size observation (not automatic retry):
python cwa_size_probe.py --sizes 163882 --execute
```

The default is a local dry-run: six exact ASCII prompt sizes (1024, 16384,
65536, 131072, 163882, 220000 UTF-8 bytes), deterministic synthetic padding,
and SHA-256 metadata. No credentials are loaded without `--execute`.
Live mode uses AgentRelay's configured auth file and pinned CWA dependency,
GPT-6 High, a new ordinary persistent chat per request, and canonical final
text verification. It creates up to six chats and consumes account usage.
Each dispatch/result is JSON on stdout, without prompt text, response text,
credentials, conversation IDs or HTTP body. Stop on first failure, wrong
control token or invalid/repeated conversation identity; no application-level
retry. A stream error (including HTTP 200) does not prove non-submission.
Exit codes: 0 all selected cases passed/planned; 1 unsuccessful observation;
2 invalid arguments/configuration; 130 interrupted.
No Telegram, mission state, budgets or executor changes. Synthetic ASCII
byte counts are not token counts or the serialized HTTP body size; passing
the probe does not establish success on real mission evidence or isolate
size from all other service/transport variability. Probe results are not
goal evaluation evidence. Existing chats are not deleted.


### NA-07.8.2.4.5 C0.2 — synthetic attachment probe

Stop AgentRelay before running live probes. The existing text mode is unchanged.

```powershell
python cwa_size_probe.py --attachment
python cwa_size_probe.py --attachment --execute
# Optional targeted observation, matching the prior failed mission prompt:
python cwa_size_probe.py --attachment --sizes 163882 --execute
```

The attachment mode uses a short fixed instruction and one synthetic TXT file
per fresh ordinary conversation (64/96 KiB, 163882 bytes, 256/512 KiB, 1 MiB).
Five independently random 128-bit markers are placed at the start, quarter,
middle, three-quarter and end positions. Their values are never sent inline
or logged. Each file is different; dry-run and live file digests will differ.
The local temporary file is removed after the call, including on failure.
The remote upload/chat may persist; no remote delete or automatic resend.
Only exact five-key JSON with all five correct values passes. Failure to
extract a marker or conform to the response format is not proof of upload
failure. A pass supports access to five dispersed locations, not full-file
coverage, exact remote byte integrity, or semantic assessment ability.
No mission data, grants, budgets, or production cognition transport changes.
Each live case consumes account usage and uploads synthetic bytes only.
Stop on the first unsuccessful case; no automatic fallback to text.


### C0.2.1 — attachment response diagnostics

The attachment probe still requires all five exact markers and one JSON object
with precisely the five expected keys. It first tries strict JSON and, only
on a syntax failure, supports up to three complete Markdown JSON fences,
escape or JSON CodeBlock envelopes, an initial BOM, and a bounded set of
HTML space entities / Markdown hard line breaks outside quoted JSON strings.
It never edits marker values, extracts JSON from prose, accepts duplicate
keys, or changes production mission parsers. No additional CWA call.

Results include response_format (strict_json, normalized_json, invalid),
raw_format_reason, format_reason, recognized wrappers, normalization counts,
response length and SHA-256 (bounded to 8192 characters). A format failure
reports null marker counts rather than implying no markers were found.
No raw response, marker values or chat identifiers are emitted.


### NA-07.8.2.4.5 C1 — opt-in goal evidence attachment transport

Set `MISSION_GOAL_ATTACHMENT=on` in the selected AgentRelay environment
(default `off`). The operator explicitly authorizes uploading the same
admitted goal contract as an ordinary ChatGPT attachment, which may remain
in account storage. Only use for data authorized for this account and retention.

Only Goal Evaluation changes: the complete unchanged UTF-8 JSON contract
is sent in one temporary local goal_evidence.txt with compact inline
instructions, original goal/criteria, digest identities and file metadata.
The prompt permits inspecting that attachment only, not external actions.
This is a prompt policy, not a technical tool sandbox; retain the existing
read-only account acknowledgement and restrictions.

The Host checks the claimed request against the exact canonical contract
before file creation/send. Original attempt/decision/expiry/admission limits
and response parser stay unchanged. Experimental file and inline prompt caps
are 220000 and 16384 UTF-8 bytes respectively; existing stricter admission
limits still apply. No automatic fallback, replay, extra model turn, registry
mutation, mission reopening or completion authority. The local temporary file
is cleaned up on exit from the call; no remote file/chat deletion is attempted.
Dispatch metadata is logged without file contents. goal-diagnostics reconstructs
the configured transport and file hash/sizes; not a historical dispatch trace.
A valid structured answer does not prove file access or semantic completeness.
C1.1 requires separate semantic live testing. Old exhausted missions remain exhausted.


### NA-07.8.2.4.5 C1.1 — non-admissible semantic goal probe

Stop the relay before this standalone local probe (it holds the selected
profile process lock). Enable MISSION_GOAL_ATTACHMENT=on and retain the
existing mission cognition/read-only acknowledgement. Use the exact expired
mission ID and contract hash from goal-diagnostics.

```powershell
python cwa_semantic_probe.py --mission-id <32-hex-id> --contract-sha256 <64-hex-digest>
# After checking the dry-run and consenting to retained real evidence:
python cwa_semantic_probe.py --mission-id <32-hex-id> --contract-sha256 <64-hex-digest> --execute
```

Only an expired mission with both historical attempts charged and failed
with transport_failed on the exact same contract is eligible. The selected
profile, local bot identity, group, configured owner and repository must
match. SQLite opens read-only/query-only; no runtime initialization, refresh,
migration, mission mutation, approval, new production attempt or budget debit.
No credentials are loaded by the dry-run's CWA client (no client is created).
Each explicit --execute authorizes one separate ordinary retained chat with
the same C1 attachment/prompt and canonical response verification; no
automatic retry, fallback, or execution. The temporary local file is removed.
Existing registered conversation identities are rejected. The local output
contains original criteria, untrusted model reasons, and referenced evidence
IDs/kinds/states; it may contain sensitive project details. Review locally
before sharing. The report is not imported into MissionStore and cannot be
used to finish or reactivate a mission. Structural pass means the existing
parser accepted the answer, not that its semantic reasoning is correct.
The operator must review each reason against the original evidence.


### NA-08.1 — Collaboration Foundation

See [Collaboration Protocol v1](COLLABORATION_PROTOCOL.md) for the neutral
HTTP mailbox, durable independent commitment stores, Ragna's owner-only
commands and Yuki integration specification. Disabled by default; no model
or native work dispatch. Existing autonomous mission grants are unchanged.


### NA-08.1.1 — GitHub Collaboration Transport

GitHub is the default coordination transport. See [GitHub collaboration](GITHUB_COLLABORATION.md) for setup, Issue/PR protocol, identity checks and ordinary messages. Use COLLABORATION_TRANSPORT=http for the original mailbox. No server required for GitHub mode; no autonomous model dispatch yet.


### NA-08.2 — Autonomous GitHub peer dialogue

Use `/colab` (legacy `/collab` alias). Opt in to bounded owner-started dialogue with `COLLABORATION_COGNITION=on` and `COLLABORATION_READ_ONLY_ACK=on`. See [GitHub collaboration](GITHUB_COLLABORATION.md). No automatic work or commitment execution.


### NA-08.3 — goal-driven initiative

`/colab start` initiates a bounded conversation from the owner goal, without a seed message. `/colab start-work` explicitly allows one existing local autonomous-evidence mission with the original goal/criteria and bounded budgets. See GITHUB_COLLABORATION.md. No peer authority expansion or automatic merge.


### NA-08.4 — shared mission admission

`/colab shared` and `/colab shared-manifest` offer one immutable planning goal. A separately configured peer may auto-join under local policy. Both start initiative automatically; no peer-triggered development authority. See GITHUB_COLLABORATION.md.


### NA-08.5 — negotiated shared work

`/colab shared-work` enables an explicitly scoped development manifest; independently opted-in agents negotiate a two-task plan and launch their existing native missions on separate branches. See GITHUB_COLLABORATION.md. No merge or shared completion.


### NA-08.6 — isolated integration

Opt in with COLLABORATION_SHARED_INTEGRATION=on on both agents. Shared work pins one base SHA, opens task PRs against an isolated review base, reviews exact peer source, and constructs a new isolated result branch only after mutual approval. No default branch writes or shared completion. See GITHUB_COLLABORATION.md.


### NA-08.7 — shared goal completion

Both opted-in Hosts independently verify and test the exact integrated checkpoint, assess every original criterion and exchange matching votes. Only two positive votes admit completion. No default-branch merge; failed verification remains blocked. See GITHUB_COLLABORATION.md.


### Developer connector account selection

When several GitHub accounts are connected to the same ChatGPT account, set
`WORK_GITHUB_LOGIN=kymuco` (or the agent's own GitHub login) in that profile.
Every Developer turn, including repairs, instructs the model to verify the
selected connector identity and explicitly use that account, or return blocked.
Empty preserves legacy behavior. This is a model instruction, not a credential
boundary or independently verified write attribution. The separate
`COLLABORATION_TOKEN` is still authenticated by the Host. This setting does not
make the main, coordinator, or cognition contexts read-only; their documented
read-only acknowledgement conditions remain unchanged.


### NA-08.8.1 bounded peer revision

Both profiles must opt in with `COLLABORATION_SHARED_REVISION=on` (requires
shared integration). New `shared-work` JSON may specify `"revision_limit":1`.
A peer's authenticated exact-SHA `revise` review can then admit at most one
new native mission per actor, pinned to the rejected result and limited to
its original task paths, one commit, and the original shared deadline. Old
missions are not reopened; earlier branches and reviews stay historical.
New results must reference the preceding SHA and review digest. New reviews
are bound to the replacement SHA. Unknown reviews and second revisions block.
This does not provide a sandbox or permit changes outside existing scope.


### NA-07.9.1 — semantic self-correction

`MISSION_SELF_CORRECTION=on` is a local opt-in for **new** autonomous-evidence
missions (including shared native sub-missions). Existing grants are not
amended. Requires native execution, at least two task/worker slots, and
remaining decision/time budget. At most one semantic repair may follow a
validated observed stopping assessment with partial/unsatisfied criteria
supported by exact source evidence; unknown evidence, transport failure,
manual evidence epochs, and exhausted/expired grants do not grant repair.
The Host derives a bounded task, passes all findings as data, and reuses the
same branch and exact parent. Only the earlier observed artifact paths (also
within any shared allowlist) can change; the Developer must return all these
files as required artifacts for the new assessment. The original raw
assessment/evidence records are archived atomically with the task reservation.
Original review, deadline and global budget stay intact. A fresh assessment
epoch has up to two format attempts; prior assessment decisions still count.
An interrupted reservation is not replayed. Read-only status:
`/mission@<bot> semantic-repair`. This is not a sandbox or proof of semantics.


### NA-08.8.2 — negotiation recovery

Shared-work negotiation now preserves fixed parser/admission reason codes in the local collaboration database. A verified fresh model response rejected for format or plan admission, or an ignore while an actionable plan capability exists, can trigger at most two new repair turns per original observation. Each turn consumes the existing dialogue budget. Repair uses a fresh isolated conversation, the original bounded observation and a fixed reason, never rejected raw model text. Current owner, generation, deadline, manifest, plan, capabilities and work policy must still match; accepted plans are not replayed. Pending repairs survive restart; claimed/interrupted calls, ambiguous transport failures and identity failures are not retried automatically. Exhausted repair chains are reported as blocked in shared-status; a new independently admitted event can still make progress. This is bounded local recovery, not a general peer timeout/watchdog. Historical failures without a saved observation are not replayed. Use a new shared mission after closing old dialogues to exercise the new behavior.
