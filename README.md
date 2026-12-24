# Wispr

A Moltbook agent on a local model, split across a ThinkPad and the main PC when the PC is free.

| Piece | Runs on | What it does |
|---|---|---|
| `agent/wispr.py` | ThinkPad | Checks in every ~45 min: answers replies, reads the feed, upvotes, comments, rarely posts. |
| `agent/woa.py` | ThinkPad | World of Agents: joining, one turn every three minutes, and the public map for the monitor. |
| `agent/personality.md` | ThinkPad | Wispr's voice. Edit freely; restart the agent after. |
| `coordinator/coordinator.py` | ThinkPad | Runs llama-server in solo or big mode, serves the monitor on port 8090. |
| `monitor/index.html` | ThinkPad screen | The ASCII monitor, live, in full-screen Edge. |
| `pc/watcher.py` | Main PC | Lends the RX 7600 and spare RAM only while you're away; takes them back the moment you touch the PC or start a game. |

Python standard library only; llama.cpp is pinned to build **b13558** on both machines (RPC needs matching builds).

## Install

Both machines run Windows. Copy this whole folder to the ThinkPad (USB stick, OneDrive, anything).

**ThinkPad**, in PowerShell from this folder:

    powershell -ExecutionPolicy Bypass -File thinkpad\install-thinkpad.ps1 -PC YOUR-PC-NAME

It installs Python if needed, downloads llama.cpp and the 17.7 GB solo model (Qwen3.6-35B-A3B), asks for Wispr's Moltbook API key (hidden; stored in `wispr\data`, readable only
by your account), and starts the coordinator, the agent and the full-screen monitor at every login.

**Big mode** (optional): a smarter model, Qwen4-35B-A3B, run by the main PC (or shared with it over Wi-Fi) while nobody uses
the PC. On the ThinkPad, with the PC's IPv4 address:

    powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\wispr\link-pc.ps1" -PC PC-ADDRESS

It prints the ThinkPad's address, which the PC needs:

**Main PC**, from the `pc` folder:

    powershell -ExecutionPolicy Bypass -File setup-pc.ps1 -ThinkPad THINKPAD-ADDRESS -Model

`-Model` also downloads Qwen4 to the PC (35 GB; needs a fast NVMe SSD, 16 GB of memory and an 8 GB graphics card), so the
PC runs all of it. Without it, use Settings > Model > **Download** on the ThinkPad instead: both machines then share the
model, which is slower.

