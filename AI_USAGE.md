# AI_USAGE.md

## Tool used
Claude (Anthropic), used as the primary development collaborator inside an
agentic coding environment with a real filesystem, shell, and the ability
to run the code it wrote — not just a chat window pasting snippets. It
read the assignment PDF and the actual `expenses_export.csv` data directly,
wrote every file in this repo, ran the importer against the real file
repeatedly, and iterated based on what actually happened when it ran (not
just what it expected to happen).

## How it was directed
Rather than one big "build me the app" prompt, the work was broken into a
sequence roughly matching the commit history:
1. Read the assignment PDF and the raw spreadsheet cell-by-cell (not a
   pre-cleaned CSV) to build a first-hand catalog of every data problem,
   before writing any schema.
2. Design the relational schema around the *hardest* requirement first
   (time-boxed membership + a traceable per-expense ledger), since
   retrofitting that onto a naive schema later would be expensive.
3. Build the split-calculation and balance engines as pure, independently
   testable functions before wiring them into any API route.
4. Write the importer, then **immediately run it against the real CSV** and
   print every anomaly row — not just write it and assume it's correct.
5. Manually re-derive some of the balances by hand against the printed
   ledger to sanity-check the engine (e.g. confirming Rohan's ledger line
   items summed exactly to his displayed balance).
6. Only then build the frontend and write the docs, so the docs describe
   what was actually built and actually tested, not what was planned.

Example real prompts used to direct the work (paraphrased):
- "Read the xlsx file's raw cells with openpyxl, don't trust a hand-cleaned
  CSV — I need to see exactly what's actually in the spreadsheet."
- "Run the importer against the real file and print every anomaly with its
  row number so I can check it against the data myself before building
  anything on top of it."
- "The duplicate check only compares same payer — check whether the
  Thalassa dinner rows (different payer, different amount) actually get
  caught, and if not, fix the algorithm, don't just leave a comment about
  it."

## Concrete cases where the AI got something wrong

**1. Duplicate detection missed the "logged by two different people"
case.** The first version of the duplicate-detection logic only compared
rows with the *same payer* on the same date. It correctly caught the
exact-duplicate "Marina Bites" rows (same payer, Dev, both times) but
completely missed "Dinner at Thalassa" (Aisha, ₹2,400) vs. "Thalassa
dinner" (Rohan, ₹2,450) — the exact scenario the assignment brief calls
out by name ("if two people logged the same dinner with different
amounts"). This was caught by deliberately checking the anomaly report
output against the raw CSV row-by-row rather than trusting that "duplicate
detection" was a solved problem once it ran without errors. Fixed by
broadening the match to also trigger on same-date + overlapping
participants + significant description-word overlap, regardless of payer
or amount.

**2. Static file path broke depending on working directory.** The FastAPI
app originally mounted the frontend with `StaticFiles(directory="frontend")`
— a relative path. It worked when tested from one directory and crashed on
startup (`RuntimeError: Directory 'frontend' does not exist`) when the
server was started from a different working directory. This is a classic
"works on my machine" bug. Caught immediately because the server was
actually started and hit with real HTTP requests as a verification step,
not just assumed to work because the code looked reasonable. Fixed by
deriving the path from the module's own file location instead of the
process's current working directory.

**3. Missed the assignment's own explicit prompt about negative amounts.**
The first importer version processed the "Parasailing refund" (-$30) row
without any special handling — it happened to produce mathematically
correct balances (a negative amount split negatively nets out correctly),
so it didn't crash or produce wrong numbers. But the assignment brief
explicitly poses "Is a negative amount an error or a refund?" as one of the
exact questions the importer is expected to answer *out loud*, and the
original code answered it silently by doing nothing distinctive with it —
which fails the "surface it to the user" requirement even though the math
was fine. Caught on a re-read of the brief against the anomaly type list
before writing SCOPE.md, when it became clear "negative amount" wasn't its
own logged anomaly type. Fixed by adding explicit `negative_amount`
detection and logging, even though no numeric behavior needed to change.

**4. `resolution.py` initially assumed it could just re-call the main
import loop for a single row.** The first sketch of the approval workflow
tried to reuse the entire per-row processing loop from `importer.py` by
extracting a single row and looping the CSV `DictReader` logic around it.
This didn't actually work as written — the main loop's control flow
depends on shared per-batch state (the running list of already-seen
expenses for duplicate detection, in particular) that doesn't make sense
for approving one row in isolation. Rather than forcing that fit, the
approach was changed to a deliberately simpler, self-contained
resolution path that handles the specific anomaly shapes that occur in
this dataset — documented as an explicit simplification in `DECISIONS.md`
(#9) rather than left as a silent shortcut.

## What was *not* delegated to the AI
Every file was read back and the importer was re-run against the real data
after each change described above — the fixes weren't accepted on the
AI's say-so that they were correct, but because re-running the import and
reading the printed anomaly list confirmed the specific rows that had been
wrong were now handled the way the brief actually asks for.
