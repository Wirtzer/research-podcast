# Research Podcast

Turn the day's top research paper, your morning newsletter roundup, or a document into a two-host podcast. A configured loopback text writer drafts the script and makes a separate source-audit request. The two local voices synthesize the audio. The final MP3 is ready for listening and selective sharing.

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

### Voice models and credits

Zoey and Easton use Phonon. Alba uses Pocket TTS. Juno’s credit in the Daily Briefing sample is [Voice by Underdog Woof](https://underdog.ai/).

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

The newsletter profile verifies the finalized morning synopsis and topic map against a completed producer run. After the hosts introduce themselves, the opening gives the Pacific edition date and says “And this is your Daily Briefing.” A short thematic preview leads into the local day-ahead forecast and market direction. The hosts summarize the roundup in order and explain each essay’s argument with supporting details. The audit sends generic caveats and invented skepticism back for revision. Significant allegations, proposals, and uncertainty stay attributed in the relevant sentence.

Supply verified weather and markets in a dated JSON snapshot. Use `weather.kind: "forecast"` for an edition-day local forecast. Include conditions, the expected high, and rain details when available. Keep the provider's time and timezone in `as_of`. An observation or missing forecast is treated as forecast unavailable.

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

## Schedule and share

See [macOS scheduling](launchd/README.md) for native run and verification jobs. Keep the daily listening folder private. After listening, upload selected files to an invite-only podcast host and share the subscriber-specific RSS links. Friends can follow a private feed from the Library in Apple Podcasts using **Follow a Show by URL**. Include **Voice by Underdog Woof (underdog.ai)** in the episode description and observe the voice license. The repository contains no feed credentials or automatic uploads.

[Apple's private RSS guide](https://podcasters.apple.com/support/5108-how-apple-podcasts-distributes-your-shows-to-listeners)

## Verify

```sh
python3 -m unittest discover -s tests -v
```

The tests use synthetic input and stub external calls. For a real voice check, use two independent preview outputs and compare their checksums on the same host.
