# Changelog

What changed in each version of the Python edition, newest first. Each entry is dated, and a change is added here when it is pushed.

## 0.3.57 - 17-12-2026

### Added

- **Places to find MCP servers.** Settings > MCP servers now links to three sites that list them (github.com/mcp, mcpservers.org and mcpmarket.com), with a reminder to add only servers you trust.

## 0.3.56 - 17-12-2026

### Added

- **An Interrupt button.** While a reply is running and you have typed or queued a message, a lightning-bolt button appears beside Stop. It stops the reply, keeps what was already written (marked "[Interrupted]") along with any finished tool results, and sends your message straight away. The model is told the message arrived while it was still working, so it can adjust rather than start again. Stop behaves as before.

## 0.3.55 - 17-12-2026

### Fixed

- **A daily job could run twice on the night the clocks go back.** A job set for a time in the repeated hour (between 01:00 and 01:59 in the UK) ran once before the change and again after it. A job with fixed hours now runs once; a job for every hour or every few minutes still runs through both hours.
- **A badly formed web address could give a crash instead of a reason.** When the address the assistant asked for, or the address a page redirected to, was not valid (an unfinished bracket, a port number that is too big), the web reader raised an internal error. It now says that the address is not valid.
- **Read aloud could read out parts of a link or a list number.** While a reply was still arriving, a link whose words contain a full stop could be cut in half, so its address was treated as ordinary text; and a numbered item starting with a web address could have its number read on its own.

### Added

