# Citraia

### When life gives you Lemonade, put it to work.

#### A local, living AI agent for Lemonade Server - all the zest, none of the cloud.

A local AI assistant for [Lemonade Server](https://lemonade-server.ai/), written in Python. Everything runs on your own machine, including the model: your chats, memories and documents
never leave it. Use it in your browser, or in a terminal.

| Light | Dark |
|---|---|
| ![The chat screen in light mode](screenshots/overview-light.png) | ![The chat screen in dark mode](screenshots/overview-dark.png) |

It is a chat with an assistant that can *do* things. It streams its answers and shows its thinking, calls tools (search the web, read and edit files, draw pictures, use other programs
through MCP), remembers lasting facts about you, answers from your own documents, and runs saved jobs on a schedule. Each of those is a switchable module, and every one of them asks
before it does anything that changes something.

An animated holographic avatar keeps you company while it works: it listens while you type, thinks while the model works, a tool runs or a scheduled job is running, speaks as the reply arrives, and dozes off when nothing is happening. Pick one of six lemons (Citron, Agent Zest, Mr Peel, Inspector Rind, Lemotron and Lemi) or one of three cats (Genie, Jess and Sid), drawn solid or as a wireframe; a solid avatar fades to a wireframe while it sleeps.

![The six lemons, Citron listening, thinking, speaking and asleep, and the three cats](screenshots/avatar.png)

This is the Python edition, the main one, and it started as a learning project: the code is commented to explain the Python ideas as they appear. There is also a [Blazor edition](https://github.com/PCAssistSoftware/Citraia_DotNet) in C#, which follows this one; the older WPF and Avalonia editions in the same repository are archived.

## What you need

- A running **[Lemonade Server](https://lemonade-server.ai/)** (on this computer or on your network) with at least one chat model downloaded. A model that supports tool calling, such as
  `Qwen3-8B-GGUF`, gives the best results
- **Python 3.12 or newer** (if you install with uv, it fetches Python for you)
- **[uv](https://docs.astral.sh/uv/)** or **[pipx](https://pipx.pypa.io/)** for the easiest install (Option 1 below), or **git** (or just a ZIP download) to run from a copy of the source (Option 2)
- Optional, for the modules that use them:
  - an **embedding model** in Lemonade (for example `Qwen3-Embedding-0.6B-GGUF`) for Memory and Knowledge bases
  - a web search service: your own [SearXNG](https://docs.searxng.org/), or an API key for Exa, Context.dev, Tavily or Firecrawl
  - **Node.js**, for MCP servers that start with `npx`

## Get it running

### Option 1: install it as a command (easiest)

[uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/) puts the app in its own private environment, so it cannot clash with anything else on the computer. uv also fetches Python 3.12 or newer if you don't have it.

```bash
uv tool install git+https://github.com/PCAssistSoftware/Citraia
citraia-web                    # or: citraia  for the terminal chat
```

Or with pipx (the same result, but it needs Python 3.12 or newer to be installed already):

```bash
pipx install git+https://github.com/PCAssistSoftware/Citraia
citraia-web                    # or: citraia  for the terminal chat
```

If the command is not found afterwards, run `uv tool update-shell` (or `pipx ensurepath`) and open a new terminal.

Behind an antivirus program that scans secure connections, add `--system-certs` to the uv command.

#### Update it

```bash
uv tool upgrade citraia        # if you installed with uv
pipx upgrade citraia           # if you installed with pipx
```

**Coming from Lemon Rind?** Citraia was called Lemon Rind before version 0.3.0. An installed copy under the old name does not update to the new one: remove it (`uv tool uninstall lemonrind` or `pipx uninstall lemonrind`), then install Citraia as above. Your chats, settings and memories carry over: the old data folder and database are renamed the first time Citraia starts, the old `LEMONRIND_PASSWORD` and `LEMONRIND_DATA_DIR` environment variables still work, and memory packs exported by Lemon Rind can be imported.

#### Remove it

```bash
uv tool uninstall citraia      # if you installed with uv
pipx uninstall citraia         # if you installed with pipx
```

Your chats and settings are kept in the data folder (see below), so neither of these touches them.

### Option 2: run it from a copy of the source

```bash
git clone https://github.com/PCAssistSoftware/Citraia.git
cd Citraia
```

No git? Use the green **Code** button on GitHub, choose **Download ZIP**, unzip it, and open a terminal in that folder.

#### Linux and macOS

```bash
bash citraia.sh      # creates its own environment on the first run, then starts the web app
```

`bash citraia.sh chat` starts the terminal chat instead, and anything else on the line (for example `--port 8090 --no-browser`) goes to the web app.

#### Windows (PowerShell)

```powershell
py -3 -m venv .venv                  # a private environment for this project
.venv\Scripts\Activate.ps1
pip install -e .
citraia-web                        # opens your browser; or: citraia  for the terminal chat
```

### Open it

However you started it, the web app opens in your browser at **http://127.0.0.1:8080**. Press Ctrl+C in the terminal to stop it.

**Is port 8080 already used by another program?** Start it on a different port with `--port`, and open that one instead:

```bash
citraia-web --port 8090          # from a source copy: bash citraia.sh --port 8090
```

If you forget, it stops straight away with a message that the port is in use and suggests another.

### Connect it to Lemonade

Point it at your Lemonade Server in **Settings > Lemonade**, or on the command line:

```bash
citraia-web --base-url http://my-server:13305/v1/
```

The default is `http://localhost:13305/v1/`.

## Using it from another device on your network

By default the web app listens on this computer only, so no other device can reach it. To use it from a phone, a tablet or another computer on your network:

**1. Set a password first.** Without one, anything that can reach the address could read your chats and make the assistant run its tools.

```bash
export CITRAIA_PASSWORD='something long'          # Linux and macOS
```

```powershell
$env:CITRAIA_PASSWORD = "something long"          # Windows PowerShell
```

**2. Start it listening on the network.** Add `--port 8090` if 8080 is taken, and `--no-browser` on a computer with no screen:

```bash
citraia-web --host 0.0.0.0
```

**3. Open it from the other device** using this computer's name or IP address and the port, for example `http://ubuntu:8080` or `http://192.168.1.20:8080`. An IP address is the safer choice for a phone, which often cannot look up computer names. To find this computer's address: `hostname -I` on Linux, `ipconfig` on Windows.

**4. If it still cannot be reached, check the firewall** on the computer running Citraia. On Ubuntu: `sudo ufw allow 8080/tcp` (use your own port). On Windows, allow the app when the firewall asks the first time you start it.

To run it without keeping a terminal open, and to have it start with the computer (Linux), see [Keeping it running in the background](#keeping-it-running-in-the-background-linux).

Every page then asks for the password once, and the header has a Log out button to end the login in that browser. It travels over plain HTTP, so use it on a network you trust, and never make the port reachable from the internet. Without a password, listening on the network prints a warning.

**The microphone needs a secure address.** A browser only lets a page record from the microphone on `https://` or `localhost`, so the dictation button is blocked when you open Citraia from another computer by a plain `http://name:8080` address. The button tells you so. There are four ways round it:

- **Let Citraia serve `https://` itself** (the easiest). Start it with `--https`: `citraia-web --host 0.0.0.0 --https`, or install the service with `citraia-web service install --https` (the installer also asks). The first time, Citraia makes a certificate for this computer's name and network addresses and keeps it in the data folder (`tls`). Then open `https://name:8080` (note the `s`). Because nothing vouches for a certificate Citraia made itself, each browser shows a "not secure" warning the first time: choose **Advanced**, then continue to the page, and the microphone works from then on. Plain `http://` stops working on that port once `--https` is on. If you reach the page by a name or address the certificate does not list, add it with `--https-name NAME` (repeat for several); the certificate is made again when the computer's addresses change.

- **Tell the browser to trust your address** (Chrome and Edge). Open the flags page for your browser:

  - Chrome: `chrome://flags/#unsafely-treat-insecure-origin-as-secure`
  - Edge: `edge://flags/#unsafely-treat-insecure-origin-as-secure`

  Type the address you use to open Citraia into the box, for example `http://server:8080` (the same address and port as in your address bar, with no trailing slash), set the flag to **Enabled** and press **Relaunch**. Do it on each computer and browser you want to dictate from.
- **Forward the port over SSH** and open `http://localhost:8080`: `ssh -L 8080:localhost:8080 user@server`.
- **Serve Citraia over `https://`** through a reverse proxy.

The flag works by telling the browser to treat that one plain-HTTP address as if it were secure, so use it only on your own network or one you trust, never for an address on the internet. Choose **https** only on your own network: the certificate encrypts the traffic (so your password no longer travels in the clear) but cannot prove who the server is.

## Keeping it running in the background (Linux)

A terminal that runs `citraia-web` stays busy for as long as the app runs, and closing it stops the app. On Linux you can let systemd run Citraia for you instead: it starts when the computer starts, starts again if it ever stops with an error, and leaves your terminal free. This also suits scheduled jobs, which only run while Citraia is running.

One command sets it up:

```bash
citraia-web service install
```

It asks whether other devices on your network (a phone, another computer) may use it, then whether to protect it with a password and, if you say yes, asks for the password twice (typed without showing). Saying no to a password on a network service is allowed, but it warns that anyone on the network can then use Citraia. It saves the password in a file only you can read, writes the service, starts it, and lets it run at boot even when nobody is logged in. At the end it prints the address to open. It is a *user* service, so it needs no `sudo` and runs as you, with your own data folder and your own tools (such as `npx` for MCP servers; the folder holding `npx` is added to the service's `PATH` for you).

Options for `install`: `--network` or `--local-only` (skips the question), `--port 8090`, `--data-dir FOLDER` and `--base-url ADDRESS`. Run it again at any time to change a setting: it offers to keep the saved password. Run from a script with nobody to ask, it uses the `CITRAIA_PASSWORD` environment variable (a network service will not install without a password from there or already saved); when you are asked, that variable is ignored.

The other commands:

```bash
citraia-web service status      # running or not
citraia-web service restart     # for example after an upgrade
citraia-web service uninstall   # stop it and remove it (your chats and settings are kept)
```

After an upgrade (`uv tool upgrade citraia`), run `citraia-web service restart` so it runs the new version. To see what it prints, live: `journalctl --user -u citraia -f` (Ctrl+C leaves the view, not the app). The app also keeps its own log in the data folder, in `logs/citraia.log`. If the port is already taken, the service stops with the "port in use" message in that journal and tries again every five seconds, so free the port or install again with another `--port`.

`uninstall` leaves the "run without being logged in" setting on; to turn it off as well, run `loginctl disable-linger "$USER"`.

Windows and macOS have no ready-made recipe yet.

## Command-line options

These work with `citraia-web` (the web app) and `citraia` (the terminal chat). From a source copy on Linux or macOS, put them after `bash citraia.sh`.

| Option | For | Meaning |
|---|---|---|
| `--port PORT` | web | the port to listen on (default `8080`; choose another if something else uses it) |
| `--host ADDRESS` | web | the address to listen on (default `127.0.0.1`, this computer only; `0.0.0.0` shares it on your network) |
| `--password` | web | require a password (better: the `CITRAIA_PASSWORD` environment variable) |
| `--https` | web | serve over `https://` with a certificate Citraia makes for itself (needed for the microphone from other computers) |
| `--https-name NAME` | web | an extra name or address to put in that certificate (repeat for more) |
| `--no-browser` | web | do not open a browser tab on start-up |
| `--base-url URL` | both | the Lemonade API address |
| `--data-dir DIR` | both | where the data folder is |
| `--model`, `--new`, `--verbose` | terminal | the model, a fresh chat, debug logging |

## Features

### Chatting

- Streaming replies with a collapsible **thinking** panel for models that reason (it can open by default if you prefer), Markdown with tables and code, a Copy button, and a Stop button
- **Type while the assistant is working**: press Enter and your message waits in a strip above the box (with a cross to take it back). If the assistant is using tools, it is given your message at its next step and told to adjust; otherwise it is sent as soon as the reply ends
- **Interrupt**: when you have typed (or queued) a message while a reply is running, a lightning-bolt button appears beside Stop. It stops the reply, keeps what was already written (marked as interrupted) and any tool results, and sends your message straight away, telling the model that it arrived while it was still working
- A reply cut off at the **longest reply** limit (Settings > Assistant) gets a **Continue** button that asks the model to carry on from where it stopped
- A tool call cut in half by a reply length limit (a long file being written, say) is not run, and the model is told why, so it can make the call shorter
- A **model picker** grouped by type (Chat, Image, Embedding, Other), read live from Lemonade, with an info button for the model's details, the real launch arguments and whether it **fits in memory**, and a stopwatch while a
  model loads. Pick an image model and what you type is drawn as a picture
- Statistics for each reply (tokens in and out, speed, time to first token, how long the whole reply took) and for the chat (with the active time spent waiting for replies), a **Lemonade server** card showing how busy the server is (processor, graphics and memory), a **context ring** beside the Send button, measured against the context size the model was loaded with (hover for the numbers) whose breakdown uses Lemonade's own tokenizer, and
  progress shown while a long prompt is read, and a **usage screen** (tokens and speed over time, average reply times, per model and per tool, from every request the app has saved)
- Hover over a message for the date and time it was sent, and over a tool call for the time it ran (to the second)
- A round **scroll-to-bottom** button appears over a long chat when you have scrolled up, and takes you back to the newest message
- **Attachments**: a picture for a vision model, or a PDF, Word, Excel, text or Markdown file to talk about
- Each tool call is shown with its real outcome, and the actual error if it failed
- The model always knows the real date and time
- Viewers for exactly what the model is given: the **system prompt**, the **turn context** (what would be added if you pressed Send now) and the **tools sent**. A **log viewer** shows the app's
  log and Lemonade's own server log, with level and text filters, pause and copy
- Light and dark themes, side panels you can resize by dragging, and a layout that works on a phone
- An animated holographic avatar that shows what the assistant is doing: listening while you type or dictate (it follows how loud you are), thinking, speaking as the reply arrives, and asleep when no model is loaded. Choose a lemon (Citron, the default, Agent Zest, Mr Peel, Inspector Rind, Lemotron or Lemi) or a cat (Genie, Jess or Sid), a solid or wireframe look, and whether it sits at the top of the chat list or the stats panel, in Settings > Interface
- **Slash commands** in the message box, answered by the app itself at once (never sent to the model, so they cost nothing and work with no model loaded): `/help`, `/status`, `/models`, `/model <name>`, `/tools`, `/memories`, `/remember <fact>`, `/forget <number>` and `/new`. Typing `/` lists them; start a message with `//` to send one that really begins with a slash
- **Dictation**: a microphone button beside the message box. Press it, speak, press it again, and your words are added to the message box to correct before sending. Switch on **Live dictation** in **Settings > Speech** and the words appear as you speak instead, as a draft that settles into each sentence at every pause (it uses a model Lemonade labels for live transcription: Whisper, or the Moonshine streaming models built for it). The recording goes only to your own Lemonade Server, to a speech-to-text model such as Whisper (the model and language are in **Settings > Speech**). Browsers only allow the microphone on a secure address, so from another computer over plain `http://` see [Using it from another device on your network](#using-it-from-another-device-on-your-network)
- **Read aloud**: a speaker button on every answer reads it aloud with a text-to-speech model on your own Lemonade Server (Kokoro, `kokoro-v1`), and a switch in **Settings > Speech** reads each reply as it arrives, starting with the first sentence while the model is still writing. Code blocks, tables and web addresses are skipped, and dates, money, page ranges, abbreviations and symbols are said the way people say them ("16 December 2026", "3 dollars and 50 cents", "for example"). A pause button holds the voice where it is and carries on from there. The avatar's mouth follows the voice itself, and goes still when it ends. There are twenty-seven American and British English voices to choose from (Heart is the default), a speed setting, a pitch setting (a few semitones up gives a smaller, lighter voice, down a deeper one, at the same speed), a pause between sentences and a longer one after each paragraph, list item or heading, and a **Try this voice** button says a short sample with what is in the form, before you save.
- **Saved prompts**: reusable messages for any chat, chosen from a bookmark button beside the message box (with a search box) or typed as `/name`. The text goes into the message box to check before sending, or is sent at once if you set it so; `{{name}}` and `{{name:default}}` mark what is filled in each time, and what you type after `/name` fills the first one that is needed. Six starters to begin with (summarise, explain, review, reply, proofread, actions), managed in **Settings > Saved prompts**, and exportable as a **prompt pack** (a small JSON file) to import into another copy of Citraia, Python or .NET

### Modules

Every capability beyond the chat is a module you switch on or off in **Settings > Modules**. A module that is off offers the model no tools at all.

| Module | What it does |
|---|---|
| **Utilities** | the current time and a calculator |
| **Plan** | a short checklist (`update_plan`) the assistant writes for a task with several steps and ticks off as it goes, shown live in the Stats panel. Scheduled jobs are held to it: a job that tries to finish with steps still open is sent back to them, and one that still ends with steps open is marked **incomplete** |
| **Web search** | searches the web through SearXNG, Exa, Context.dev, Tavily or Firecrawl: pick one in Settings. API key boxes (here and for Lemonade) show dots, with an eye button to see what you typed |
| **Web reader** | reads one page (the direct reader refuses private network addresses and checks every redirect), or crawls a site when a Firecrawl key is set |
| **File system** | reads and writes files in a workspace folder and any extra folders you allow; writes ask first and show what will change |
| **Coder** | finds, searches, outlines, reads and edits the files of a project folder; edits must match exactly once, are syntax-checked (Python, C#, JSON, TOML, XML; Visual Basic gets a warning) and show a diff before you approve them |
| **Memory** | learns lasting facts about you from your messages and recalls the relevant ones in later chats; ask it to "remember that..." and it saves the fact at once. Reviewable, editable and pinnable in Settings, and exportable as a **memory pack** (a small JSON file) to import into another copy of Citraia, Python or .NET |
| **Knowledge bases** | answers from your own documents: files, folders (subfolders included), web pages, notes and pictures (read by the vision model that is loaded), searched by meaning and attached per chat. A folder can be **checked for changes**: only new and changed files are read again, and deleted ones are dropped. A chat model that is already loaded writes a short **summary** of each document in the background (never loading one for it); summaries are searched with the documents, which helps broad questions, and can be read in Settings. Each one is a single `.kb` file you can download and add on another computer without re-reading the documents; if the other computer uses a different embedding model, one button re-embeds it |
| **MCP servers** | uses tools from other programs through the Model Context Protocol; paste a server's JSON to add it, or add **Lemonade's own tools** (speech to text, picture drawing, its models) with one button. Each new server asks permission before each tool use (Lemonade's own tools skip the question for the ones that only read, such as health and lists; a switch per server turns that on or off). You can also switch off single tools of a server, and edit a server's command, arguments or address in place (its switches are kept). Lemonade's own web search is left out automatically (shown greyed out) while Citraia's own web search is on. To find servers, the screen links to sites that list them (github.com/mcp, mcpservers.org, mcpmarket.com) |
| **Images** | draws pictures with an image model on Lemonade, asking first (with the size to draw); Save and Copy buttons sit under each picture |
| **Scheduler** | runs a saved prompt on a schedule (Daily, Weekly, Monthly or a full cron expression), saving each result as a tagged chat that ends with when the run finished and how long it took. Each job can do without any of the switched-on modules and MCP servers, can use its own search service, and can draw on a knowledge base of reference documents (the passages that match its prompt are added, and it gets a search tool for more), so a research job and a mail summary each get only what they need. A job whose knowledge base is deleted, switched off or unsearchable stops and says why. **Run now** tries a job straight away, the list shows when each running job started, the header says when a job is running (and a different model is only loaded after you confirm), and limits for one run (time, tool rounds, longest reply) are set in Settings. A reply cut off at the limit is continued automatically; a run that is still cut off is marked **cut short** rather than "ok". The app log records each run (when it started, which model, how long the prompt took, every tool and its time, and every two minutes what the run is waiting for), so a slow or stuck run can be explained afterwards. A long run that outgrows the model's context window carries on: the results of older tool calls are shortened in what the model is sent, while the saved chat keeps them whole. For a server that is slow to read a very long conversation again, a size limit in Settings > Scheduler does this earlier (off by default, because each cut makes the server read the conversation again and the model may fetch the same pages twice). A job that keeps making the same tool call is stopped: a call with the same arguments runs at most twice, whether it worked or failed, unless its result has since been shortened, and a model that carries on has just that tool switched off, so it can still save or send its report (if there is nothing else to work with, or it keeps asking anyway, all its tools are switched off and it is told to write its answer from what it has found) |
| **Auto-backup** | zips the whole data folder to another folder every few days, keeping the newest five (off by default) |

### Keeping prompts small

A deliberate design priority, because a local model's context is precious:

- The system prompt holds only stable content, so Lemonade's cache can reuse work from turn to turn
- Per-message extras (the time, recalled memories, matching passages from a knowledge base) go into the outgoing message only and are never stored in the chat
- When a chat nears the context size the model was loaded with, the oldest messages are **summarised** into a running paragraph (the saved chat keeps everything). If Lemonade still refuses a request as too long, the older messages are summarised and it is sent once more
- Memory is capped and filtered by similarity, so old chats do not bloat every new prompt
- Only the newest picture in a chat is sent to the model again
- A long tool result (a big web page, say) is handed over in pieces, and the model reads on with a built-in `read_more` tool, so nothing is lost and no single result fills the context
- A saved file can be handed to a tool by name: the model gives `{{file:report.html}}` as the argument, so a long report is emailed exactly as saved without being written out a second time

### Persona

**Settings > Persona** sets who the assistant is: its name and personality, a standing description of you, and a **Writing style** group: tone, length, emoji use, vocabulary, formatting to avoid (Markdown, headers, tables, lists) and habits to avoid (flattery, em dashes, the "not just X, it's Y" phrasing). Scheduled jobs ignore the writing style. All of it is optional and costs nothing when blank.

### Organising your chats

Folders and tags, rename and move, full-text search across titles, messages, folders and tags (with the matching words highlighted, and opening a result scrolls to the message that matched and marks the words in it), and **find in this chat** (Ctrl+F or the magnifier in the header: marks every match in the open chat, says how many there are and steps through them), automatic tags that say how a chat was used (`image`, `coder`, `mcp`, `scheduled`), and **export to
Markdown** with the thinking, tool use and pictures kept.

### Safe by design

- One portable **data folder** holds the database, settings, pictures, workspace and logs: copy it anywhere and it travels with you
- File tools work inside folders you name, and a path is resolved before it is checked, so `..` and links cannot escape them
- Anything that writes, draws or uses an MCP server asks first; scheduled jobs refuse tools that need permission unless you allow them for that job
- Text fetched from the web is cleaned before the model sees it: invisible and look-alike characters are stripped so a page cannot hide instructions in plain sight
- An optional password protects the web app, with a lockout after repeated wrong guesses and a Log out button in the header
- On Linux, `citraia-web service install` runs it in the background as a service that starts at boot, asking whether to use a password and doing the setup for you

### The terminal chat

`citraia` is the same assistant in a terminal, with the same settings and the same saved chats. `/help` lists every command: `/chats`, `/open`, `/search`, `/rename`, `/folder`, `/tag`, `/export`,
`/models`, `/model`, `/persona`, `/prompt`, `/attach`, `/modules`, `/memories`, `/kb`, `/mcp`, `/jobs` and more.

## A closer look

| | |
|---|---|
| ![A reply with its thinking and a tool call opened up](screenshots/chat-tool-and-thinking.png) | ![Search results with the matching words highlighted](screenshots/search.png) |
| Thinking and tool calls, opened up | Search that highlights what matched |
| ![The usage screen: tokens and speed over time, per model and per tool](screenshots/view-usage.png) | ![Asking permission before a tool runs](screenshots/approval-dialog.png) |
| Usage: tokens and speed over time, per model and per tool | Every tool that changes something asks first |
| ![Find in this chat: every match marked, with a count and arrows](screenshots/find-in-chat.png) | ![A reply being read aloud, with stop and pause buttons](screenshots/read-aloud.png) |
| Find in this chat: Ctrl+F marks every match and steps through them | Reading a reply aloud, with stop and pause |
| ![A drawn picture in a chat, with Save and Copy buttons](screenshots/drawing.png) | ![The scheduled job form with a schedule picker and tick boxes for the tools the job can use and a knowledge base choice](screenshots/job-form.png) |
| Drawing from an image model | A scheduled job, with its schedule, next run times, the tools it can use and its knowledge base |

Every screen, including all sixteen Settings sections, the phone layout and the login page, is in the [gallery](screenshots/README.md).

## Settings and your data

Almost everything is in the **Settings** dialog (the gear in the header), laid out in sections: Lemonade, Assistant, Persona, Interface, Storage, Web search, File system access, Image generation,
Speech, Memory, Auto-backup, Modules, Knowledge bases, MCP servers and Scheduler. They are saved in `settings.json` in the data folder, which you can also edit by hand. The top of the dialog shows which version of Citraia is running (`citraia --version` prints it too).

The data folder is `data/` in the project folder when you run from a checkout. An installed copy (Option 1) has no project folder, so it uses a fixed place for your user instead: `%LOCALAPPDATA%\Citraia` on Windows, `~/Library/Application Support/Citraia` on macOS and `~/.local/share/citraia` on Linux. To use another place, pass `--data-dir`, set `CITRAIA_DATA_DIR`, or choose it in Settings > Storage. The app's own log is `logs/citraia.log` inside the data folder. The other start-up options are listed under Command-line options above.

## What it is built with

Python, with [NiceGUI](https://nicegui.io/) for the web interface, the official `openai` SDK to talk to Lemonade, the official `mcp` SDK for MCP, `pydantic` for settings and data, SQLite for storage,
`APScheduler` for schedules and `Rich` for the terminal. There is no AI agent framework: the tool loop is about 150 lines you can read in `src/citraia/chats/conversation.py`. The full list
of libraries is in `pyproject.toml`.

## Status and known limits

- The code has an automated test suite (it needs no server) and is checked with `ruff`, `mypy`, `bandit` and `pip-audit`; `scripts/audit.ps1` runs every check in one go on Windows
- The SearXNG, Tavily and Firecrawl search services have been tried against the real services
- The launcher script `citraia.sh` has been run on Linux and under Git Bash on Windows; macOS is not yet tested
- The database is the Python edition's own design: its data folder is not interchangeable with the .NET editions'

See [`CHANGELOG.md`](CHANGELOG.md) for what changed in each version.

## Develop it

Using VS Code? The folder includes a `.vscode` setup (run and debug, the Testing panel, Ruff and mypy).

```bash
pip install -e ".[dev]"       # the app plus the developer tools (newest versions that fit pyproject.toml)
uv sync --extra dev           # or: exactly the versions in uv.lock (pip install uv first)
pytest                        # run the tests
pytest --cov=citraia        # and see which lines they never run
ruff check . && ruff format . # lint and format
mypy src tests                # check the type hints
bandit -q -c pyproject.toml -r src   # security scan of the code
python scripts/audit_dependencies.py # known vulnerabilities in the installed libraries
python scripts/live_check.py  # check against your own Lemonade Server (loads nothing unless you add --load)
powershell -ExecutionPolicy Bypass -File scripts\audit.ps1   # Windows: every check above in one go, results in audit-results/ and a zip
uv lock --upgrade             # refresh uv.lock on purpose, then run the tests again
```

`uv.lock` records the exact version of every library (about 100, including the ones the app's own libraries need) that the tests passed with, so an install later or on another machine gets the same set.
It is optional: `pip install -e .` still works from `pyproject.toml` alone. (If uv reports a certificate error behind antivirus HTTPS scanning, add `--system-certs`.)

## AI-assisted development

Not vibe coded, but vibe assisted. AI helped with ideas, inspiration, and pointers, but code was reviewed, understood, tested, and validated by a human.

## Licence

MIT: see [`LICENSE`](LICENSE). The libraries it uses are all under permissive licences too.
