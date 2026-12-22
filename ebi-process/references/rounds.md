# Rounds you can see and steer

Read this when a person asks for 2 or more rounds, or says steer, cards, show everything or scoreboard. `SKILL.md` comes first: every run starts with an outside review, its table sets the round limits, and another round needs something new from outside. Paths are inside the skill's folder.

## Steering styles

| Style | What happens |
|---|---|
| **Autopilot** | Show each round card and keep going. Still ask before a step that can't be undone. |
| **Checkpoints** (default for 2 or more rounds) | Act, show the card, and ask only at a real fork. |
| **Co-pilot** | Ask every round. |

A real fork is a taste call (brand, look, wording or a name), a step that can't be undone, a direction that challenges the whole approach, or 2 top ideas that conflict. Name a taste call or a step that can't be undone in the card's `fork` field: Checkpoints then always asks. For a step that can't be undone, also set `"irreversible": true`: every style then asks. For the other 2, ask only when the answer changes what gets built. Co-pilot always asks. Ask at most 1 time a round, recommend 1 option, and say why.

Quick runs, which are 1 round, use Autopilot. So does any run with no person to answer, such as a subagent or a background job. The person can change styles at any time. You may remember their choice in `~/.ebi/profile.json` as `"steering": "autopilot"`, `"checkpoints"` or `"co-pilot"`.

What a person can say: `go`, `stop`, `1 more`, idea numbers, `test 3 first`, `steer` (Co-pilot), `quiet` (less detail), `show everything`, `plain` (no extras).

## Ratings

| Rating | Values | What it means |
|---|---|---|
| **Impact** | high, medium, low | How much it changes whether the work does its job |
| **Evidence** | checked, argued, hunch | Checked: a test, a measurement, a source or a quoted line shows it. Argued: a specific reason, not yet shown. Hunch: a guess |
| **Effort** | quick, moderate, large | How much work it takes |

Rank ideas by impact, then by evidence. Show effort beside each one. Effort never changes the rank.

A high-impact hunch gets a cheap test: 1 sentence saying the fastest way to find out. Offer the test. Apply the idea after the test shows it works.

## Round card

Each round has 1 theme, such as correct facts, ease of use, or what a first-time reader understands. The card shows:

- What already works, so it survives the round.
- Every idea, ranked. Each cut idea has its reason.
- The check that ran and its result.
- The decision, and what the person can reply.

"No change" is a good round. There is no target number of ideas.

## The card before and after

Show a card before anything changes only when `should-ask` says ask (a fork, a step that can't be undone, or Co-pilot), then wait. Show one after each round's check. In a 1-round run with nothing to ask, show a card only if the person asks.

Before the changes, ideas are `proposed` or `picked` (picked means you recommend applying it) and the check is `not_run`. After them, mark each applied idea `applied` and fill in the check. Log the card from after the check.

Put `round.json` and `run.json` in a private temporary folder (`mktemp -d`) and delete that folder at the end of the run. If Python 3 is not available, write the same table by hand.

This is the data for a card before the changes:

```json
{
  "run_id": "ebi-example",
  "round": 2,
  "rounds_planned": 3,
  "steering": "checkpoints",
  "theme": "Can a new volunteer act on it",
  "working": ["The first line says when the food drive is (judged)", "Both links open (checked)"],
  "candidates": [
    {"id": "1", "title": "Move the sign-up link above the story", "why": "Line 14: the link comes after 3 paragraphs", "impact": "high", "evidence": "checked", "effort": "quick", "status": "picked"},
    {"id": "2", "title": "Say how long a shift lasts", "why": "Line 9 asks people to help out and gives no hours", "impact": "medium", "evidence": "checked", "effort": "quick", "status": "picked"},
    {"id": "3", "title": "Open with 1 family's story", "why": "A story may bring more sign-ups", "impact": "high", "evidence": "hunch", "effort": "moderate", "status": "proposed", "test": "Show both openings to 5 past volunteers and ask which makes them want to come"},
    {"id": "4", "title": "Add a countdown timer", "why": "It could create urgency", "impact": "low", "evidence": "argued", "effort": "large", "status": "cut", "cut_reason": "Most email apps will not run a timer"}
  ],
  "verification": {"check": "Open both links", "result": "not_run"},
  "decision": "Move the link and add the shift length. Test the new opening before using it.",
  "next_options": [{"id": "A", "title": "Read it on a phone", "why": "Line breaks may push the link off the first screen", "kind": "deeper"}]
}
```

`python3 scripts/ebi-render.py card --data "$TMP/round.json" --format markdown`, where `TMP` is that folder, turns it into this card:

```markdown
**EBI round 2 of 3: Can a new volunteer act on it**  
4 ideas, 1 cut, 3 kept

Working, keep it: The first line says when the food drive is (judged); Both links open (checked)

| # | Idea | Why | Impact | Evidence | Effort | Status |
|---|---|---|---|---|---|---|
| 1 | Move the sign-up link above the story | Line 14: the link comes after 3 paragraphs | high | checked | quick | Picked |
| 3 | Open with 1 family's story | A story may bring more sign-ups | high | hunch | moderate | Proposed |
| 2 | Say how long a shift lasts | Line 9 asks people to help out and gives no hours | medium | checked | quick | Picked |
| 4 | Add a countdown timer | Cut: Most email apps will not run a timer | low | argued | large | Cut |

Test 3 first: Show both openings to 5 past volunteers and ask which makes them want to come

Ranked by impact, then evidence. Effort is shown and does not change the order.

Verification: Not run yet, Open both links
Decision: Move the link and add the shift length. Test the new opening before using it.

Reply with: `apply 1 and 2` (or any ids), `test 3 first`, `next A` for Read it on a phone, `stop`.
```

Where your agent can draw inside the chat or ask clickable questions, the same data makes a visual card or a pick list. See [round-display.md](round-display.md).

## Final board

After 2 or more rounds, show the board: `python3 scripts/ebi-render.py scoreboard --data "$TMP/run.json" --format markdown`. It lists each round's theme, what was applied and whether the check passed, then why you stopped. Set `outcome.stop_reason` to `clean`, `diminishing`, `going in circles` or `limit reached`. Score columns appear only when a named check gave scores.

## Ideas and plans

When the work is an idea or a plan, start with what is strongest about it. Then offer different directions and the cheapest test of each. Nothing has to be edited.

## Themes

Pick each theme from what the last round turned up. If you want names for going deeper, use Surface, Structure, Craft, Resonance, Innovation, Synthesis, Provocation and Transformation. They are words to choose from, in any order. [lens-libraries.md](lens-libraries.md) has questions for design, writing, code, strategy and plans.

A person can also name an example to aim for, such as a site or a writer they admire. Say what makes it good and check ideas against that.

## Optional extras

These are off the main path and never block a round. `plain` turns them off and `play` turns them back on.

- A bar showing how many ideas were cut and kept.
- 1 wild card: a bold idea, clearly labeled as unproven.
- A score line, only when a named test or checklist measured it.
- Buttons for picking ideas with 1 click.
- At most 1 "Breakthrough:" note in a run, for a round that changed how you see the work and passed its check. Most runs have none.
- A line chart on the final board: add `--chart`. It loads Chart.js from the internet, so it is off unless you ask.
