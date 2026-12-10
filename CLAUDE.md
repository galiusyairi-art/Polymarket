# Polybot

## Version numbers
The header shows the number in `polybot/VERSION`. Bump it in every change that gets pushed,
in this sequence: 1.1 → 1.11 → 1.12 → 1.13 → … (the owner's choice). Mention the new number
when telling the owner to deploy.

## Working with the owner (standing rules, set by the owner)
- Always answer in Hebrew. Summaries as a numbered list.
- Never propose an idea of your own unchecked: check it first with a team of expert subagents
  (and a "chaos" researcher who argues against it), without being asked, even if it takes longer.
  When the owner says "if the team approves, do it; if not, not", follow the team's verdict.
- Research on real data first, then fix. Don't jump to fixes.
- Anything that changes how real money trades needs the owner's explicit confirmation.
- Things to test go in as a research card (shadow first, rules for the verdict set beforehand),
  not straight into live trading.
- Never ask for secrets in chat; the owner must not paste keys there.
- The current state, what is open and what waits on a decision: `STATUS.md`. Keep it up to date
  when a decision is made or a card's verdict arrives.

## Live data (read only)
`GET https://polybot-galius.fly.dev/api/research/live`, with the key in the `X-Research-Token`
header. The environment's network secret adds it, in a session started after it was saved.
Server side the key is the Fly secret `RESEARCH_READ_TOKEN`; without it the route answers 503.
- no parameters: the list of tables;
- `?view=brain` / `?view=maker`: the cards, as the page shows them;
- `?view=perf`: each route's time over the last hour and the CPU by thread (why a tab is slow);
- `?table=<name>&since=<unix seconds>`: that table's rows (the maker's tables in the light
  export only, at most 20,000 rows).
It opens its own read-only SQLite connection and never trades or changes anything.

## Before every push
- Full suite: `timeout 1800 python3 -m pytest tests/ -q -p no:cacheprovider` (about 4 minutes).
- After editing `polybot/static/index.html`, run `node --check` on its inline scripts.
- Push to the session's branch. The deploy workflow (`fly-deploy.yml`) runs on push; check
  that it succeeded before telling the owner.
