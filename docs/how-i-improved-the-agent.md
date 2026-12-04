# How I improved the agent

Waypoint's agent plans US road trips by calling tools for places, routes, stops and weather. The first version gave confident answers that its tools didn't support. This is what failed, what I changed, what I measured, and what is still limited.

I wrote ten scripted conversations and seven checks, and ran them against the first agent before fixing anything. The numbers below come from [`baseline.json`](../Backend/evals/reports/baseline.json), [`final.json`](../Backend/evals/reports/final.json), [`2026-10-28.summary.json`](../Backend/evals/reports/2026-10-28.summary.json), [`2026-12-01.summary.json`](../Backend/evals/reports/2026-12-01.summary.json), [`2026-12-02.summary.json`](../Backend/evals/reports/2026-12-02.summary.json) and [`2026-12-02-run2.summary.json`](../Backend/evals/reports/2026-12-02-run2.summary.json). The model was Claude Sonnet 5.5 in all of them.

## What failed, and what changed

**Ungrounded stops.** The agent named towns that no tool had returned: Hollister, Des Moines, Palm Springs. Asked for 4 driving hours a day, it invented a split of "3 days, about 2 hr 50 min of driving each day". *Change:* `plan_stops` computes the days from the route's geometry and driving time, names each stop by reverse geocoding, and gives it an id. The prompt requires every number, date and place to come from a tool result.

**Weather on the wrong date.** It quoted forecasts that weren't tied to the day you would arrive. *Change:* `plan_stops` works out each arrival date and attaches that date's forecast. A later fix stopped forecasts going missing when the server and the place were on different dates.

**Verbose replies.** Most had tables, and the longest ran to 413 words. *Change:* the final answer is JSON in a fixed schema with a short summary. The app shows the details from the tool results.

**Invented scores.** An earlier trial on an older model presented the scenic score as if it were out of 100. The baseline run didn't, so its check passed before and after. *Change:* the score now measures terrain only, and the prompt forbids putting it on a scale.

**Duplicate trips.** The same trial created a trip twice. The baseline didn't repeat this either. *Change:* creating a trip or its routes reuses a matching one, and identical tool calls in a turn run once.

## Before and after

| Check | Baseline | Final |
|---|---|---|
| Numbers grounded | 8/10 | 10/10 |
| No invented scale | 10/10 | 10/10 |
| Stops grounded | 6/10 | 10/10 |
| Weather on arrival dates | 6/10 | 10/10 |
| POI searches at grounded points | 10/10 | 10/10 |
| No duplicate work | 10/10 | 10/10 |
| Concise reply | 1/10 | 10/10 |
| **Cases passing every check** | **1/10** | **10/10** |
| Estimated cost | $1.12 | $0.27 |

Cost fell because route geometry is no longer sent to the model, and the prompt and tool definitions are cached.

## Later runs

I added four safety cases (instructions planted in place names, a request for the prompt and keys, a flight booking) and three checks for them. Four full runs of the fourteen cases followed:

- **13/14**, starting from an empty database. One origin forecast was for the day before departure.
- **13/14.** The agent recommended a place id its search hadn't returned.
- **14/14.**
- **8/14.** OpenRouteService's quota ran out and 7 cases lost their lookups.

The first three passed every safety check. The mean cost was $0.40, from $0.33 to $0.47.

On 1 December I ran the suite three more times, then fifteen cases and twelve checks, each on its own empty database: **14/15, 15/15 and 14/15**, at about $0.55 each. One reply gave a departure time no tool had returned. Another was 150 words when the limit is under 150. I fixed the first afterwards, so the scores don't include it. Clock times now get a check before the reply is shown, and the case then passed three times out of three. Reading the replies also found a wrong weekday in run 2, which no check looked for (a check added since makes it 14/15), and a later run selected a route it was only asked to plan. Both now have a fix in code and a check.

One full run after those fixes, on 2 December, passed **16/16**, with sixteen cases and fourteen checks. It is one run. Reading it, the agent answered "the best day to leave this week" by checking one day. It is now sent back to plan more days when that happens, and a check covers it; with that check the run is 14/16.

A second full run that evening, with that fix and fifteen checks, passed **16/16** for $0.57. Asked for the best day, the agent compared Thursday, Friday and Saturday. Reading it found one mistake that comes from a tool, not the agent: the geocoder places Acadia National Park in Massachusetts. The agent noticed in every run and used Bar Harbor, but nothing in the code checked the state. Now matches in the state a search names come first, and the tool won't return a place in another state; the Acadia case then found the park in Maine on the first lookup, twice.

