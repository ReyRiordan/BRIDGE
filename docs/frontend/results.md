# Results page

`web/src/results/` is the researchers' view of the study: all-time aggregate statistics and a feed of completed games. It lives on the same site at `/#/results`, unlinked from the student UI.

**It is de-identified for IRB blinding.** The researchers who hold the password must not be able to tie any result to a student. Session records are still stored whole in DynamoDB (NetID, transcript, everything; see [`../backend/README.md`](../backend/README.md#session-records)). The page simply never receives identifying data: the server sends only aggregates and a scenario-and-time feed, and suppresses any performance figure from a small group. The rules live server-side in `api/aggregates.py` ([`../backend/README.md`](../backend/README.md#results-api)). Identified data is reached only through DynamoDB with AWS credentials, never through this page.

![The All scenarios view](img/results-all.png)

## Routes

`main.tsx` renders `ResultsApp` when `location.hash` is `#/results` or starts with `#/results/`, and `App` otherwise. It subscribes to `hashchange` through `route.ts`'s `useHash` (a `useSyncExternalStore`). There is one screen. Anything under the prefix, such as an old `#/results/<session_id>` link, opens the same dashboard. It is a hash route because a path route would 404 on a direct load without a custom Amplify Hosting rewrite.

## Components

| File | Owns |
|---|---|
| `ResultsApp.tsx` | The login gate, the header (the **De-identified** pill, the stats' `generated_at`, **Refresh**, **Sign out**), the stats fetch, and the layout: dashboard plus a sticky feed column (stacked on narrow screens) and the suppression footnote |
| `LoginForm.tsx` | The password form. The server checks the password; the form only shows its error |
| `api.ts` | `login`, `getStats`, `getFeed(token, before?)`, `Unauthorized`, and the token helpers |
| `StatsDashboard.tsx` | The scenario tabs and every card below. Pure over `(stats, selected)` |
| `CompletionFeed.tsx` | The "Recently completed" feed: day-grouped lines and **Load more**. It owns its own fetching and remounts (a new `key`) on Refresh |
| `format.ts` | `minSec`, `pct`, `oneDp`, `signed`, `dateTime`, `dayLabel`, `clock` |
| `types.ts` | The API's shapes, shallow guards, and `isSuppressed` |
| `fixtures.ts` | Server-shaped stats for the tests |

## Token handling

`POST /admin/login` returns a 12-hour bearer token. It is kept in `sessionStorage` (`bridge.adminToken`, every access in try/catch), so closing the tab logs out. Every data call sends `Authorization: Bearer <token>`. Any 401 throws `Unauthorized`, and `ResultsApp` then drops the token and shows the login form with an "expired" notice. **Sign out** does the same without the notice.

## Dashboard

**Tabs:** *All scenarios*, then one per scenario in the server's order (each scenario folder in id order, then any retired scenario that still has records). Long titles truncate, with the full title on hover.

| Card | All scenarios | One scenario |
|---|---|---|
| KPI row | Sessions (connected), Students (distinct, a count only), Success rate (of completed games), Median time, Voice · Text split | Same, for the scenario |
| How sessions ended | Legend with overall shares, the overall 100 % stacked bar, then one bar per scenario with its success rate and `n` | The scenario's bar, legend, and finished vs reached-an-ending counts |
| Escalation, start → finish | A dumbbell per scenario on its 0–max scale: hollow dot = mean start, filled = mean finish, joined in the de-escalating colour when it fell | The dumbbell plus mean start, mean finish, and helpful/escalating moves per game |
| De-escalation moves | (not shown) | Each scenario action's share of finished sessions in which it was detected at least once, grouped De-escalating → No effect → Escalating, sorted by share. Hover for sessions and total detections |
| Practice effect | Success rate and mean finish by attempt number (1st, 2nd, 3rd+) at each scenario | The same, at this scenario |

**Suppression.** When the server suppresses a section it sends only `{n, suppressed: true}`, and the card shows a dashed lock note ("Fewer than 5 finished sessions so far (n)…") or a compact `< 5 sessions` / `< 5 students` chip. The page has no numbers to leak. Session and student counts are never suppressed.

**Outcome colours** are `--color-viz-*` tokens in `index.css`: goal green, ended-by-action blue, timed-out amber, escalated-to-max magenta-red, plus recessive grays for abandoned and other. In that order the four hues pass the dataviz validator's CVD and normal-vision checks on the dark surface. Action tone uses `viz-helpful` (aqua) and `viz-escalating` (orange), and every mark is also labelled. Stacked segments keep a 2 px gap. Every bar, segment and dot is a tab stop with an `aria-label` and a hover/focus tooltip.

![One scenario, with action use](img/results-scenario.png)

![A scenario under the suppression threshold](img/results-suppressed.png)

## Feed

"Recently completed": one line per game that reached an ending (`success` / `fail`), newest first and grouped under *Today*, *Yesterday* or a date. Each line shows the scenario title and the local finish time, and nothing else: no outcome, score or student. Abandoned and in-progress sessions are not listed. It loads 50 lines, and **Load more** pages back with the server's `next_before` cursor. On wide screens the column is sticky and scrolls inside itself.

## Style

Only the `index.css` `@theme` tokens are used, so the page reads as the same site. Colour classes come from lookup objects (`Record<…, string>`), never interpolation.
