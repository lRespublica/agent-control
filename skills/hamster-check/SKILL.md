---
name: hamster-check
description: Required when the dispatcher accepts a report on a feature listed under `gated` in the control settings; optional for any other report about what a person sees or clicks — a subagent playing a non-technical user who only wants the program to work and not get in the way reads the feature step by step and gives a verdict. "/hamster-check", "пользователь-хомячок", "покажи хомячку", "проверь глазами пользователя".
---

# Hamster check: would an ordinary person put up with this

The dispatcher and the sessions know how the program works, so they stop seeing what it does to a person
at the keyboard. One fresh subagent that knows nothing reads the feature and reacts.

**It is a filter, not proof.** It sees only what you describe, so it cannot catch what the description
leaves out, and it does not replace the run on the real product. "Нормально" is a condition of acceptance,
never the reason for it.
**What it is not:** proof that the feature is comfortable. The proof is the recording and the path
stated as facts; the skill is one cheap reader on top of them. If this skill fails or misleads, tell the dispatcher session.

1. **Required** only when accepting a report on a feature listed under `gated` in the control settings
   (`python3 <control>/ctl.py setting gated`). For anything else a person sees, clicks or waits for: the
   dispatcher's choice. Not for code-only work.
2. **Write the path** to a file in your scratchpad, numbered steps, as plain facts in the order a
   person meets them. When a screen recording with its event tape exists (frame by time),
   write the path from the recording, not from the report's retelling; otherwise from the report and
   its screenshots:
   - what the person does, and what then appears on the screen, **including what appears by itself**:
     a window that opens or comes to the front, a notification, a sound;
   - at every step, what the person may be busy with at that moment (typing elsewhere, away, watching);
   - every wait as a number of seconds, and what is on the screen during it;
   - the exact words on buttons, titles and messages, quoted;
   - what the person must do for the thing to go on, and what happens if they do nothing.
   - leftovers of a test stand visible in a screenshot (a wrong job title, unfilled `{{…}}`), named as
     such in one line, or the hamster builds its verdict on them;
   No judgement ("удобно", "просто"), no explanation of why, no internal names, no defect names. Do not
   leave a step out because it looks unimportant: the missing step is the one that annoys.
3. **One call**: `general-purpose` agent, `model: opus`. Prompt: the path file, the screenshot paths with
   the step each belongs to, then the full text of `role.md` beside this file **last**.
   Nothing else: no code, no opinion of yours, no "we fixed X".
4. **Read the answer for fakery before believing it.** Distrust it and run once more if it: uses
   technical or designer words; explains why the program behaves so; proposes a fix; is an even, polite
   list where every problem weighs the same; ends "нормально" after describing friction; never loses
   patience, misreads anything or blames itself; says nothing about a wait or a window that appeared.
5. **The verdict gates the report.** `не нормально` → the report is not accepted; the session fixes the
   behaviour, not the description, and the check runs again on the new path. "Чего мне не сказали" that
   the report cannot answer goes back to the session as a question before any verdict counts.
   A verdict is void if the path does not say, per step, what appears by itself and what the person
   may be busy with, or gives a wait without its seconds and what is seen meanwhile: complete the path.
6. **Record** with the acceptance: verdict, date, the path file and screenshots shown, the hamster's
   "главное" line.

| Mistake | Instead |
|---|---|
| Describing what the feature is for | Describe what happens on the screen, second by second |
| "The form window is shown to the person" | "A window with the form opens on top of whatever the person was doing" |
| Rewording the path until the verdict is "нормально" | The behaviour changes, then the path |
| Telling the hamster what was fixed or what to look at | Path, pictures, role; nothing else |

Tried once on real cases (kept with the install that ran it, not here): on seven old defects the role and a plain
assistant each found 18 of 19 known problems, so the path does the finding; the role adds a single
"главное" and less noise (2 stray complaints against 7). A fixed dialog got "нормально", its old version
did not. A "нормально" was never seen on a path with screenshots.
