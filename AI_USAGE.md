# AI Usage

## Tool used
- GitHub Copilot, from the terminal.

## How I used it
- I used Copilot to understand both assignments and chose Assignment A.
- I asked it to keep the build strictly within the spec in `assignment-a-data/README.md`
  (no dashboard or extra features), because I have misread problem statements before.
- Copilot wrote most of the code and tests in `solution/`, under my direction.
- I set one rule myself from the start: the customer's name and phone number must
  never be stored. The design follows from that: an HMAC-hashed phone plus its last 4 digits.

## What I did myself
- Asked Copilot to explain every part: the architecture, each module, and why each
  choice was made (HMAC for the phone, append-only events, one transaction per file,
  file-hash skipping for idempotency). I can walk through and change the code.
- Ran the pipeline and tests myself:
  - 57 tests pass (`pytest`)
  - re-running ingest gives the same reports
  - loading drop by drop gives the same output as loading everything at once
  - a different `AU_PII_KEY` is refused
- Wrote `SUBMISSION.md` with Copilot's help, keeping it short and simple.

## Limits
- I did not write most of the code line by line. I understand how it works and
  why, and I am ready to extend it live in the interview.