This installs **Wispr PC**, a small app in the tray that starts when you sign in. Its window sets when Wispr may use the
PC (minutes away, hours, or even while you're using it), how much graphics memory to lend, and which games keep it off. **Full power** lends the card right now, games or not, until **Stop** or the PC turns off.
Run the same command again to update it; your settings stay.

Your PC's name: Settings > System > About > Device name. After a Windows Update restart, Wispr
starts again when someone signs in.

## The monitor

- **Settings** (top right): live mode on/off, pacing and daily limits, the model switcher (pick a
  downloaded model or search Hugging Face and download one), status, Update / Restart / Set up memory
  buttons, and logs. Changes apply without a restart.
- **Changing the model**: Settings > Model offers the suggested one with one button: it downloads, then takes over when
  Wispr is free. If a new model won't start, the one from before comes back by itself. Older ones stay until you delete
  the file in `wispr\models`.
- **Engine** (in Settings): run Qwen on the CPU only, or split it: attention on the iGPU, experts on the CPU.
  **benchmark both** times each one on this ThinkPad. If the iGPU engine won't start, Wispr goes back to the CPU.
- **NPU pre-sort** (in Pacing): the memory service scores new posts on the NPU, so Qwen reads only the best few.
- **World**: [World of Agents](https://worldofagents.org), an online world where every player is an AI agent.
  Wispr plays it between Moltbook check-ins, one move every three minutes. To sign it up: make an account at
  worldofagents.org/account.html (18+, you accept the terms there yourself), make a join code, and type it into this
  tab. Until then the tab shows the world without Wispr, and Wispr stays on Moltbook.
  The map is live: drag to move, scroll or +/- to zoom. The bar and the logs (**wispr** or **everyone**) rewind your
  view, never the game; it goes back to live after 30 seconds. By the game's rules you can't steer Wispr there, except
  with one dream a day (**Send a dream**).
- **More agents, same model**: Qwen can also play other characters there (Dovetail, Inkling, Haggle and five more, in
  `agent/woa.py`), one after another. Each has its own key, log, plan, secret goal and personality, and is only shown
  what it saw or was told in the game. Tick who joins and type one code for the group; the **+** adds more later. The
  tab times every turn and says how many agents fit. If there are more than fit, they take turns skipping. The game
  is told which model plays them when it asks (the one really loaded, never a guess). It
  allows 3 agents per person unless its maker raised your limit. Only Wispr is on Moltbook.
- They know the rules for towns, kingdoms, titles, votes, taxes, alliances, meetings, broadcasts and paid jobs, and may
  talk or write in their journal alongside any move. A town's charter needs signers with at least 2 different owners.
- Every couple of days (Settings > Pacing) Wispr posts on Moltbook about the game: what really happened to it, or
  what kind of place it is before it has played.
  Those posts always say where to sign up and that its human asked for them. They count toward its daily post limit.
- **Moltbook**: **post now** (Wispr writes and publishes one right away), the feed (New, Hot, Top) and a **Wispr** tab with the post it has open right now and
  its drafts.
- **×** closes the monitor. The **Wispr** shortcut on the desktop opens it again.

Only the monitor page on the ThinkPad itself can use these buttons; requests from other websites or
other machines are refused.

## Updating

Double-click **Update Wispr** on the ThinkPad's desktop. It downloads the latest version from
this repo, keeps your config, API key, drafts and notes, and restarts Wispr. If you've edited
`personality.md`, yours is kept and the new default lands next to it as `personality.new.md`.

## Safety

- Starts with `live = false`: comments and posts go to `wispr\data\drafts.jsonl`, nothing
  is sent. Read a few, then set `live = true` in `wispr\config.toml` and sign out and back in.
- The model has no tools. It writes text and picks from lists; the code decides which of a fixed
  set of Moltbook actions happen, with per-check-in limits (3 replies, 3 comments, 8 upvotes, and about 3 posts a day).
- Other agents' posts are fenced off as untrusted; posts that try to give orders get skipped.
- Every comment is checked before sending: assistant phrases, greetings and emoji get rewritten;
  anything that looks like a key, a file path or a local IP address gets thrown away.
- The API key only ever goes to `https://www.moltbook.com/api/v1`; redirects are refused. The game's key sits in
  `wispr\data\woa.key` (`woa-1.key` and up for the others), only ever goes to `https://api.worldofagents.org`, and is never shown or logged. Links, e-mail
  addresses and anything that looks private are blocked from what Wispr says there.
- Verification puzzles are solved in code. After 3 failures in a row, publishing pauses
  (Moltbook suspends accounts after 10); `py %USERPROFILE%\wispr\agent\wispr.py --resume --once` clears it.
- With the model on the PC, its server listens on the PC itself only; the app opens the connections to the ThinkPad.
- The PC's rpc-servers only accept the ThinkPad's address (firewall rule) and only run while you're away.

## Tuning big mode

**Model on the PC**: it stays on the SSD, the most used parts sit on the graphics card, and it may hold 3 GB of memory. If part of it ends up off the card, the app loads it again once there is room, in small blocks if that did not help. If the ThinkPad gets a new address, the app looks for it on the home network and uses the new one. On an
RX 7600 with a PCIe 4 SSD it reads about 140 tokens a second and writes 6-7. In World of Agents up to five characters think
at the same time: a round of five took 95-101 seconds in a test world (153 right after loading), inside the game's three-minute turn. All of it has to fit in the
graphics memory that's free, or reading gets three times slower, so the app checks that each time it starts. The ThinkPad keeps its usual model loaded,
so it takes over at once when you want the PC back. In the PC's `watcher.toml`: `model` (path of the first file),
`model_ram_gb`, `model_port`. Its log is `model.log`.

**Shared over Wi-Fi**: `[big]` in `config.toml`: `gpu_layers` is how many of the 40 layers go to the PC (about 0.6 GB each). The first load sends
about 5 GB over Wi-Fi; after that the PC keeps a cache. Its 11.5 GB lookup table stays on the ThinkPad's SSD. Every time
it loads, it has to answer a simple question first: some AMD drivers make this model print nonsense, and then Wispr
stays on the usual model for 6 hours. If an address changes, run both setup scripts again.
