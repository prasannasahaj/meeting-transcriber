# Meeting Summary Prompt

Use this prompt in a Claude Code session to summarize a transcript.

---

**Copy and paste the following into Claude Code:**

```
Please read and summarize the meeting transcript at [TRANSCRIPT_PATH].

Analyze the transcript and produce:

1. **Meeting Summary** — 3-5 bullet points of key topics discussed

2. **Speaker Identification**
   - Identify distinct speakers based on context clues (role references, name mentions, conversation patterns)
   - Label them as Speaker 1, Speaker 2, etc. or by name if mentioned
   - Note their likely role if inferable

3. **Action Items**
   - List any commitments, tasks, or follow-ups mentioned
   - Attribute to the relevant speaker where possible

4. **Key Decisions**
   - Any decisions that were made or agreed upon

5. **Open Questions / Parking Lot**
   - Topics raised but not resolved

Save the summary as a new file next to the transcript (e.g., summary.md).
```

Replace `[TRANSCRIPT_PATH]` with the actual path printed when the transcriber stops.
