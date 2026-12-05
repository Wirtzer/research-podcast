# Research Podcast

Turn the day's top research paper into a two-host podcast. A configured loopback text writer drafts the script and makes a separate source-audit request. The two local voices synthesize the audio. The final MP3 is ready for listening and selective sharing.

## Run

1. Supply a finalized paper packet as `paper-packets/YYYY-MM-DD.json` with string fields `date`, `id`, `title`, `url` and `text`. The URL must be the canonical public arXiv abstract URL and the text must be the extracted paper. For an existing compatible Genie/OpenClaw digest, replace `paper_dir` with a `source_command` array of the form `["python3", "/path/to/digest_source.py", "/path/to/openclaw"]`. The runner appends the date. Install `pypdf` in the adapter's Python. The adapter reads the producer's verified release and checks the rank-one PDF against its hash.
2. Copy `config.example.json` to `config.json` and fill in the paths and local writer model. Configure the loopback endpoint separately. If it needs authentication, supply `PODCAST_WRITER_TOKEN` through your local credential setup.
3. Install NumPy in the renderer's Python. Provide local Underdog Woof weights and a compatible Juno profile, plus a local Kokoro batch renderer for `af_bella`. Set `PODCAST_WOOF_DIR`, `PODCAST_JUNO_PROFILE` and `PODCAST_KOKORO_RENDER` to their absolute paths. The Juno profile provides `verify_model_contract(model_dir)` and `render(tts, text, rng, sample_rate, pause_s, seed)`. The Kokoro runner accepts `--in JOBS.json --out-dir DIR` and emits one mono 24 kHz PCM WAV per job ID. No model weights or third-party voice runtimes are bundled. Install Node and FFmpeg with FFprobe, or set `PODCAST_NODE`, `PODCAST_FFMPEG` and `PODCAST_FFPROBE`.

```sh
python3 podcast.py run config.json
python3 podcast.py check config.json
```

The runner selects today's Pacific date by default. Use `--date YYYY-MM-DD` for an explicit date. Look for `ready/script.txt`, `ready/episode.mp3` and `ready/receipt.json` under that date's output directory. The runner holds an unresolved writing or audit attempt for inspection. An audio retry reuses the completed script and audit. Keep the intent and receipt files when investigating failures.

## Render a finished script

Start every new turn with its speaker label. With `--named-hosts`, use `Genie:` and `Samantha:`. Genie uses Woof Juno and Samantha uses Kokoro `af_bella`. The generic mode casts by the total number of words. Run with the model paths configured as above.

```sh
python3 render.py dialogue.txt episode.mp3 --named-hosts
python3 render.py dialogue.txt preview.mp3 --named-hosts --preview-turns 4
```

Audio settings and random seeds are fixed. Reproducibility depends on keeping the models and runtimes fixed as well. The script-writing and auditing stages call a language model and their first outputs can vary. Edition receipts retain the script and audio hashes.

## Schedule and share

See [macOS scheduling](launchd/README.md) for native run and verification jobs. Keep the daily listening folder private. After listening, upload selected files to an invite-only podcast host and share the subscriber-specific RSS links. Friends can follow a private feed from the Library in Apple Podcasts using **Follow a Show by URL**. Include **Voice by Underdog Woof (underdog.ai)** in the episode description and observe the voice license. The repository contains no feed credentials or automatic uploads.

[Apple's private RSS guide](https://podcasters.apple.com/support/5108-how-apple-podcasts-distributes-your-shows-to-listeners)

## Verify

```sh
python3 -m unittest discover -s tests -v
```

The tests use synthetic input and stub external calls. For a real voice check, use two independent preview outputs and compare their checksums on the same host.
