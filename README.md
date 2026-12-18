# Research Podcast

Turn the day's top research paper, your morning newsletters, or any document into a two-host podcast. A text model writes the conversation, a separate audit checks every claim against the source, and open [voice models](#voice-models) record it on your own computer. Two add-ons complete the Daily Briefing: [live weather and markets](#add-live-weather-and-markets) with no API keys, and a [private podcast feed](#deliver-to-your-phone-with-a-private-feed) you follow in Apple Podcasts or any podcast app.

## Listen to two samples

Open the [listening page](https://wirtzer.github.io/research-podcast/) for sound-on audio players.

### Research paper · Zoey and Easton

A short exchange on why a long-context model can miss an answer in the middle of its input.

[Listen to the research sample](https://wirtzer.github.io/research-podcast/#research)

[Download MP3](docs/samples/research.mp3?raw=1) · [Transcript](docs/samples/research.txt) · [Research paper](https://arxiv.org/abs/2307.03172)

### Daily Briefing · Alba and Juno

An archived December 5, 2024 briefing on New York wind, the closing market, and NASA’s Artemis update.

[Listen to the Daily Briefing sample](https://wirtzer.github.io/research-podcast/#briefing)

[Download MP3](docs/samples/newsletter.mp3?raw=1) · [Transcript](docs/samples/newsletter.txt) · [NWS forecast](https://www.weather.gov/media/okx/12042024_am.pdf) · [AP market report](https://finance.yahoo.com/news/major-us-stock-indexes-fared-212234987.html) · [NASA update](https://www.nasa.gov/news-release/nasa-shares-orion-heat-shield-findings-updates-artemis-moon-missions/)

## How it works

![Animated podcast workflow with three imports, a failed source audit looping through error identification and script writing before re-audit, audio recovery, and a listening review](docs/podcast-workflow.gif)

1. **Import.** Give the runner a [final paper packet](#run) from a research agent, a [completed newsletter roundup](#newsletter-and-document-episodes) with dated context, or a document.
2. **Write and audit.** The runner verifies the input, saves the host pair, drafts two-host dialogue, and checks the draft against the source. If the audit identifies unsupported or misstated claims, the runner sends the findings back to the writer and audits the revised script before recording.
3. **Record and check.** The voices run locally. The runner assembles the MP3 and checks its loudness, peaks, and silence before saving a verified episode.
4. **Listen and decide.** Listen for errors and fact-check changed wording. Export the checked MP3 when it’s ready to share. If the script needs changes, revise a working copy, re-record locally, run the same MP3 checks, and review the revision again.

<details>
<summary>View the static workflow</summary>

```mermaid
flowchart TD
    accTitle: From source material to a two-host podcast
    accDescr: Three parallel inputs feed one script-writing step. The episode then goes through a source audit, local recording and audio checks. When the source audit fails, identify unsupported or misstated claims, return to writing, and repeat the source audit on the revised draft. Recording follows a passing audit. When the MP3 fails its checks, fix the audio and re-record before checking it again. After the MP3 passes, the listener reviews it and selects export if ready or edits the script. Edits return to local recording and repeat the audio check and listening review.

    research(["Research agent<br/>Final paper packet"])
    newsletter(["Newsletter<br/>Roundup and daily context"])
    document(["Document<br/>Text, Markdown or PDF"])
    writer["Write the two-host script<br/>Verify the source and choose hosts"]
    audit{"Source audit passed?"}
    render["Record with local voices<br/>Apply pronunciation rules"]
    levels{"MP3 checks passed?<br/>Loudness, peaks and silence"}
    ready{"Ready to share?<br/>Listen for errors and fact-check edits"}
    edit["Edit the script<br/>Revise wording or pronunciation"]
    share(["Export the checked MP3"])
    findings["Identify the errors<br/>Find unsupported or misstated claims"]
    block["Fix the audio<br/>Adjust the local render"]

    research --> writer
    newsletter --> writer
    document --> writer
    writer --> audit
    audit -->|Yes| render
    audit -->|No| findings
    findings -. Rewrite and re-audit .-> writer
    render --> levels
    levels -->|Yes| ready
    levels -->|No| block
    block -. Retry locally .-> render
    ready -->|Yes| share
    ready -->|No| edit
    edit -. Re-record locally .-> render

    classDef source fill:#eaf2ff,stroke:#3c5b8d,color:#15223b
    classDef production fill:#ede9fe,stroke:#7928ca,color:#271548
    classDef gate fill:#fff1d6,stroke:#8e5b0e,color:#35230a
    classDef output fill:#e4f6ec,stroke:#2e6b4a,color:#153c2b
    class research,newsletter,document source
    class writer,render,edit,findings,block production
    class audit,levels gate
    class ready,share output
```

</details>

New episodes allow up to two rewrites and three audits. The auditor returns `PASS` to approve a draft. A `HOLD` report names the passage, the problem, and a correction supported by the source. Each rewrite uses the same source and cast and gets a separate audit. The runner holds the episode for review if the cap is reached, the audit returns no usable findings, or a provider attempt has no settled receipt. It records only a draft that passed. Existing episode archives keep the audit policy they started with.

For a manual revision, the [`edit` and `rerecord` workflow](#edit-and-re-record-an-episode) relies on the reviewer to fact-check revised claims. If the audio check fails, correct the local rendering issue and retry recording with the saved script. The replacement MP3 must pass the same checks before export. A finished script can go straight to the [local renderer](#render-a-finished-script). When turn reuse is enabled, re-recording can reuse audio for turns with the same voice, spoken text, and runtime. The newly assembled MP3 goes through the same audio checks.

## Three ways to use it

The same writer, audit and voice models serve three kinds of episode. Only the input changes.

```mermaid
flowchart LR
    accTitle: Three ways to use the system
    accDescr: A research paper, a Daily Briefing built from newsletters with live weather and markets, or any document feeds the same pipeline. The writer drafts a two-host script, the audit checks it against the source, and the voice models record a checked MP3.

    research(["Research paper<br/>Today's top arXiv pick"])
    briefing(["Daily Briefing<br/>Newsletters, weather, markets"])
    document(["Document<br/>Markdown, text or PDF"])
    writer["Write the conversation<br/>Two hosts"]
    audit{"Audit against<br/>the source"}
    voices["Record with<br/>voice models"]
    mp3(["Checked MP3<br/>Listen, export or feed"])

    research --> writer
    briefing --> writer
    document --> writer
    writer --> audit
    audit -->|Pass| voices
    audit -. Rewrite, up to twice .-> writer
    voices --> mp3

    classDef source fill:#eaf2ff,stroke:#3c5b8d,color:#15223b
    classDef production fill:#ede9fe,stroke:#7928ca,color:#271548
    classDef gate fill:#fff1d6,stroke:#8e5b0e,color:#35230a
    classDef output fill:#e4f6ec,stroke:#2e6b4a,color:#153c2b
    class research,briefing,document source
    class writer,voices production
    class audit gate
    class mp3 output
```

### Research paper

A research agent picks the day's top paper and hands over a finalized packet with the paper's full text. The hosts explain the problem, the method and the result in plain language, and the audit checks every number and claim against the paper. [Set it up](#run).

```mermaid
flowchart LR
    accTitle: Research paper episode
    accDescr: A research agent ranks the day's papers and writes a packet with the top paper's text. The writer explains it, the audit checks it against the paper, the voice models record it, and the listener reviews the MP3.

    agent(["Research agent<br/>Ranks the day's papers"])
    packet["Paper packet<br/>Title, arXiv link, full text"]
    writer["Explain the paper<br/>Problem, method, result"]
    audit{"Every claim<br/>in the paper?"}
    voices["Record<br/>Two voice models"]
    listen(["Listen and share"])

    agent --> packet --> writer --> audit
    audit -->|Yes| voices --> listen
    audit -. No: rewrite .-> writer

    classDef source fill:#eaf2ff,stroke:#3c5b8d,color:#15223b
    classDef production fill:#ede9fe,stroke:#7928ca,color:#271548
    classDef gate fill:#fff1d6,stroke:#8e5b0e,color:#35230a
    classDef output fill:#e4f6ec,stroke:#2e6b4a,color:#153c2b
    class agent source
    class packet,writer,voices production
    class audit gate
    class listen output
```

### Daily Briefing

Each morning, a newsletter producer writes a synopsis of that day's issues. `live_context.py` adds the local forecast and a market snapshot. The hosts open with the date, weather and markets, then work through the newsletters in order. `feed.py` publishes each verified episode to a private feed, and your phone downloads it. [Set it up](#newsletter-and-document-episodes).

```mermaid
flowchart TD
    accTitle: Daily Briefing episode and delivery
    accDescr: The morning's newsletters become a synopsis. Live context adds the National Weather Service forecast and a Yahoo Finance market snapshot, falling back to FRED closes. The writer, audit and voice models produce a verified episode. The feed publisher re-checks it, adds it to a private RSS feed, and a phone on the same private network downloads it.

    news(["Newsletters<br/>Morning synopsis"])
    weather(["Weather<br/>National Weather Service"])
    markets(["Markets<br/>Yahoo Finance, FRED fallback"])
    context["live_context.py<br/>Today's dated snapshot"]
    make["Write, audit, record<br/>podcast.py run"]
    ready{"Verified episode?<br/>podcast.py check"}
    feed["feed.py publish<br/>Private RSS feed"]
    phone(["Podcast app<br/>Your phone"])

    weather --> context
    markets --> context
    news --> make
    context --> make
    make --> ready
    ready -->|Yes| feed
    feed -->|Tailscale or HTTPS host| phone

    classDef source fill:#eaf2ff,stroke:#3c5b8d,color:#15223b
    classDef production fill:#ede9fe,stroke:#7928ca,color:#271548
    classDef gate fill:#fff1d6,stroke:#8e5b0e,color:#35230a
    classDef output fill:#e4f6ec,stroke:#2e6b4a,color:#153c2b
    class news,weather,markets source
    class context,make,feed production
    class ready gate
    class phone output
```

### Document

Point the runner at your own notes, a report or a PDF. The hosts walk through it in order, and the audit keeps them to what the document says. Use a new `episode_id` for each document. [Set it up](#newsletter-and-document-episodes).

```mermaid
flowchart LR
    accTitle: Document episode
    accDescr: A Markdown, text or PDF document is saved with its hash, explained by the writer, checked by the audit, recorded by the voice models, and exported after listening.

    doc(["Your document<br/>Markdown, text or PDF"])
    saved["Saved source<br/>Hash recorded"]
    writer["Walk through it<br/>In the document's order"]
    audit{"Only what the<br/>document says?"}
    voices["Record<br/>Any two voices"]
    export(["Export the MP3"])

    doc --> saved --> writer --> audit
    audit -->|Yes| voices --> export
    audit -. No: rewrite .-> writer

    classDef source fill:#eaf2ff,stroke:#3c5b8d,color:#15223b
    classDef production fill:#ede9fe,stroke:#7928ca,color:#271548
    classDef gate fill:#fff1d6,stroke:#8e5b0e,color:#35230a
    classDef output fill:#e4f6ec,stroke:#2e6b4a,color:#153c2b
    class doc source
    class saved,writer,voices production
    class audit gate
    class export output
```

## Run

1. Supply a finalized paper packet as `paper-packets/YYYY-MM-DD.json` with string fields `date`, `id`, `title`, `url` and `text`. The URL must be the canonical public arXiv abstract URL and the text must be the extracted paper. For an existing compatible Genie/OpenClaw digest, replace `paper_dir` with a `source_command` array of the form `["python3", "/path/to/digest_source.py", "/path/to/openclaw"]`. The runner appends the date. Install `pypdf` in the adapter's Python. The adapter reads the producer's verified release and checks the rank-one PDF against its hash.
2. Copy `config.example.json` to `config.json` and fill in the paths and local writer model. Configure the loopback endpoint separately. If it needs authentication, supply `PODCAST_WRITER_TOKEN` through your local credential setup.
3. Install NumPy in the renderer's Python and install FFmpeg with FFprobe. Configure `voice_renderer` and the local assets below. The fixed two-engine setup remains available for older configurations.

```sh
python3 podcast.py run config.json
python3 podcast.py check config.json
```

The runner selects today's Pacific date by default. Use `--date YYYY-MM-DD` for an explicit date. Look for `ready/script.txt`, `ready/episode.mp3` and `ready/receipt.json` under that date's output directory. The episode's numbered `audit-attempts` directories keep private request fingerprints, revised drafts, and audit findings. An audio retry reuses the approved script and audit. Keep the intent and receipt files when investigating failures. Each hold appends its reason to `holds.jsonl` in that date's directory.

## Cast the two hosts

Choose any two of **Zoey**, **Juno**, **Alba**, and **Easton**. The names stay with the voices. Speaker One opens and guides the conversation. Speaker Two explains the research. Both introduce themselves, then Speaker One previews the episode. For manual casting, put both assignments in your local config.

```json
{"casting": {"speaker_one": "Zoey", "speaker_two": "Easton"}}
```

With `"casting": "random"`, the daily workflow draws two distinct voices without replacement and saves the resulting ordered pair with the episode date before writing. Retries and re-records use the saved pair. A different manual cast applies to a new episode; the runner holds a conflicting request for an episode that has already started. New scripts use the labels `Speaker One:` and `Speaker Two:` and speak the assigned display names.

### Voice models

Each host is a voice from an open model that runs on your computer. Download the models from their pages and follow each licence.

| Host | Model | Licence |
| --- | --- | --- |
| Zoey, Easton | [Phonon 31M English](https://huggingface.co/gradium/phonon-31m-en) with [Phonon voices](https://huggingface.co/gradium/phonon-voices) | Apache 2.0 |
| Alba | [Pocket TTS](https://huggingface.co/kyutai/pocket-tts-without-voice-cloning) ([code](https://github.com/kyutai-labs/pocket-tts)) | CC BY 4.0 |
| Juno | [Underdog Woof](https://huggingface.co/LoyalAI/Underdog-Woof) ([try it](https://underdog.ai/woof)) | Underdog Non-Commercial 1.0: non-commercial use with credit, “Voice by Underdog Woof” |
| Archived casts | [Kitten TTS 2 Mini](https://huggingface.co/KittenML/kitten-tts-2-mini) ([code](https://github.com/KittenML/KittenTTS)) | Apache 2.0 |
| Legacy `Samantha` | [Kokoro 82M](https://huggingface.co/hexgrad/Kokoro-82M) | Apache 2.0 |

The script writer is any chat-completions endpoint you configure in `writer_url`. The same model or a different one runs the audit.

Point `voice_renderer` to an installed local adapter. The included `local_voices.py` receives the voice name, a JSON array of ordered `{"id": "0001", "text": "..."}` jobs, and a private output directory. It produces a mono PCM16 24 kHz WAV per ID.

```json
{
  "voice_renderer": ["/path/to/python", "/path/to/local_voices.py", "/path/to/voice-assets.json"]
}
```

Use absolute local paths in `voice-assets.json`. Install these separately from the repository.

| Entry | Required fields |
| --- | --- |
| `ffmpeg` | Executable path |
| `phonon` | `binary`, pinned English `model_dir`, `voice_catalog` directory with Easton’s `voices/LMDIYE0Oa377Qh6Z.safetensors`, and `voice_file` for Zoey |
| `woof` | Model environment `python`, compatible Juno speech `profile`, and `model_dir` |
| `pocket` | CPU `binary`, local 18M English `model_config` with filesystem weights and tokenizer, and Alba `voice_file` |
| `kitten` (archived casts) | `python` with NumPy and ONNX Runtime, Mini `model`, English `voices`, `vocab`, `espeak` executable, and Kitten's eSpeak `fallback_source` |

The Pocket configuration uses JSON syntax in a `.yaml` file. The Kitten adapter uses the pinned eSpeak fallback. The adapter sends the text to the installed local engines. Juno's default spoken spelling of `doorknob` is `door knob`.

## Newsletter and document episodes

The default profile is `research`. Newsletter and document profiles use the same cast, review, local recording, and export commands. Add the appropriate fields to a separate local config with the same writer and voice settings.

```json
{
  "profile": "newsletter",
  "newsletter_dir": "/path/to/newsletter-artifacts",
  "newsletter_context": "/path/to/dated-weather-and-markets.json",
  "allow_source_in_writer": true
}
```

The newsletter profile verifies the finalized morning synopsis and topic map against a completed producer run. Each Daily Briefing follows the same frame, and only the stories change from day to day:

1. **Introductions.** Each host says only their name, first Speaker One (“Hi, I'm Zoey.”) and then Speaker Two (“And I'm Easton.”). The show is named in the next line. The writer and the audit both get these exact lines, and the format check holds an introduction that adds a role, the show's name or anything beyond a short greeting and the name.
2. **Opening and preview.** Speaker One gives the Pacific edition date, says “And this is your Daily Briefing,” and previews the day's broad theme in a sentence or two without listing segments.
3. **Weather.** The local day-ahead forecast: conditions, the expected high, and rain details when supplied.
4. **Markets.** Market direction with one or two named examples and a dated close. Any newsletter topic about the stock market or the economic news behind a move, such as an inflation report, is folded into this segment and does not return later.
5. **Stories.** The remaining newsletter topics in the producer's order, which changes with each morning's issues. One host leads each story and the other reacts, adds a supporting detail, or asks a follow-up. Speaker One is the main anchor and leads most stories. Speaker Two leads some and passes stories back with questions such as “Zoey, does that stopgap settle the budget fight?”
6. **Sign-off.** One closing line from each host.

Episodes usually run 10 to 13 minutes over about 30 alternating turns. The format check holds a script in which Speaker One speaks less than 50 percent or more than 70 percent of the words, or in which a host talks about “the supplied text” instead of the reporting. A held script goes back to the writer with the reason, with up to two format rewrites on top of the two audit revisions. The audit holds a script that breaks the frame's order or brings market news back after the markets segment. It also sends generic caveats and invented skepticism back for revision. Significant allegations, proposals, and uncertainty stay attributed in the relevant sentence. Each edition records its dialogue style (`shared-hosting-v5` for new episodes), so editions made in an earlier style still verify against their own prompts.

Supply verified weather and markets in a dated JSON snapshot. Use `weather.kind: "forecast"` for a local forecast issued on the edition date or after noon the day before. Weather services often publish the morning's forecast the evening before. Include conditions, the expected high, and rain details when available. Keep the provider's time and timezone in `as_of`. An observation or missing forecast is treated as forecast unavailable.

```json
{
  "date": "2026-01-02",
  "weather": {
    "kind": "forecast",
    "summary": "Clear in the morning, with a high near 60 degrees Fahrenheit.",
    "as_of": "2026-01-02T07:30:00-08:00",
    "source": "Your local forecast"
  },
  "markets": {
    "summary": "The broad-market index rose 0.4 percent in morning trading.",
    "as_of": "2026-01-02T11:02:00-05:00",
    "source": "Your market data feed",
    "session": "intraday",
    "lead": {
      "summary": "A technology rally led the move after a chipmaker raised its outlook.",
      "source": "Your market news source"
    }
  }
}
```

Use `markets.session: "intraday"` for verified US cash-market figures from 9:30 a.m. to before 4 p.m. Eastern on the edition date. Use `"premarket"` from 4 a.m. to before 9:30 a.m. Eastern, or `"reported_close"` with the actual timestamp of a verified closing session. Check the data provider's trading date and early closes when preparing the snapshot. The hosts speak the forecast plainly and use natural phrases for market timing, with an explicit date for a reported close. The snapshot retains provider sources and timestamps. Started editions retain their saved writer and audit prompts.

To select the market lead automatically, supply `markets.analysis` with the same `as_of` instant as `markets`, a `benchmark` with `name` and `move_pct`, and `movers` with `name`, `move_pct`, and `source`. Optional fields on a mover are `sector`, a sourced `catalyst` with `summary` and `source`, `reported_index_driver` for a documented index drag or lift, and `contribution_pp` for its verified index contribution in percentage points. Include `sectors` with `name`, `move_pct`, and `source` if you have matching sector or fund observations. Enter a catalyst as a short clause that follows “after,” and keep it specific to the company the source discusses.

The intake check compares moves from the same session. It looks for sector breadth, uses available index-impact evidence, and selects up to two sourced examples. A large isolated mover can qualify as a standout, and a quiet snapshot can pass through with general direction. The result becomes the `markets.lead` seen by the writer and audit before recording. The input still comes from your market-data source. For editorial control, a supplied `markets.lead` takes precedence over analysis. Saved editions use the lead already in their source snapshot.

```json
{
  "profile": "document",
  "episode_id": "reading-notes",
  "document_path": "/path/to/reading-notes.md",
  "document_title": "Reading notes",
  "allow_source_in_writer": true
}
```

Document inputs support Markdown, text, and PDFs with extractable text. Install `pypdf` for PDFs. Use a new `episode_id` for a different document or edition on the same day. Both profiles save their verified source before drafting and use it on retries. The newsletter archive is `output_dir/newsletter/DATE`. Document episodes use `output_dir/document/DATE/EPISODE_ID`.

### Add live weather and markets

`live_context.py` writes the dated snapshot above from public data, with no API keys. Copy `context.example.json`, set your place and coordinates, and put a contact in `user_agent`, as the National Weather Service asks.

```json
{
  "timezone": "America/Los_Angeles",
  "user_agent": "my-daily-briefing (you@example.com)",
  "weather": {"place": "Seattle", "latitude": 47.6062, "longitude": -122.3321},
  "markets": true
}
```

Run it just before `podcast.py run`, writing to the `newsletter_context` path from your newsletter config:

```sh
python3 live_context.py context.json /path/to/dated-weather-and-markets.json
python3 podcast.py run newsletter-config.json
```

What it collects:

- **Weather.** The [National Weather Service API](https://www.weather.gov/documentation/services-web-api) forecast for your coordinates (US only). It is used only if issued on the edition day. Leave out `weather` to skip it.
- **Markets.** Yahoo Finance quotes for the four headline indexes, 12 sector funds with their largest stocks, 14 theme funds (cybersecurity, chips, quantum, biotech and others), and five signals: the VIX, the 10-year Treasury yield, crude oil, gold and Bitcoin. Before 9:30 a.m. Eastern it reports the last close with its date. During trading it reports the time and the minutes since the open. Quotes from a different moment are dropped. The sector moves feed the engine's [automatic market lead](#newsletter-and-document-episodes), so the hosts can say “chip stocks are leading” with examples.
- **Fallback.** If Yahoo does not answer within 10 seconds, it reports the most recent close shared by the S&P 500, Nasdaq and Dow series on [FRED](https://fred.stlouisfed.org/series/SP500). The reason is written to `notes` in the output file.

Override any list under `markets`. The first index is the benchmark. Keep groups to 20 and their stocks to 40 in total:

```json
"markets": {
  "indexes": [["S&P 500", "^GSPC"], ["Nasdaq Composite", "^IXIC"]],
  "signals": [["10-year Treasury yield", "^TNX", "yield"], ["Bitcoin", "BTC-USD", "crypto"]],
  "groups": {"Chip stocks": ["SOXX", [["Nvidia", "NVDA"], ["AMD", "AMD"]]]},
  "themes": [["Cybersecurity", "CIBR"], ["Quantum computing", "QTUM"]]
}
```

Set `"markets": false` to skip markets. Yahoo's quote endpoint is unofficial, and some quotes run 10 to 15 minutes behind. Each quote's own timestamp sets the time the hosts say.

Set `allow_source_in_writer` only when you intend to send the source to the configured text writer for drafting and audit. A loopback endpoint can use a remote provider. Voice synthesis runs locally.

## Host introductions and pronunciation

Start with two short, consecutive introductions, one per host. For example, “Hi, I’m Sam.” followed by “And I’m Morgan.” For research and document episodes, use “Today” or “In this episode” to preview the specific topics in the third turn. The daily writer and the review workflow both check the opening and require a direct question that names the other host. Use names at natural handoffs, especially when asking for an example.

Start the preview with a plain-language problem. Explain what a key system, component, benchmark, dataset, or unfamiliar acronym does or measures before or as you first name it. The daily writer receives this instruction, and its separate audit checks the explanations before recording. Apply the same check by ear when reviewing edited dialogue.

Spell `arXiv` in the transcript. Both voices render it as “archive” without adding a pronunciation announcement. The renderer reads `AI` as two letters and uses a reviewed speech spelling for `cryptography`. To remember a confirmed correction, choose a local JSON file and set its path in the `pronunciations` field in `config.json`.

```sh
python3 pronunciation.py set /path/to/pronunciations.json "Tiago" "tee AH go"
python3 podcast.py rerecord config.json --date YYYY-MM-DD
```

Use the spelling appropriate to the particular person. The two voices apply the dictionary at synthesis time. The original transcript keeps its spelling. A dictionary change produces a new recording revision even when the script is identical. An audio-level pass does not check pronunciation. Listen to uncertain words before saving a correction.

## Render a finished script

Start every new turn with its speaker label. With `--named-hosts`, use `Genie:` and `Samantha:`. Genie uses Woof Juno and Samantha uses Kokoro `af_bella`. The generic mode casts by the total number of words. Run with the model paths configured as above.

For fixed legacy configurations without `casting`, `host_names` changes the spoken names attached to the two original labels. Set `PODCAST_WOOF_DIR`, `PODCAST_JUNO_PROFILE` and `PODCAST_KOKORO_RENDER` to the local paths. Install Node for Kokoro, or set `PODCAST_NODE`. Set `PODCAST_FFMPEG` and `PODCAST_FFPROBE` when those executables are outside the PATH.

```sh
python3 render.py dialogue.txt episode.mp3 --named-hosts
python3 render.py dialogue.txt preview.mp3 --named-hosts --preview-turns 4
```

The selected cast and finished script are saved with the episode. Identical audio on a fresh render depends on the voice engine, its sampling behavior, and the installed model and runtime. Edition receipts retain the script and MP3 hashes so saved editions can be verified.

## Edit and re-record an episode

```sh
python3 podcast.py edit config.json --date YYYY-MM-DD
python3 podcast.py rerecord config.json --date YYYY-MM-DD
python3 podcast.py export config.json --date YYYY-MM-DD --revision REVISION_ID --reviewed --output episode.mp3
```

The edit command creates a separate `review/script.txt` from the original episode or the settled writer draft. It opens `VISUAL` or `EDITOR` when configured and prints the path. Edit the dialogue in place and keep the `Genie:` and `Samantha:` labels. Re-recording uses the local voices and returns a revision ID and MP3 path. Save your edits and run it again to keep another version. The original episode and any previous revisions are preserved.

Each revision has a script and audio fingerprint. Listen to the revision and fact-check any changed wording before using `--reviewed`. The edit and re-record commands use no text-generation or audit service. Omit `--revision` and `--reviewed` to export the original episode.

### Reuse unchanged turns

For a cast-enabled episode, set `audio_reuse_manifest` to an absolute path to a local JSON file with a `files` object mapping absolute runtime file paths to SHA-256 hashes. Pin the launcher and, for a Python worker, invoke and pin its script by absolute path. The bundled adapter also requires its configuration and the model, voice, and tool files it names for the selected cast. Include any remaining dependencies that affect the audio, such as a custom adapter's model files. Verify and update the manifest when you update the runtime.

The first recording fills a bounded, private cache for that episode. Re-recording reuses a WAV only when the voice, spoken text after pronunciation rules, and verified runtime match. Changed turns render again. The workflow assembles a new MP3 and runs the same audio checks. Older episodes can fill the cache on a fresh re-record.

## Check audio before sharing

The daily runner and the re-record command measure the final encoded MP3 before marking it ready. The export command measures the exact copy it is about to save and returns a nonzero status on failure. Check any standalone recording with `python3 audio_levels.py episode.mp3`.

The default policy accepts integrated loudness from -26 to -14 LUFS and true peak at or below -0.5 dBTP. It flags silence of 2 seconds or more below -45 dBFS and a drop of 10 dB or more lasting at least 15 one-second RMS windows relative to a typical louder passage. Timestamps in the level report help locate the issue. These defaults screen this renderer's speech output. Listen for pronunciation, pacing and conversation quality before uploading an MP3.

## Schedule

See [macOS scheduling](launchd/README.md). One command writes the daily jobs, and `--context` and `--feed` add the weather and markets refresh and the feed.

## Deliver to your phone with a private feed

`feed.py` turns finished episodes into a podcast RSS feed. It adds an episode only after `podcast.py check` verifies its script, receipt and MP3 hashes. It keeps the last 14 days. The feed carries `itunes:block` so directories do not list it.

1. Copy `feed.example.json` and set `podcast_config`, `feed_dir` and `base_url`.
2. Publish after each scheduled run, and keep the server running:

   ```sh
   python3 feed.py publish feed.json
   ```

   ```sh
   python3 feed.py serve feed.json
   ```

   `serve` keeps running in the foreground; the scheduler below runs it for you. The server listens on `127.0.0.1` only. It serves `feed.xml` and the episode files, with byte ranges for podcast apps, and nothing else.
3. Put it on a private address. With [Tailscale Serve](https://tailscale.com/kb/1312/serve), only devices signed in to your tailnet can reach it:

   ```sh
   tailscale serve --bg --https=443 --set-path /briefing http://127.0.0.1:35590
   ```

   Set `base_url` to `https://<machine>.<tailnet>.ts.net/briefing` and `path_prefix` to `/briefing`. Leave Funnel off. To use a static web host instead, upload `feed_dir` after each publish. Anyone with that URL can then listen.
4. On your phone, in Apple Podcasts, open **Library**, choose **Follow a Show by URL**, and paste `<base_url>/feed.xml`. The phone needs Tailscale connected when it fetches new episodes. Other podcast apps have the same option.

To share with friends, invite them to your tailnet or use an invite-only podcast host ([Apple's private RSS guide](https://podcasters.apple.com/support/5108-how-apple-podcasts-distributes-your-shows-to-listeners)). Credit **Voice by Underdog Woof (underdog.ai)** in any episode that uses Juno.

## Verify

```sh
python3 -m unittest discover -s tests -v
```

Install NumPy in the Python that runs the tests. The suite is tested with Python 3.14. The tests use synthetic input and stub external calls. For a real voice check, use two independent preview outputs and compare their checksums on the same host.
