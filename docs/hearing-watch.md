# Closed-door hearing watch

Status: concept. Nothing here is built yet.

A closed or classified hearing leaves no public transcript. What the public learns arrives later and in pieces: members' statements afterwards, interview transcripts released weeks on, court filings, corporate disclosures. Hearing watch lets the Daily Briefing handle that pattern on purpose:

- **Before the hearing**, the hosts set out the questions that matter. Each question comes from the dated public record.
- **For two weeks afterwards**, the briefing records which of those questions get answered in public, who answered, and where.

## Workflow

1. **Detect.** A newsletter item in the day's verified source packet announces a closed-door hearing or briefing and names the committee, the witness and the date. An event that isn't in the packet doesn't start a watch.
2. **Collect the record.** Gather the dated public facts about the witness and the subject from the archived newsletters of the previous 14 days. Keep every fact with the newsletter it came from.
3. **Draft the questions.** Write five to eight questions. Each one must name the facts that leave it open, such as a contradiction between two accounts, a commitment nobody has disclosed, or a missing number. A question with no supporting fact is dropped. The same independent audit that checks the dialogue checks the questions (PASS, or HOLD with corrections).
4. **Preview.** On the day before the hearing, or the morning of it, the hosts give a short "what to watch" segment built from those questions.
5. **Track.** Each morning for 14 days, match new source items against the open questions. Mark each one answered, partly answered or still open, and attach the item that changed its status. When a status changes, the hosts give a one-line follow-up.
6. **Close.** The watch ends after 14 days, or earlier if every question is resolved. The last follow-up summarizes what was learned and what stayed behind closed doors.

## Data

One file per watch, `watch.json`:

```json
{
  "event": {"committee": "...", "witness": "...", "date": "YYYY-MM-DD", "closed": true,
            "sources": ["newsletter item id"]},
  "questions": [
    {"id": "q1", "text": "...", "because": ["newsletter item id"],
     "status": "open | partly | answered",
     "evidence": [{"date": "YYYY-MM-DD", "source": "newsletter item id", "summary": "..."}]}
  ],
  "closes_on": "YYYY-MM-DD"
}
```

## Rules

- Report only what has become public, and say who made it public. Never guess at what was said in the room.
- Pass on a claim from an anonymous source only when the newsletter itself attributes it, and keep that attribution.
- Word questions neutrally. Ask what someone knew and when, and what was or wasn't disclosed. Never presume the answer.
- Keep the watch to the public-interest subject of the hearing. Leave out personal matters unless they are the documented subject.

## Example (December 2026)

Newsletters on December 7 to 9, 2026 reported that Nvidia CEO Jensen Huang would appear before the House Intelligence Committee in closed session on December 10. A watch drafted from that coverage would have asked:

- **Megaspeed.** When did Nvidia first see signs that Megaspeed was diverting chips to China, and what did it do about them? Reporting says Huang told senators he didn't believe Megaspeed was diverting chips. Days later, a Justice Department indictment alleged that it was.
- **Chinese intelligence ties.** What did Nvidia know about the reported links between Chinese intelligence officials and Megaspeed, and did it tell US authorities?
- **The 2020 agreement with Beijing.** What exactly did Nvidia promise China's market regulator in 2020? Are those promises still in force, and why weren't they disclosed to the US government sooner? Released interview transcripts show Nvidia's general counsel acknowledging the agreement.
- **Correcting the record.** Will Huang correct or add to his earlier "I do not recall" answers? Coverage also pointed to places where his account and his general counsel's differed.
- **Disclosure.** Does the Megaspeed relationship require related-party disclosure? Reporting tied that question to Nvidia's delayed quarterly filing.
- **End-use controls.** How does Nvidia check where its chips end up once they pass through server makers and resellers, and how many chips sold toward Megaspeed can't be accounted for?
- **Compliance.** Why is Nvidia only now hiring a chief compliance officer, a role AMD has had since 2022, and what will that role change?

Sources: Morning Brew, Tech Brew, Brew Markets, The Rundown AI and TLDR. Their December 7 to 9, 2026 issues cite the Justice Department, released House interview transcripts, CBS and the New York Times.