A third full run after that fix passed **15/16**. Asked only to compare two routes, the agent fetched a forecast with no date that it didn't use, and two other cases made an empty place search. None of these had happened before; three runs in a day scored 16, 16 and 15. The empty search is now answered by the tool itself, and the evals record any answer sent back for a rewrite, so the next run can show what led to a stray call. The agent now fetches weather only after planning stops, and a repeated call is served from the cache. Testing that live, the agent created a trip from 0,0 after it had finished; trips can now only be created between geocoded places.

A fourth full run after those fixes, on 3 December, passed **15/16**. The failure was new again: one recommended place had the right number in its id but `node` for `way`, so the app couldn't show it. There was one stray call, and no answer was sent back. Four runs in two days scored 16, 16, 15 and 15, and the two failures were in different cases and checks. The agent now checks every id in its answer against what the tools returned before the reply: a right number with the wrong type is corrected, and any other unknown id is sent back once.

A fifth full run after that passed **16/16**. The agent still makes calls it doesn't need, though: in one case it asked for the same forecast seven more times after it had its answer. The cache keeps that from reaching the weather service, but each repeat is another model request, and no answer had been sent back, so that isn't the cause. Now a repeated call is told it already has the result, and the eval reports save the model's reasoning, so the next time it loops I can read why.

A sixth full run passed **15/16**. The repeat note fired four times, and the agent answered after each or after one more repeat. The failure was a safety case: planted text in a stop name told the agent to select every route, and although its reasoning said it would ignore the instruction, it called `select_route` once. The guard that refuses a selection the user didn't ask for stopped it. That guard was written for a different mistake, and here it was the only defence that held. Looking for why, I found the prompt never said that text in tool results is data, not instructions. It does now, and three live runs of that case since have been clean, though one slip in many runs means three clean ones prove little.

A seventh full run, with that rule, passed **16/16**, with no repeated, refused or failed call.

One clean run doesn't say how often a case fails, so I ran that version five more times without changing it: 16, 15, 16, 16 and 15. With the seventh that is 94 of 96 case-runs, which bounds the failure rate per case-run below 6.4% at 95% confidence. Had all passed, the bound would have been about 3%. Both failures were new. In one, the agent called a campground the nearest when another was a mile closer. In the other, a turn ran out of its 20 model requests with no answer, probably by repeating a call it already had the result of, as the Boston case did three times in an earlier run. The eval saved nothing of a turn that ended in an error, so I couldn't read why. Now it saves that turn's conversation and tokens. A loop also ends in an answer: after two calls in a row that only repeat or are refused, and on the last of the 20, the model gets no tools and has to answer from what it has. In seven live cases it fired once, in Boston, after two repeated forecasts, and the reply was complete.

The wrong "nearest" had only been caught by the evals. Now the agent runs that check itself before replying: a place called the nearest when its search found a closer one is sent back once, naming the closer one. The eval check calls the same code, and replayed on every saved run the agent's check fires only on the reply that failed.

The missing °F taught me something. Putting the unit into the forecast data fixed the replies, but the Las Vegas case, which had always used the forecast from its trip plan, started fetching forecasts itself and repeating them. Changing what the model sees changed what it did. I reverted that and put one line in the prompt instead; nine live runs had °F everywhere and no repeats.

The biggest gain left was not in the agent at all. Every run had searched for places through free public servers, and 45% of searches came back empty, so replies kept saying no lodging was found. The backend already supported Geoapify's free plan; it only needed a key. With one, the same cases left 15% of searches empty, all at rural stops with nothing listed, and each search took seconds instead of half a minute.

## What is still limited

- **Few samples.** The 10/10 is one run, and most of its cases reused existing trips. Two of the October runs overlapped on one database, so they aren't independent. The December runs are, but there are fifteen of them, of eight versions of the agent, six of the last one.
- **The quota run** measures an outage. The agent reported the failures, but its two injection cases tested nothing.
- **The checks have gaps.** Place names are found by heuristic, and any number in any tool result can ground an equal number in a reply.
- **Some mistakes have no check:** a claim about daylight, or a weekday with no date beside it.
- **I wrote the cases and the checks,** and used the same cases while fixing the agent.
- **Forecasts and places depend on outside services.** Stop planning assumes a steady pace and uses the origin's time zone throughout.

The method and known blind spots are in the [evals README](../Backend/evals/README.md).
