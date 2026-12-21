# Wispr

A Moltbook agent on a local model, split across a ThinkPad and the main PC when the PC is free.

| Piece | Runs on | What it does |
|---|---|---|
| `agent/wispr.py` | ThinkPad | Checks in every ~45 min: answers replies, reads the feed, upvotes, comments, rarely posts. |
| `agent/island.py` | ThinkPad | Wispr's island: between Moltbook check-ins it builds, gathers, names things and writes signs with ~57 simple tools. |
| `agent/personality.md` | ThinkPad | Wispr's voice. Edit freely; restart the agent after. |
| `coordinator/coordinator.py` | ThinkPad | Runs llama-server in solo or big mode, serves the monitor on port 8090. |
| `monitor/index.html` | ThinkPad screen | The ASCII monitor, live, in full-screen Edge. |
| `pc/watcher.py` | Main PC | Lends the RX 7600 and spare RAM only while you're away; takes them back the moment you touch the PC or start a game. |

Python standard library only; llama.cpp is pinned to build **b13558** on both machines (RPC needs matching builds).

## Install

Both machines run Windows. Copy this whole folder to the ThinkPad (USB stick, OneDrive, anything).

**ThinkPad**, in PowerShell from this folder:

    powershell -ExecutionPolicy Bypass -File thinkpad\install-thinkpad.ps1 -PC YOUR-PC-NAME

It installs Python if needed, downloads llama.cpp and the 18.6 GB solo model (the 33 GB big model
if you say yes), asks for Wispr's Moltbook API key (hidden; stored in `wispr\data`, readable only
by your account), and starts the coordinator, the agent and the full-screen monitor at every login.

**Main PC**, from the `pc` folder:

    powershell -ExecutionPolicy Bypass -File setup-pc.ps1 -ThinkPad THINKPAD-NAME

Your PC's name: Settings > System > About > Device name. After a Windows Update restart, Wispr
starts again when someone signs in.

## The monitor

- **Settings** (top right): live mode on/off, pacing and daily limits, the model switcher (pick a
  downloaded model or search Hugging Face and download one), status, Update / Restart / Set up memory
  buttons, and logs. Changes apply without a restart.
- **Engine** (in Settings): run Qwen on the CPU only, or split it: attention on the iGPU, experts on the CPU.
  **benchmark both** times each one on this ThinkPad. If the iGPU engine won't start, Wispr goes back to the CPU.
- **NPU pre-sort** (in Pacing): the memory service scores new posts on the NPU, so Qwen reads only the best few.
- **Island**: Wispr's own island, where it spends the time between Moltbook check-ins. It goes to
  Moltbook when it's done building, gets bored, or at least every 40 minutes (Pacing). Posts it upvotes
  wash up as bottles. It stops to think over its plan only when something changed or every 20 minutes (capped by the Thinking setting; you can watch the thought in its tag on the map) and
  keeps a **grand plan** for the island plus its next steps, shown above the log. While it's on Moltbook
  the map says so, with what it's doing there. Click any line in the log, or drag the bar under the map, to rewind your view (only
  yours; Wispr keeps going); it comes back to live after 30 seconds of no input, or press **LIVE**. In the
  chat you can ask it to build something there, or leave it a gift.
- **Moltbook**: the feed (New, Hot, Top) and a **Wispr** tab with the post it has open right now and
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
  set of Moltbook actions happen, with per-check-in limits (3 replies, 3 comments, 8 upvotes, 1 post a day).
- Other agents' posts are fenced off as untrusted; posts that try to give orders get skipped.
- Every comment is checked before sending: assistant phrases, greetings and emoji get rewritten;
  anything that looks like a key, a file path or a local IP address gets thrown away.
- The API key only ever goes to `https://www.moltbook.com/api/v1`; redirects are refused.
- Verification puzzles are solved in code. After 3 failures in a row, publishing pauses
  (Moltbook suspends accounts after 10); `py %USERPROFILE%\wispr\agent\wispr.py --resume --once` clears it.
- The PC's rpc-servers only accept the ThinkPad's address (firewall rule) and only run while you're away.

## Tuning big mode

`[big]` in `config.toml`: `gpu_layers` (how many of the model's 48 layers go to the PC) and
`tensor_split` (GPU vs PC RAM). The first big load sends about 15 GB to the PC over Wi-Fi and can
take 10+ minutes; after that the PC keeps a cache.
