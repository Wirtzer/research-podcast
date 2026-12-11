# macOS scheduling

Use a LaunchAgent or a dedicated service account with read access to finalized paper packets and model assets. Keep paths and runtime credentials in owner-only local configuration. Run these commands from a test configuration before enrolling the schedule.

```sh
python3 launchd/make-jobs.py /path/to/python /path/to/config.json /path/to/job-definitions
```

The generator writes a `run` and a `check` definition and leaves the scheduler untouched. For a Daily Briefing, add the weather and markets refresh and the private feed:

```sh
python3 launchd/make-jobs.py /path/to/python /path/to/newsletter-config.json /path/to/job-definitions \
  --context /path/to/context.json --feed /path/to/feed.json
```

`--context` adds a job two minutes before each run that writes `live_context.py` output to the config's `newsletter_context` path. `--feed` adds a publish job after each run and the check, plus a feed server that launchd keeps running. That makes five definitions: `run`, `check`, `context`, `feed` and `feed-server`.

To enroll them for your user, copy them to `~/Library/LaunchAgents` and load each one:

```sh
cp /path/to/job-definitions/*.plist ~/Library/LaunchAgents/
for job in ~/Library/LaunchAgents/local.research-podcast.*.plist; do launchctl bootstrap gui/$(id -u) "$job"; done
```

Confirm with `launchctl print gui/$(id -u)/local.research-podcast.feed-server`, then set up [Tailscale Serve](../README.md#deliver-to-your-phone-with-a-private-feed). LaunchAgents run while you are logged in; for a machine nobody logs in to, install them as LaunchDaemons with a `UserName` key instead. Use `--launcher /path/to/owner-wrapper` if model paths and credentials need to be loaded before execution. That wrapper receives the complete command as arguments and should end with `exec "$@"`. Keep its secrets outside the repository and the generated plists.

- Set `ProgramArguments` to the installed Python, the absolute path to `podcast.py`, `run`, and the absolute configuration path. Schedule an initial and a bounded late-input attempt after the source's release deadline. For a Pacific Time system with a source deadline of 08:00, 08:35 and 09:05 are examples. Use matching system and packet time zones.
- Separately schedule `podcast.py check CONFIG` after both attempts can finish. Alert using your existing supervisor when it exits nonzero or its observation is missing. It checks the date and verifies the script and MP3 hashes. The command's return code alone cannot detect that the checker itself never ran.
- Before installing, test a valid and a missing-packet day and a renderer failure on an isolated output path. Verify both scheduler registrations, the output and the monitor's failure and recovery behavior.
- To roll back, run `launchctl bootout gui/$(id -u)/LABEL` for each generated job and restore their prior launcher definitions if replacing an existing schedule. Keep the episode and intent records for reconciliation.