- **A live check against a real Lemonade Server:** `python scripts/live_check.py` asks your server for the things the app relies on (replies, tool calls, token counts, embeddings, speech both ways, live transcription, the server's own tools and log) and says what passed and what was skipped. It loads no model unless you ask with `--load`, and never replaces one that is loaded. Useful after a Lemonade update.
- **Property-based tests** (the Hypothesis library, a developer tool): rules that must hold for any input, tried with made-up inputs on every test run. They found the three faults above.

## 0.3.54 - 16-12-2026

### Fixed

- **The message box was squeezed to a narrow strip on a phone.** The saved prompts and microphone buttons beside it left the box about a third of its width, so the hint wrapped over three lines and was cut off. On a narrow screen the box now takes the whole width and the buttons (saved prompts, microphone, attach, send and the context ring) sit in a row under it. Wider screens are unchanged.

## 0.3.53 - 16-12-2026

### Added

- **Built-in `https://`.** `citraia-web --https` makes a certificate for this computer (its name and network addresses, plus any `--https-name`) the first time, keeps it in the data folder, and serves the page over `https://`. That lets the browser use the microphone from another computer. Each browser shows a one-off "not secure" warning, because nothing vouches for a certificate Citraia made itself; choose Advanced and continue. The certificate is made again when the computer's addresses change or it is close to expiring. `citraia-web service install` asks about it (or takes `--https` / `--no-https`). This also keeps the login password from travelling in the clear. New dependency: `cryptography`.

## 0.3.52 - 16-12-2026

### Added

- **Find in this chat.** Press Ctrl+F (or click the magnifier in the header) to open a small find bar over the messages. It marks every match in the open chat, says how many there are ("3 of 12"), and steps through them with Enter and Shift+Enter or the arrow buttons; Esc closes it. Only the messages are searched, not the side lists, so it replaces the browser's own find on this page.

## 0.3.51 - 16-12-2026

### Added

- **Opening a search result jumps to the message that matched.** Click a chat in the search results and the chat opens scrolled to the message the search found, which glows for a moment, with the words you typed marked inside it. Opening a chat any other way works as before.

## 0.3.50 - 16-12-2026

### Fixed

- **The app's name is now said properly everywhere.** The respelling added in 0.3.49 was only applied to answers read aloud; the sample said by Try this voice still said "sit-ree-ah". It is now applied where the text reaches the voice, so every way of speaking gets it.

## 0.3.49 - 16-12-2026

### Fixed

- **The voice now says the app's name properly.** Reading aloud said "Citraia" as "sit-ree-ah"; it is now said "sit-ray-uh", in answers and in Try this voice.

## 0.3.48 - 16-12-2026

### Added

- **The avatar listens while you dictate.** While the microphone is on, the avatar listens for as long as you speak, and its look follows how loud you are (it perks up as you talk and settles in the pauses). It does not use the loudness while the avatar is thinking or speaking, so the mouth is never confused. A moment after the microphone goes off it goes back to idle.
- **Pause and resume reading.** While an answer is being read aloud, a pause button appears beside the stop button. It holds the voice where it is (the avatar's mouth goes still) and the same button, now a play button, carries on.
- **Pauses in the voice.** Settings > Speech has two new boxes: a pause between sentences (none by default) and a longer pause after a paragraph, list item or heading (0.3 seconds by default). Try this voice now says two lines so you can hear the pause after the first.
- **More voices.** All the American and British English voices Kokoro has are now offered: twenty-seven in all. Heart is the new default voice, with Bella a close second; the voice you saved before is kept.

### Changed

- **Answers are read the way they are said.** Dates (`16/12/2026`, `2026-12-16`, `16 Dec. 2026`) come out in full, money (`$1,234.56`, `£5`, `$2.5 million`) is said with its unit, page ranges (`pp. 12-15`) as pages 12 to 15, and `e.g.`, `i.e.`, `etc.`, `vs.`, `approx.` and chapter and figure numbers are spelled out. Version numbers are said with their points (`0.3.48`), `&` is "and", `C#`, `C++` and `.NET` are said as people say them, underscores become spaces, and a spaced dash becomes a short pause. Reading text aloud that has none of these sounds the same as before.

## 0.3.47 - 16-12-2026

### Added

- **Try this voice.** Settings > Speech has a new button beside the voice choices. It says a short sentence with the voice, speed, pitch and model currently in the form, so you can compare voices before you save anything.
- **Voice pitch.** A new pitch setting, in semitones (12 is an octave, 0 is the voice as it is), makes the voice higher or lower without changing how fast it speaks. A few semitones up gives a smaller, lighter voice; down gives a deeper one. It applies to answers read aloud and to Try this voice.

## 0.3.46 - 16-12-2026

### Added

- **Read aloud.** Every answer now has a speaker button beside the copy button. Press it and the answer is spoken by a text-to-speech model on your own Lemonade Server (Kokoro, `kokoro-v1`); press it again to stop. Code blocks, tables, web addresses, pictures and the Markdown marks are left out, so what you hear is the prose. The sound is made sentence by sentence, so the voice starts within a second or so, even on a long answer.
- **Read every reply aloud.** A new switch in Settings > Speech reads each reply as it arrives: the first sentence is spoken while the model is still writing the rest. It is off by default.
- **The avatar's mouth follows the voice.** While an answer is read aloud, the avatar's mouth is driven by the loudness of the sound itself instead of by the text, and it goes back to rest when the voice ends. A reply that is not read aloud behaves as before.
- **Voice settings.** Settings > Speech gains the text-to-speech model (left blank, the app uses `kokoro-v1` or the first one Lemonade has), a choice of thirteen voices (British and American, women and men; the default is Emma), and the speaking speed. The Speech switch under Settings > Modules covers both dictation and reading aloud.
- Nothing is sent anywhere except your own Lemonade Server, and the first reading after Lemonade starts is a little slower while it loads the voice model into its own slot (the chat model is left alone). The browser only makes sound after you have used the page once, so a reply read aloud before your first click or key press shows a notice instead.

## 0.3.45 - 15-12-2026

### Fixed

- **Settings > Modules no longer lists every MCP tool.** The MCP servers line used to run on with the name of every tool from every connected server. It now just says what the module does; each server's tools are in the MCP servers section.

## 0.3.44 - 15-12-2026

### Changed

- **A better default speech model.** With the speech-to-text and live dictation models left blank, dictation (live or not) now picks Whisper-Small when Lemonade has it, which runs on the graphics chip and keeps the punctuation, then Moonshine-Small-Streaming (quicker, but runs on the processor and drops some commas and full stops), then Whisper-Base. Choose a model in Settings > Speech to override.

## 0.3.43 - 15-12-2026

### Added

- **Live dictation.** Settings > Speech has a new switch, **Live dictation**. With it on, the microphone button streams what you say to your Lemonade Server as you speak, and the words appear in the message box about a second behind you: a draft of the sentence that firms up at each pause, added after anything you had already typed. Press the button again to stop; the last words are finished at once. It works with the models Lemonade labels for live transcription (Whisper, and the Moonshine streaming models, which are built for it), chosen in **Live dictation model** or, left blank, the best one Lemonade has downloaded. Off, dictation works as before: the words arrive in one go after you press stop.
- The browser talks to Citraia, which passes the stream on, so the Lemonade key stays on the server and a tunnel to Citraia is enough. The live stream follows the same sign-in as the pages, and only accepts a page served by Citraia itself.
- Live transcription does not load a model by itself the way an uploaded recording does, so Citraia loads the live model first if it is not already in memory (into the speech slot, leaving the chat model alone). The first live dictation after that can be slow.

## 0.3.42 - 15-12-2026

### Added

- **Dictation.** A microphone button beside the message box: press it, speak, press it again, and what you said is added to the message box, where you can correct it before sending (anything already typed stays, and the words follow it). The browser records, the app passes the recording to a speech-to-text model on your own Lemonade Server (Whisper, for example), and the words come back; nothing is sent anywhere else. While you speak the button shows a red stop square, and while the words are being worked out it shows a spinner. A recording can be up to ten minutes long.
- **A Speech section in Settings** to choose the speech-to-text model (left blank, the app uses a Whisper model Lemonade has downloaded, smallest good one first) and an optional language such as `en`, which makes the model quicker and surer on short phrases. A **Speech** switch under Settings > Modules hides the button. If Lemonade has no speech-to-text model downloaded, the button says so.
- **Plain explanations when the microphone is blocked.** Browsers only allow the microphone on `https://` or `localhost`, so opening Citraia by a plain `http://server:8080` address from another computer is blocked by the browser itself. The button now says so and names the ways round it (an SSH tunnel, HTTPS, or the browser flag `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, or `edge://flags/#unsafely-treat-insecure-origin-as-secure` in Edge, with your Citraia address added), and the README has the steps and a reminder to use the flag only on a network you trust. A refused permission, a missing microphone and a too-short recording each get their own message.

## 0.3.41 - 15-12-2026

### Added

- **A new habit to avoid in the writing style.** Settings > Persona > Writing style has a switch, **No "not just X, it's Y"**, that asks the assistant not to use that construction (or "not only X but Y") and to state the point directly. Off adds nothing to the prompt, and scheduled jobs ignore it like the rest of the style.

## 0.3.40 - 15-12-2026

### Added

- **How long a reply took.** Under each new reply the statistics line now ends with "took 3 min 12 s": the whole exchange, from sending your message to the answer being saved, tools and searches included. The Stats panel has a **Reply time** tile for the last reply and an **Active time** tile for the chat (the replies added together, so hours spent away from the chat do not count). The usage screen shows an **Average reply time** tile and an **Avg reply time** column for each model. Replies saved before this version show nothing, and are left out of the averages.

## 0.3.39 - 15-12-2026

### Added

- **Saved prompts.** Keep messages you use again and again and drop them into any chat. Choose one from the bookmark button beside the message box (it has a search box), or type `/` and its name: your prompts are listed after the built-in commands. The text goes into the message box so you can check it before sending; a prompt can instead be set to send at once, which it only does when the box is empty. Write `{{name}}` where something has to be filled in (a small form asks for it) and `{{name:default}}` where it is optional; whatever you type after `/name` fills the first one that is needed. They are global, not tied to a persona, and scheduled jobs do not use them.
- **A Saved prompts section in Settings** to add, edit and delete them, with six starters to begin with (`/summarise`, `/explain`, `/review`, `/reply`, `/proofread`, `/actions`). A deleted starter stays deleted, and "Add starter prompts" brings back any that are missing. A name cannot be one of the app's own commands.
- **Prompt packs.** Export every prompt, or just one, as a small JSON file and import it into another copy of Citraia, Python or .NET. A name that is already used is skipped, never overwritten.
- `/help` lists your saved prompts as well as the built-in commands.

## 0.3.38 - 15-12-2026

### Added

- **A scheduled job can draw on a knowledge base.** Pick one on the job form and the run is given the passages that best match its prompt, as a chat with that knowledge base attached would be, and a search tool to look for more as it goes (a job's prompt is a task rather than a question, so one search made from it may not find what a later step needs). Use it for reference documents: a list of shows to watch, a style guide, a price list. The run's chat shows the knowledge base as attached. A job with no knowledge base is unchanged.
- **A job stops with the reason when its knowledge base cannot be used**: it was deleted, the Knowledge bases module is switched off, it was built with a different embedding model than the one in use, or it has no sources ready yet. Carrying on without the documents would give a report that looks fine and is not.

## 0.3.37 - 14-12-2026

### Added

- **Each scheduled job can have its own tools.** The job form lists the modules and MCP servers that are switched on, all ticked; untick what a job does not need and the model is not offered it (and, for Memory, your saved memories stay out of the job). A job can only narrow what is switched on. A server or module added later is ticked for existing jobs.
- **Each scheduled job can have its own search service**, for example a paid service for a research job while everything else uses your own SearXNG. It is used for both searching and reading pages, and "As set in Settings" keeps the old behaviour.

### Fixed

- The context ring, its breakdown and the automatic summarising of old messages now measure against the context size the model was actually loaded with. Before, they used the largest size the model supports, so for a model loaded with less the percentage read too low and summarising started too late.

## 0.3.36 - 14-12-2026

### Changed

- **The longest reply now defaults to 65,536 tokens** (was 32,768), for chats and for scheduled jobs. A model that thinks a lot and then writes a long report ran into the old limit. A limit already saved in your settings is kept: change it in Settings > Assistant and Settings > Scheduler.

## 0.3.35 - 14-12-2026

### Fixed

- A tool call cut in half by the reply length limit (a long report being written to a file, for example) now tells the model that the limit was reached, with its size, so it can make the call shorter. Before, it was only told that the arguments were not valid JSON, and tended to send the same long call again.

## 0.3.34 - 14-12-2026

### Changed

- The Settings window is a little taller, so the Web search section fits without scrolling on most screens.

## 0.3.33 - 14-12-2026

### Added

- **Context.dev as a search and page-reading service.** Pick it under Settings > Web search and add your API key. Each result comes with the passages that match the search, `site:` and the time range are passed to the service, and `read_webpage` reads pages through it, including pages that need JavaScript.

## 0.3.32 - 14-12-2026

### Added

- **Exa as a search service.** Pick it under Settings > Web search and add your Exa API key. Each result comes with the page's published date and the passages that match the search, and `site:` in a query is passed to Exa as a list of sites. Pages are still read directly.

### Removed

- **Jina is no longer offered.** A setup that used it changes to SearXNG, and the stored Jina key is dropped the next time settings are saved.

## 0.3.31 - 14-12-2026

### Fixed

- **A finished job could be reported as possibly incomplete.** A model that closed its plan with a shorter list, keeping the step numbers of the longer one, had the update refused, so the steps still looked open. Spare numbers are now ignored when every step sent is ticked.
- **A plan update was refused when the model counted from 0.** The whole update was lost and had to be sent again. The 0 is now ignored, the rest is accepted, and the model is told that steps are numbered from 1.

## 0.3.30 - 13-12-2026

### Fixed

- **A scheduled job could repeat a failing call until it ran out of steps.** The guard against repeated calls only counted calls that worked, so a page that answered with an error every time was asked for again and again. A failed call now counts too: it can be tried once more, is then refused, and a model that keeps asking has that tool switched off.
- **The hint after a timeout inside Lemonade pointed at the wrong setting.** When Lemonade itself gives up waiting for a model, the run now names Lemonade's `global_timeout` setting instead of this app's request timeout.

## 0.3.29 - 13-12-2026

### Added

- **A saved file can be handed to a tool by name.** To email a report it had just saved, the model had to write the whole report out again, which took as long as writing it the first time and could change it on the way. It can now give `{{file:report.html}}` as the argument, and the file's text is put there just before the tool runs. It reads only from the folders the File system module allows, the reference must be the whole argument, and the tool is not run if the file cannot be read.

## 0.3.28 - 13-12-2026

### Changed

- **Old tool results are only shortened when they have to be.** Shortening them once a run passed 80,000 tokens cost more than it saved: with some models every cut made the server read the whole conversation again, and the model lost pages it still needed and fetched them again. Now a run is left whole unless the server refuses a request as too long for the model's context window, and then the older results are cut and the request is sent again. The box in Settings > Scheduler is now "Shorten old tool results early, above (tokens)" and starts at 0 (off); a value saved by an earlier version is not carried over.

### Fixed

- **A page the model no longer had could not be read again.** A shortened result told the model to run the tool again, but a third identical call was refused as a repeat. A result that has been shortened no longer counts, up to five runs of the same call.

## 0.3.27 - 13-12-2026

### Changed

- **A job stuck repeating one tool keeps its other tools.** When a model kept making the same call in a scheduled run, every tool was switched off, so it could not even save or email the report it had gathered. Now only the tool being repeated is switched off and the model is told to carry on with the rest. All tools still go if there is nothing else to work with, or if it keeps asking for the one that was taken away.

## 0.3.26 - 12-12-2026

### Changed

- **Long scheduled runs shorten old tool results less often.** When a run passed the size limit, the older results were cut just enough to get back under it, so a few rounds later the limit was passed again and another cut followed. Every cut makes the model server read the whole conversation again, and in one long run that added up to about a quarter of the time. Now each cut goes down to about half of the limit (keeping fewer of the newest rounds whole if that is what it takes, but always the latest one), so the next cut is many rounds away. The saved chat still keeps every result whole.

## 0.3.25 - 12-12-2026

### Added

- **A scroll-to-bottom button.** When you scroll up in a long chat, a round button with a down arrow appears over the bottom of the chat; one click takes you back to the newest message, and it goes away again once you are there.

### Fixed

- **Every tool call showed the same time on hover.** The whole reply shared one time, so a tool that ran an hour into a job showed the time the reply began. Each tool call now shows when it ran, to the second, and a reply's messages keep the time each one happened instead of the moment the whole run was saved. Chats saved before this keep the times they were saved with.

## 0.3.24 - 12-12-2026

### Added

- **A running job says when it started.** The Scheduler list now reads "Running now, started Sat 12 Dec 16:44", so you can tell one run from another.

### Fixed

- **Opening a running job's chat restamped its first message.** The prompt showed the moment you opened the chat instead of when the run began, so the time moved each time you looked. It now shows the time the run started.

## 0.3.23 - 12-12-2026

### Fixed

- **A job's finished report was thrown away when its tools had been switched off.** A job is held to its own plan, so a model that stopped with plan steps still open was sent a reminder to carry on and call the plan tool. When the tools had just been switched off (after repeated calls, or on the last tool round) it could not, so it asked for a tool anyway, the run ended with no answer, and the report it had just written was lost. No plan reminder is sent in a round where the tools are withheld, so the report is kept.

## 0.3.22 - 12-12-2026

### Added

- **A scheduled job can no longer loop on the same tool call.** One model, in a real run, asked for the same two web searches over and over, got the same results each time, and carried on until it used all 100 tool rounds without ever writing its report. Now a job may make the same call (same tool, same arguments) twice; a third time is not run, and the model is told it already has that result and should use it or try something different. A call that failed does not count, so trying again after an error is always allowed, and each new message starts the count again. If a model keeps going after that (three rounds in a row of nothing but repeats), its tools are switched off and it is told to write its answer from what it has found. Ordinary chats are not affected: only scheduled jobs are stopped from repeating.
- **The last tool round now says why the tools are gone.** On the final allowed round the model is sent no tools, but a model that was stuck simply asked for them again. It is now told it has used all its tool steps and to write its final answer from what it found. This applies to chats as well as jobs.

### Fixed

- **A job whose model never stopped asking for tools said "The model produced no answer."** The run's note now says the model kept calling tools and never wrote an answer.

## 0.3.21 - 11-12-2026

### Added

- **Long scheduled runs shorten old tool results.** A research job that reads many pages sent the whole conversation back to the model every round, including every page read so far. In one real run it reached 230,000 tokens, and when the server could not reuse its saved copy of the earlier part, reading it again took 12 minutes before the model wrote a word, which used up most of the time limit. Once a run's conversation passes a size limit, the results of its older tool rounds are now cut down to their first part in what the model is sent, in one batch (a little every round would make the server re-read each time). The three newest rounds stay whole, the model's own words and its plan are kept, and the saved chat still holds every result in full. The model is told this will happen and to write down names, dates, numbers and links as it goes, and to run a tool again if it needs a result that was shortened.
- **A new box in Settings > Scheduler: "Shorten old tool results above (tokens)".** The default is 80,000. 0 turns it off, and a value under 20,000 counts as 20,000.
- **The log says when it happens:** "the conversation had grown to about N tokens, so M older tool results were shortened (now about K tokens)".

## 0.3.20 - 11-12-2026

### Fixed

- **The plan tool says how long a plan may be.** The checklist tool refuses more than 12 steps, but its text to the model never mentioned the limit, so a model that wrote a 19-step plan was turned away and had to send it again. The tool's description now says at most 12 steps and to join small steps together.

## 0.3.19 - 11-12-2026

### Added

- **Edit an MCP server.** Each server in Settings now has an edit button (a pencil) next to reconnect and remove. It opens the server as the same JSON that adds one, so you can change the command, the arguments, the variables, or the address and headers, then Save. The server reconnects with the new settings. Whether it is on, the question before its tools, the read-only switch and the tools you switched off are all kept, so a change such as adding `--browser chromium` no longer means removing the server and setting it up again.

### Tests

- A scheduled job that fails (a server error, an empty answer, a tool that errors, a tool that never answers and runs into the time limit) is followed by another job started straight after, which runs normally and leaves nothing marked as running. A job started while another is still failing waits its turn and then runs.

## 0.3.18 - 11-12-2026

### Fixed

- **A page address wrapped in `r.jina.ai/` is unwrapped.** A model that knows Jina's reader sometimes asks `read_webpage` for `https://r.jina.ai/https://example.com/page` even when another service is set up. Tavily answered "Invalid URL format" (so the failure looked like a Tavily problem), and the direct fetch would have read Jina's page instead of the real one. The page reader now takes the prefix off and reads the real address with the service you chose.

## 0.3.17 - 11-12-2026

### Added

- **The log now shows what a scheduled run is doing.** A job runs unwatched, and Lemonade's own log says nothing while a model works on one long request, so a run that took far too long could not be explained afterwards. `logs/citraia.log` now has a line when a run starts (with its model and time limit), when the model has read its prompt (in quarters), when it answers (tokens, speed, how it ended), each tool when it starts and when it ends (with how long it took), and when the run ends. Every two minutes while a run is going it also says what it is waiting for ("the model" or "tool read_webpage") and for how long, so a run that is stuck on one tool can be told apart from a model that is thinking for a long time.

## 0.3.16 - 11-12-2026

### Fixed

- **The avatar slept through scheduled jobs.** It reacted only to chats you send from the page: key presses, replies and tool steps. A scheduled job works away in the background without any of those, so an avatar that had dozed off stayed asleep for the whole run (and one that was awake fell asleep in the middle of a long one). Now it wakes when a job starts, thinks while the job runs (even while the job is still loading its model), counts the job as activity so it does not doze off, and goes back to idle when the job ends. A reply you are writing on the page still takes priority.

## 0.3.15 - 06-12-2026

### Changed

- **`citraia-web service install` now asks whether you want a password.** It used to take the password from the `CITRAIA_PASSWORD` variable whenever that was set, which meant a variable left over in your shell decided for you without a word. Now, with you at the keyboard, it asks "Protect it with a password?" and, if yes, asks for the password twice; if one is already saved it first offers to keep it. Answering no is allowed, and on a network service it warns that anyone on the network can then use Citraia. The variable is used only when nobody can be asked (a script), and a network service will not install then without a password from the variable or already saved.

## 0.3.14 - 06-12-2026

### Added

- **`citraia-web service install` runs Citraia in the background on Linux.** One command asks whether other devices on your network may use it, asks for a password twice (typed without showing; a network service needs one), saves it in a file only you can read, writes the systemd user service, starts it, and lets it run at boot even when nobody is logged in. It adds the folder that holds `npx` to the service's `PATH`, so MCP servers still start, and prints the address to open. Options: `--network` or `--local-only`, `--port`, `--data-dir` and `--base-url`. Run it again to change a setting (Enter keeps the saved password). `citraia-web service status`, `restart` and `uninstall` do the rest; `uninstall` removes the service and its two files and keeps your chats and settings. Until now the same steps had to be typed by hand from the README.

## 0.3.13 - 06-12-2026

### Added

- **A Log out button.** When a password protects the web app, the header has a Log out button at the right end. Until now the browser remembered a successful login for good and nothing inside the app could end it. Pressing the button forgets the login in that browser and goes to the password page, so the next visit asks again. It is useful on a shared computer or phone. The button is not shown when no password is set.

## 0.3.12 - 04-12-2026

### Fixed

- **Every page showed an error after upgrading to 0.3.11 on a fresh install.** A command install (`uv tool install` or `uv tool upgrade`) picks the newest version of every library, and OpenTelemetry 1.46.0, released this week, changed a function that FastAPI (the web framework under the app) still calls the old way. The app started, but each page answered with an error (a 500, "get_logger() takes 1 positional argument") and the server log filled with tracebacks. The libraries now require an OpenTelemetry version below 1.46 until FastAPI catches up. A new test makes one real request through the web framework, so a break like this shows up in the test run.

## 0.3.11 - 04-12-2026

### Added

- **A button to show or hide an API key.** The key boxes in Settings > Lemonade and Settings > Web search (Jina, Tavily and Firecrawl) still show dots, but now have an eye button at the right end: press it to see what you typed, and again to hide it. It is there so you can check a pasted key without retyping it.

## 0.3.10 - 02-12-2026

### Changed

- **Lemonade's web search is left out while Citraia's own web search is on.** Lemonade's tool set includes a web search (`lemonade_web_search`) that does the same job as Citraia's own, and the model could pick it over the one you set up. While the Web search module is on, that one tool is no longer offered, and in Settings > MCP servers > Choose tools it is shown switched off and greyed out with a note saying why. Turn the Web search module off and it is offered again (if you have not switched it off yourself).

## 0.3.9 - 02-12-2026

### Fixed

- **The MCP servers screen no longer shows "Connecting..." for good.** The screen redrew only when it happened to catch a server in the middle of connecting, on one of its once-a-second checks. A server on the same computer (Lemonade's own tools, for one) connects in a fraction of a second, so it was often finished between two checks and the spinner stayed until the page was reloaded, and the reconnect button seemed to do nothing. The screen now compares what it last drew with what the servers are doing, and redraws whenever they differ. The "Choose tools" count also follows the switches at once.

## 0.3.8 - 02-12-2026

### Added

- **Read-only tools run without a question.** An MCP server describes each of its tools, including whether it only reads (the health check, lists of models, the system information, web search) or changes something (loading, deleting or downloading a model, installing a backend). A new switch under each server in Settings > MCP servers, "...but not for tools it marks as read-only", skips the permission question for the read-only ones and still asks for the rest. It is on for Lemonade's own tools, whose set grew from 6 to 19 tools in Lemonade 2026.49 (model management, backends, audio, documentation), so looking something up no longer interrupts you while deleting a model still does. It is off for every other server, and for Lemonade's tools if you added them earlier (switch it on there). In the terminal: `/mcp readonly NAME on|off`.
- **Choose which of a server's tools the assistant can use.** Under each connected server in Settings > MCP servers, "Choose tools" lists its tools with a switch each. A tool switched off is never offered to the model, so you can keep Lemonade's tools and turn off just its web search when Citraia's own web search is on, or leave out the model-deleting tools altogether. The choice is remembered by the tool's name, also while the server is not connected. In the terminal: `/mcp tool NAME TOOL on|off`, and `/mcp` marks switched-off tools.

## 0.3.7 - 02-12-2026

### Fixed

- **The avatar now works with NiceGUI 4.** An installed copy (`uv tool` or `pipx`) takes the newest NiceGUI, which is now version 4, and that version renamed the ids it gives page elements (`c12` became `ng-12`). The app found the avatar by that id, so every message to it (typing, thinking, speaking, sleeping) was silently lost and the avatar sat there looking awake. It is now found by its class, which works with both. The Lemonade log viewer had the same flaw (it no longer scrolled to the newest line) and is fixed the same way.

### Changed

- **NiceGUI is held below version 4 for now.** A fresh install or an upgrade now takes the newest NiceGUI 3, the version Citraia is tested with. NiceGUI 4 changes several things the app relies on (element ids, dialog behaviour) and three of the app's dialog tests fail on it, so it will be moved to separately.

## 0.3.6 - 02-12-2026

### Fixed

- **The avatar no longer stays awake when the page missed the message to sleep.** The page was told to fall asleep once, when it happened. A browser that dropped that one message (a tab in the background for a while, on another computer over the network) kept showing an awake avatar although the app had put it to sleep. The page is now reminded of the current state every 15 seconds, so a missed message is put right within moments. And when the app stops and the page shows "Citraia has stopped", the avatar on it now goes to sleep too.

## 0.3.5 - 02-12-2026

### Added

- **The log records when the avatar sleeps and wakes.** `logs/citraia.log` gets a line each time the avatar falls asleep or wakes (with how long the app had been quiet) and each time a page opens, so a long absence can be checked afterwards.

## 0.3.4 - 02-12-2026

### Added

- **The version number is shown in Settings.** The top of the Settings dialog says which version of Citraia you are running ("Citraia 0.3.4"), which helps when checking that an update has taken effect. `citraia --version` already printed the same number.

## 0.3.3 - 02-12-2026

### Fixed

- **The avatar now goes to sleep after a long absence, even if the page was reloaded.** The avatar falls asleep after five minutes with nothing happening, but that countdown belonged to each page. If the page lost its connection (the computer slept overnight, the network dropped) it reloaded as a brand-new page with a fresh countdown, so it looked wide awake the next morning. The countdown is now kept for the whole app and counted in real time, so a page that comes back after a night away starts asleep, and typing in one tab keeps every tab awake.

## 0.3.2 - 02-12-2026

### Changed

- **The name is now shown as a logo.** The lemon with a face, and the name with its "ai" in yellow (as on the website), appear in the middle of the web app's header while no chat has a name yet (at start-up and on a new chat; a saved chat shows its own title there, as before), on the login page and in the "Citraia has stopped" notice. The browser tab's icon is the same lemon instead of the plain lemon emoji. The yellow is a deeper gold on the light theme and the bright yellow on the dark one.

## 0.3.1 - 01-12-2026

### Added

- **Lemon avatars.** Six holographic lemons join the cats: Citron (the new default), Agent Zest, Mr Peel, Inspector Rind, Lemotron and Lemi, each with its own outfit and habits. Choose one in Settings > Interface; the cats (Genie, Jess and Sid) are still there.
- **A solid look.** Avatars are now drawn solid, with a soft fill, and fade to a wireframe while they sleep (and back when they wake). A Look setting in Settings > Interface keeps the wireframe all the time instead.

### Changed

- The cats were redrawn with the same solid look and sleep fade. A setup that already chose a cat keeps it; pick Citron in Settings > Interface to switch.

## 0.3.0 - 01-12-2026

### Changed

- **New name: Citraia** (it was called Lemon Rind). The commands are now `citraia-web` and `citraia`, the package is `citraia`, and the repository is PCAssistSoftware/Citraia. The new tagline: "When life gives you Lemonade, put it to work."
- **Existing setups carry on.** The first time Citraia starts, it renames an old `lemonrind.db` (with its side files) to `citraia.db`, and an installed copy takes over the old per-user data folder (`%LOCALAPPDATA%\LemonRind` and the like). The old `LEMONRIND_PASSWORD` and `LEMONRIND_DATA_DIR` environment variables are still read when the new `CITRAIA_` ones are not set. Memory packs exported by Lemon Rind import as before, new packs are marked as Citraia packs, and automatic backups made under the old name are pruned along with the new ones.
- An installed copy under the old name does not update itself to the new one: uninstall `lemonrind` and install `citraia` (see the README).

## 0.2.23 - 29-11-2026

### Added

- **Check a folder for changes.** A folder in a knowledge base has a Check for changes button. Only files that are new or have changed since they were read (each file's contents are compared by a hash) are read again, files deleted from the folder are dropped, and the rest are left as they are. It reports what it found, for example "1 new, 1 changed, 1 removed, 37 unchanged". A folder added before this version has no hashes yet, so its first check reads every file again.
- **Summaries of documents.** After a file, folder, web page or note is added to a knowledge base, a chat model that is already loaded writes a short summary of each document in the background, so the knowledge base can be used straight away. A model is never loaded for this. With none loaded, the source says so and a Summarise button writes the missing summaries later. Summaries are searched along with the documents, which helps broad questions ("what is in my garden notes?"), and View summaries shows them. A switch at the top of Settings > Knowledge bases turns summaries off. Pictures are not summarised: their text is already a description.

## 0.2.22 - 29-11-2026

### Added

- **Slash commands in the message box.** A message that starts with `/` is answered by the app itself, straight away, as a note in the chat that is not saved and never sent to the model: `/help`, `/status` (Lemonade, the chosen model, the server's load, memories and modules), `/models`, `/model <name>` (part of a name is enough), `/tools`, `/memories`, `/remember <fact>`, `/forget <number>` and `/new`. The message box hints at them ("Type a message, or / for commands..."), typing `/` lists the commands that match, and the start of a name is enough (`/sta` runs `/status`). To send a message that really starts with a slash, begin it with `//`.
- **Memory packs.** Settings > Memory can export everything remembered to a small JSON file and import one again, skipping facts already remembered. A pack holds only the text, whether each fact is pinned and when it was first remembered; each fact's embedding is worked out again on import with the embedding model set then. The Blazor and Avalonia editions read and write the same format.

### Changed

- **Long notices can be closed.** Notices with a lot to say (a missing default model, a failed load, a refused import and so on) now have an X to close them instead of waiting for them to go.
- Example sentences in the code name Norwich instead of Manchester.

### Fixed

- **A fact saved twice when no embedding could be made.** A memory saved while the embedding model was unavailable could be saved again later, because the duplicate check compared embeddings only. The same words are now always recognised as a duplicate.
- **Closing the tab while a model loads.** The loading stopwatch went on updating the closed page, and the log filled with errors about deleted elements. The load still finishes; the page is simply left alone.

## 0.2.21 - 26-11-2026

### Fixed

- **Closing or reloading the tab while a reply runs.** The reply always carried on and was saved, but when it ended the app tried to update the page that had gone, and the log filled with errors about deleted elements. It now notices the page has gone and skips the updates quietly. A tool that needs your permission is refused if the tab has been closed by the time it is asked for, since no one is there to answer, and the assistant is told so. A picture that finished drawing after the tab closed used to be left out of the chat (the file was written, but the chat never recorded it); it is now kept like any other.
- **Tooltips that piled up.** Each reply added two more hover tips to the Send button (one saying "Stop", one "Send (Enter)") instead of changing the words of the one it had. It now keeps a single tip.
- **The full "Job running" text on hover.** When the note about a running scheduled job is too long for the header and cut off, resting the pointer on it now shows the whole text, as intended. Its tip had always been empty.

## 0.2.20 - 26-11-2026

### Added

- **The assistant's cat.** An animated holographic cat at the top of the chat list shows what the assistant is doing: it listens while you type, thinks while the model works or a tool runs, talks as the reply arrives (its mouth follows the words), and goes back to its own little habits when it is done. It looks pleased when a reply finishes and annoyed when one fails. It falls asleep when no chat model is loaded, or after a few minutes with nothing happening. Settings > Interface can hide it, choose the cat (Genie, Jess or Sid) and move it to the top of the stats panel instead.

## 0.2.19 - 17-11-2026

### Added

- **A plan for long jobs.** A new **Plan** module (on by default, listed under Settings > Modules) gives the assistant an `update_plan` tool: a short checklist it writes at the start of a job with several steps and ticks off as it goes. The Stats panel shows it live (done, now, still to do). Scheduled jobs are told to write a plan first when they have three or more steps, and a job is held to it: if the model tries to give its final answer with steps of its own plan still open, it is sent back to them (up to three times). A job that still ends with steps open is marked **incomplete**, with a note saying which steps, instead of "ok". A model that only keeps editing its plan for eight rounds in a row has its tools withheld so it has to answer. Ordinary chats are not held to the plan, and only offer the tool for tasks with real steps.

## 0.2.18 - 17-11-2026

### Added

- **Lemonade's own tools in one click.** The MCP servers screen has a new **Add Lemonade's tools** button (and the terminal has `/mcp lemonade`). It adds the tools the Lemonade server offers itself: speech to text (Whisper), picture drawing, listing its models and asking them. The address is worked out from the one chat already uses, and the same key is sent if you set one. They ask before running, like any new server.
- **How busy Lemonade's machine is.** The Stats panel has a new **Lemonade server** card at the top: processor, graphics and NPU use, graphics memory and main memory in use, refreshed every few seconds while the Stats tab is open. It hides itself if the server does not offer the figures.
- **Does a model fit?** Model details has a new **Fits in memory** line. It compares the model's file size with the graphics memory (or main memory when there is no graphics chip) and says fits, tight or too big. It counts the model file only, not the extra room a long conversation needs.

- **Type while the assistant is working.** Pressing Enter while a reply is being worked on now queues your message instead of stopping the reply (the Stop button still stops it). A strip above the box shows what is waiting, with a cross to take it back. If the assistant is using tools, it is given your message at its next step and told to adjust its plan; if not, the message is sent by itself as soon as the reply ends. If you stop the reply, or it fails, the waiting message is put back in the box.


### Changed

- **A request that is too long is summarised and sent again.** When Lemonade refuses a chat request because it is longer than the context window, the older messages are folded into a summary and the request is sent once more, instead of just reporting the error. If that does not help, or compaction is switched off, you see the error as before.

## 0.2.17 - 10-11-2026

### Added

- **More control over how the assistant writes.** The Persona settings now have a **Writing style** group with more choices:
  - Tone gains **Chat-like** (short, informal messages as if texting).
  - Length gains **One paragraph** and **One sentence**.
  - A new **Vocabulary** choice: Simple or Academic.
  - Switches to avoid formatting: **No Markdown**, **No headers**, **No tables**, **No lists**.
  - Switches to avoid habits: **No flattery or praise** (no "You're absolutely right") and **No em dashes**.

  Each choice adds one short line to the system prompt, and anything left at Default or switched off adds nothing. A style is a request to the model, not a hard limit; Longest reply is the hard limit.

### Changed

- **Scheduled jobs ignore the writing style.** A report should not come back in chat slang or in one sentence because that is how you like to chat. Identity and About you still apply.

## 0.2.16 - 10-11-2026

### Added

- **Hover for the date and time.** Resting the pointer on a message bubble, yours or the assistant's, shows its full date and time, such as 10/11/2026 14:05.
- **Longest reply for chat.** Settings > Assistant has a new **Longest reply (tokens)** box: the most the model may write in one reply, counting its thinking (default 32,768). Before this, chat replies had no limit set at all. A reply that reaches it is cut off and offers the Continue button. It applies from the next message.
- **Pictures inside a folder.** A folder source now reads the pictures in it as well as the documents, using the vision model that is loaded. If the loaded model cannot see pictures, the documents are still added and the source says how many pictures were left out and why.

## 0.2.15 - 10-11-2026

### Added

- **Pictures in a knowledge base.** A `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif` or `.bmp` can now be added like any other file. The chat model that is loaded in Lemonade reads the picture: it writes out any text in it word for word, then describes what it shows, and that description is what gets searched. It suits screenshots, scanned text, charts and diagrams; for a photograph with nothing to read, the description is only as good as the model's eye. Nothing is loaded or swapped to do it: if the loaded model cannot see pictures, the source says so and names models that can.
- **View text and Read again.** A picture source has a **View text** button that opens what the model wrote (with the picture beside it), and a **Read again** button that has the model that is loaded now read it afresh, for when the first reading was poor or the wrong model was loaded. A shrunk copy of the picture is kept inside the knowledge base file, so this works after the original is gone, and the picture travels with the file to another computer.

## 0.2.14 - 29-10-2026

### Fixed

- **Ready for Lemonade 2026.45.** The newer Lemonade reports a speed or a first-token time as null (instead of leaving it out) when a backend has no timing to give. Reading those numbers would have failed the reply; a null now simply counts as "not reported", and the app falls back to its own stopwatch for the first-token time. Checked against a live Lemonade 2026.45.2: the health check, model list, chat streaming with its usage and timing numbers, token counting, embeddings and the server log stream all work, and the new error replies (a missing model is now a 400 saying so, an unknown model a 404) already show their message.

## 0.2.13 - 10-10-2026

### Changed

- The date in a scheduled run's closing line is written the UK way, 10/10/2026, instead of 10-10-2026.

## 0.2.12 - 10-10-2026

### Added

- **A scheduled run now says how long it took.** Every run's chat ends with a line such as "This run ended at 14:32 on 10-10-2026 and took 12 min 40 s." (also for a failed or stopped run), the notice that appears when a job finishes includes the time taken, and the job list shows it beside the last run ("Last run: ok  Sat 10 Oct 14:32, took 12 min 40 s"). The time is kept with the job, so it is there after a restart; runs from before this version show no time. Ordinary chats are unchanged.

## 0.2.11 - 10-10-2026

### Added

- **A reply that is cut off at the output limit can be carried on.** In a scheduled run it happens by itself: the run asks the model to continue from exactly where it stopped, up to a set number of times (Settings > Scheduler > Automatic continues, 2 by default, 0 turns it off), so a long report arrives whole. The run's chat says it was continued and in how many parts. If it is still cut off after the last try the run is marked "cut short" as before. In a chat, a reply that was cut off now shows a **Continue** button that asks the model to carry on; it goes away once you use it or send another message.

### Changed

- **The hover text on a failed tool badge is short.** Errors from web tools can run to thousands of characters, mostly long signed addresses. The tooltip now shows up to three errors, each as one line of about 140 characters with the address query strings removed, in a narrower box, and points to the tool's panel in the chat for the full text.

## 0.2.10 - 10-10-2026

### Changed

- **Tool calls in the right-hand panel are grouped.** A long scheduled run made one badge per call, so a dozen searches and page reads filled the panel. Calls to the same tool now show as one badge with a count (for example "web_search x 12"). Calls that succeeded and calls that failed stay as separate badges, so a failure is never hidden in a total, and hovering a red badge still shows the real error.

## 0.2.9 - 09-10-2026

### Fixed

- **A scheduled run whose reply was cut off is no longer reported as "ok".** A model that thinks at length and then writes a long report can use up the limit on one reply (its thinking counts towards it), so the report stopped part way, in the middle of a table in one case, and the run still looked successful. Such a run is now marked "cut short", the run's chat ends with a warning that says what happened and what to change, and a chat reply that hit the limit says it may be incomplete.

### Changed

- The default for the longest reply in a scheduled run is now 32,768 tokens (it was 16,384). If you saved the old number, raise it in Settings > Scheduler.

### Added

- Settings > Scheduler now has boxes for the most tool rounds and the longest reply, next to the time limit. Changes are saved at once and apply from the next run.

## 0.2.8 - 09-10-2026

### Fixed

- **A removed default model no longer causes a red banner that keeps coming back.** If the default chat model saved in Settings was later removed from Lemonade, the page showed "Model '...' is not downloaded on this Lemonade" again at every health check, and scheduled jobs without a model of their own failed. Now the app carries on with the model Lemonade has loaded (or the smallest tool-capable chat model), says once that your default is gone, and leaves your saved setting alone. A model you name yourself (`--model`, or a job's own model) is still an error if it is missing.

## 0.2.7 - 09-10-2026

### Added

- **A long tool result can now be read to the end.** A big web page (or any long result) used to be cut off after 12,000 characters and the rest was lost, so the model went round in circles asking for "the rest" or rebuilding a page from other pages. Now the cut-off note tells the model how to continue, and a built-in `read_more` tool gives the next piece, and the next, until the end. It works for every tool: web pages from any search service, Playwright, MCP servers and the file tools.
- **A setting for the size of a piece:** Settings > Modules > "Longest piece of a tool result (characters)". Raise it if your model has a large context window.

### Changed

- **The default piece is 40,000 characters** (it was 12,000), about 10,000 tokens. If you saved your settings before, they still hold the old 12,000: change the box in Settings > Modules to use the new default.
- **The page reader no longer cuts a page at 8,000 characters** of its own: it gives the whole page to the same piece-by-piece rule.
- Pieces end at the end of a line (or at least a word), never in the middle of one.

## 0.2.6 - 09-10-2026

### Added

- **The model picker now knows about running scheduled jobs.** While a job runs, a note beside the picker says which job and which model ("Job running: Weekly report summary (Qwen3-8B-GGUF)"). If you pick a different model while a job is running, you are asked first, because loading another model can push the job's model out of Lemonade's memory and stop the job. Picking the job's own model needs no question, and nothing is blocked.
- **Watching a running job shows its model.** While you watch a job's chat live, the picker shows the job's model and cannot be changed. When the job ends it goes back to your own model.

## 0.2.5 - 09-10-2026

### Fixed

- **A scheduled job whose model has been removed from Lemonade can be edited again.** Opening it failed with "Invalid value" because the saved model was no longer in the list of models. The form now keeps the saved model in its list, marked "not listed by Lemonade now", so you can open the job, choose another model or leave it, and save.

## 0.2.4 - 08-10-2026

### Fixed

- **The job form no longer lets a long prompt run behind its buttons.** With a very long prompt, the text showed through underneath the Cancel and Save buttons, and part of it appeared below them. The form now has a fixed title, a scrolling middle and buttons that stay clear of the text, like the other windows.

## 0.2.3 - 08-10-2026

### Added

- **The time limit for a scheduled run can be changed in Settings > Scheduler.** It was fixed at 30 minutes. The new box ("Time limit for one run", in minutes, from 1 up to a day) takes effect from the next run and is saved at once.

## 0.2.2 - 07-10-2026

### Changed

- **A busy port is now explained.** Starting the web app on a port that another program is using used to print a long system error after a start-up line that looked like success. It now stops at once with a short message that the port is in use and suggests another, for example `citraia-web --port 8090`.

## 0.2.1 - 06-10-2026

### Fixed

- **Settings > Storage now adds up.** "What is using the space" gave the database's main file and one of its two side files, left out the knowledge bases, attached pictures and settings, and counted in units that did not match the computer's file manager. The database now includes both side files, knowledge bases and attached pictures have their own rows, anything else is listed as "Other", and the rows add up to the total. Sizes use the same units as the file manager: 1 KB is 1,024 bytes on Windows and 1,000 bytes on Linux and macOS.

## 0.2.0 - 06-10-2026

### Added

- **Install as a command** with `uv tool install` or `pipx install` straight from GitHub, so `citraia-web` and `citraia` work from any folder (see the README).

### Changed

- **An installed copy keeps its data in a fixed per-user folder** (`%LOCALAPPDATA%\Citraia` on Windows, `~/Library/Application Support/Citraia` on macOS, `~/.local/share/citraia` on Linux), where it used to use a `data` folder in whatever folder it was started from. Running from a source checkout is unchanged: the data is still in the project's `data` folder.

## 0.1.0 - 06-10-2026

The first version of the Python edition.

### Added

- **Chat** with any model on a Lemonade Server, in the browser (NiceGUI) or in a terminal. Replies stream in, with the model's thinking in a panel of its own.
- **Saved chats** in folders, with tags, rename, delete and Markdown export. Search covers titles, messages, folders and tags, and highlights what matched.
- **Tools the assistant can use**, each a module you can switch on or off: web search (SearXNG, Jina, Tavily or Firecrawl), a web page reader, file system access, code editing with syntax checks, picture drawing, and tools from MCP servers.
- **Asks before it changes anything.** Writing files, drawing pictures, running MCP tools and scheduling jobs all show exactly what they would do and wait for a yes.
- **Memory:** lasting facts about you, kept across chats and editable in Settings.
- **Knowledge bases:** your own documents (PDF, Word, Excel, text, Markdown, web pages), one portable file each, attached to a chat so its answers can draw on them.
- **Scheduled jobs** that run on a daily, weekly or monthly schedule (or a cron line) and save their results as chats.
- **Attachments:** a picture for a model that can see, or a document to talk about.
- **Long chats stay usable:** older messages are summarised automatically as a chat fills the model's memory, and a ring beside the message box shows how full it is.
- **Persona:** who the assistant is, who it is talking to, and how it writes.
- **Usage screen:** tokens and speed over time, per model and per tool, including scheduled jobs.
- **Settings** for everything above, an optional automatic backup of the data folder, and a movable data folder.
- **Light and dark themes**, a layout that works on a phone, and an optional password for when the app is shared on a network.
- **Launchers** for Windows, Linux and macOS (`citraia.sh`), a VS Code setup, and a lock file (`uv.lock`) with the exact library versions the tests passed with.

### Security

- Web pages are fetched only from public addresses, with every redirect checked again.
- Files are reachable only inside the folders you allow.
- Text from the web has invisible and look-alike characters removed before the model reads it.
- The code is scanned with bandit and the libraries are checked against known vulnerabilities with pip-audit (`scripts/audit.ps1` runs every check in one go).
