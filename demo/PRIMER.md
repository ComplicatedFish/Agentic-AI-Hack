# CareLoop: the 3-minute demo

The story in one line: **Maya's mom is about to run out of a blood thinner because of a fax-number mix-up. CareLoop remembers every call and letter, spots the conflict, keeps Maya from repeating the mistake, and learns when she corrects it.**

## Before you go on stage (10 minutes ahead)

1. Stop any running server first. Cognee's graph DB allows only one process, and `run.sh --seed` stops the server itself.
2. Run `./run.sh --seed`. Wait for `rules: 6 open items` and the Uvicorn line. Seeding with real Cognee takes about 30 s.
3. Check `curl -s localhost:8100/healthz`. You want `"memory":"cognee"` and `"anthropic":true`. Also `"whatsapp":true` if Ruth's phone is in the demo.
4. Open the app on the laptop. For voice, use `http://localhost:8100` through `ssh -L 8100:localhost:8100 …`, or the `scripts/tunnel.sh` URL. The mic needs localhost or HTTPS.
5. Open the app in a clean state. Menu (⋯) → **New chat**. If onboarding shows, click **Explore with sample data**.
6. Warm-up: ask one throwaway question, so the first Cognee and Claude call isn't on stage. Then **New chat** again.
7. Keep Ruth's phone (the WhatsApp sandbox number) unlocked next to you, if you use it.
8. Keep this card open in another window. Paste the long call sentence; don't type it.

## The script (about 3:00)

**0:00 to 0:20, the hook (no clicks).**
"My grandmother's blood thinner was denied. The fix was buried in two phone calls, a letter and a pill bottle. They disagreed about one fax number, and the paperwork went to the wrong one. CareLoop is a memory for the family caregiver."

**0:20 to 0:55, ask what's open.** Type **What's unresolved for Mom?**
- Point at the appeal due **Thu Dec 17** and the pills running out **Sat Dec 19**, before the decision (about **Dec 22**).
- Point at the **two fax numbers** with their sources. "It doesn't pick one. It shows both."
- Click **Why?** The two numbers sit side by side in red, each with its source and date. "Every claim has a source. This comes from Cognee recall, not from the model's imagination."

**0:55 to 1:30, the safety gate.** Type **Draft the re-fax request**.
- The draft lists every number with its source. The conflicting ones are red.
- Click **Approve**. It's blocked until **I checked these numbers** is ticked. "Our first version auto-sent this, to the wrong number. That's why nothing leaves without Approve." (Optional: ask **Why do you require approval?** It answers from our own build history in Cognee, an Entire checkpoint.)
- Tick it, approve, and show the **fax PDF** and the **calendar follow-up** links.

**1:30 to 2:20, the correction (the money shot).** Paste:
> Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today.
- The confirm card shows **what each fact replaces**. Click **Looks right, save**.
- "Here's what changed": two superseded, two added, conflict **resolved**. "It forgot the old memory and learned the new one."
- Ask **What's the appeal fax number?** Answer: **1-800-555-0142 only**. The old number is in Why → History, not in the answer.
- If you have 15 s: run `scripts/restart.sh` in a terminal, then ask again. Same answer. "Memory survives a restart."

**2:20 to 2:45, Ruth.** Type **Remind Ruth** and approve. WhatsApp gets "Hi Ruth, Maya has a reminder for you." "No health details ever go to her phone." Or use voice: tap **Talk**, say "Remind Mom in two minutes to take her pills", and approve. Then flip to **Ruth's view**: big text, one thing at a time.

**2:45 to 3:00, close.** Ask **Can she take half a pill?** You get "I can't advise on that." "Logistics only, never medical advice. Cognee remembers, Claude explains, Maya approves."

## If something goes wrong

| Symptom | Do this |
|---|---|
| Seed fails with `Could not set lock on file … .lbug` | Another CareLoop process holds Cognee's graph DB. Run `pkill -f "uvicorn app.main:app"`, then `./run.sh --seed` again. |
| Answer says "can't reach CareLoop's memory" | Cognee recall failed (check the LLM key or the network). Check `out/server.log`. Restart with `scripts/restart.sh`. |
| An answer is slow | Real Cognee and Claude take 5 to 15 s. Keep talking through the story while the shimmer shows. |
| The fax answer still shows 0100 | You skipped **Looks right, save** on the call card. Save it, then ask again. |
| Voice doesn't start | You're not on localhost or HTTPS, or `DEEPGRAM_API_KEY` is missing (see `out/voice.log`). Skip voice and type. |
| WhatsApp doesn't arrive | Sandbox not joined, or Twilio isn't set. The in-app preview shows the exact message; show that instead. |
| Need a clean slate mid-demo | Menu (⋯) → **New chat** clears the thread only. `./run.sh --seed` resets everything (takes about 30 s). |

## Lines worth landing

- "Every number in an answer comes from a source we can show you."
- "When two sources disagree, CareLoop shows both. It doesn't guess."
- "Nothing goes out without Maya's approval. We learned that the hard way, and it's in the commit history."
- "Correct it once and it stays corrected, even after a restart."
