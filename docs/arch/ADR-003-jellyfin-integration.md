# ADR-003: Jellyfin Integration: Server Plugin plus a Forked Web Client

- **Status:** Accepted
- **Tracking issue:** [Integration approach with Jellyfin](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/7)
- **Date opened:** 2026-11-23
- **Date decided:** 2026-12-10
- **D15 row:** 1
- **Amended:** 2026-12-28, after a working prototype: how access is checked, and what was verified

## Context

D3's goal is that a search returns **Moments**: a **Media item** shown with its progress bar at the matching timestamp, which plays from that point. v1 targets the Jellyfin web client only (non-web clients are out of scope).

What Jellyfin 12.4 allows, from [Research: how Jellyfin can surface Moments](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/3) ([findings](https://github.com/ArjunVenat/Jellyfin-Smart-Search/blob/research/jellyfin-integration/docs/research/jellyfin-integration.md)):

- Since 12.0 a server plugin can join built-in search (`ISearchProvider`), but a result carries only item id + score: no timestamp.
- An *external* provider that returns any hit replaces built-in title search for that query; an *internal* one merges with it but must do its own user-access filtering through an interface not documented for plugins.
- A plugin can add its own REST endpoints, authorized with the user's normal token.
- The stock web client has no extension point for user-facing UI and draws card progress bars only from the user's real watch state. Writing `PlaybackPositionTicks` to fake one destroys the real resume point and can mark an item played.
- A modified web client can draw a progress bar from substitute data and start playback at a position (`playbackManager.play({ startPositionTicks })`), exactly as chapter cards already do.

## Options Considered

| Option | Pros | Cons | Cost (time / GPU / complexity) |
|---|---|---|---|
| A. Plugin only (search provider, stock clients) | No client work; reaches every client that searches via `/Items` | No timestamp, no start-at-Moment: fails D3. External breaks title search; internal needs own access filtering and score calibration | Low |
| **B. Plugin + forked web client** | Timestamped cards and start-at-Moment; auth and access filtering by Jellyfin itself; no second origin | Fork must be rebased on every Jellyfin upgrade; web client only | Medium |
| C. Sidecar service + modified web client, no plugin | Search API fully outside Jellyfin | Second origin (CORS), token pass-through, a second round trip for access filtering | Medium–high |
| D. Fork the server behind a feature flag | Could add a timestamp to search DTOs for all clients | Rebase cost on a fast-moving server; other clients still need changes; the 12.0 search seam removes the reason | High |
| B′. Third-party JS-injection plugin instead of a web fork | No fork to maintain | Unofficial, patches served files, not evaluated; dependency on another project | Unknown |

## Decision Rule

Pick the simplest option that meets D3 in the web client (timestamped results, play from the Moment) without writing to the user's watch state, keeps per-user access control inside Jellyfin, and keeps built-in title search working. Among options that pass, the one with the lowest ongoing upgrade cost wins.

## Experiment and Evidence

**Prototype (2026-12-28), on a throwaway Jellyfin 12.4:** typing a line showed a card with its progress bar at that Moment, and clicking it started playback at the same second. The web patch adds about 170 lines in three files. Access held for a user with no libraries, one library of either kind, and blocked unrated items. Showing results did not change watch state; playing did (see Known Limitations).

Before the prototype there was no experiment: the deciding facts come from the Jellyfin 12.4 server and web source, cited in the research findings. A was eliminated because a search result cannot carry a timestamp; C and D pass but cost more than B; B′ is unevaluated.

## Decision

**Option B: a server plugin plus our own fork of jellyfin-web.** No search provider is registered.

**Plugin.** Adds `GET /Plugins/SmartSearch/Moments?q=`.
- The caller's identity comes from their normal Jellyfin token (`[Authorize]`, `Jellyfin-UserId` claim). No API keys.
- The plugin is a thin layer: it calls the query service (placement is ADR-002's) over the homelab network, authenticated by a shared secret, over-fetching about 3× the results it needs. The query service knows nothing about Jellyfin users and searches the whole index.
- It drops every Media item the user cannot access, by asking Jellyfin for each item as that user (`ILibraryManager.GetItemById<BaseItem>(id, user)`), then groups and cuts the list. (Corrected 2026-12-28: the first version said to run a library query with `InternalItemsQuery(user)`. In 12.4 that skips the library check when the query names `ItemIds`, and the prototype showed a user lines from libraries hidden from them.)
- Response: Media items ranked by their best Moment, each with up to about 3 Moments (start ticks, score). How an item's rank is derived from its Moments, and whether near-duplicate Moments merge, belongs to ADR-001.
- If the query service does not answer within about 2 s, the endpoint returns an explicit "unavailable" status. The exact timeout goes into the D14 latency budget.

**Web client fork.** A search-bar toggle between **Title search** and **Smart search**.
- Title search is the stock search, unchanged. The toggle defaults to it and remembers the last choice in the browser (local storage; no server write).
- Smart search sends the query after a pause in typing (about 500 ms; exact value in D14). Results keep the stock layout with two sections, **Movies** and **Episodes**, stock labels; no Series ("Shows") section, since a series has no single timestamp.
- Each card draws its progress bar at the best Moment (`getProgressBarHtml` with substitute `userData`), plays from it (`data-action="play" data-positionticks`), and offers "+N more" for the item's other Moments.
- When the plugin reports "unavailable", the results area says Smart search is unavailable right now and links to Title search.
- The fork is served by Jellyfin through its custom web-directory setting and kept as a small set of commits rebased on each upgrade.

**Playback.** Playing a Moment uses Jellyfin's normal playback, so it updates the user's real resume position, as any playback does.

**Version pin.** Plugin packages and web fork are pinned to Jellyfin **12.4.x**. An upgrade is deliberate: bump the packages, rebase the fork, run a smoke test.

## Consequences

- Smart search and Title search never mix, so no score calibration against Jellyfin's title-match scores is needed.
- Per-user access control lives in one place, inside Jellyfin, with Jellyfin's own rules; the query service never holds a Jellyfin credential. This settles most of D13's access-control question.
- Only the patched web client shows Moments. Other clients see nothing new.
- The evaluation plan should score what the user sees: the rank of the right Media item and how close its best Moment is to the true timestamp.
- Every Jellyfin upgrade costs a fork rebase and rebuild.

## Known Limitations / What Would Change This

- **Resume side effect, worse than first thought (seen 2026-12-28):** playing a Moment for 12 seconds near the start of a film erased a saved resume position of 30 minutes, and playing one in the last 10% marked the film as watched. Whether to protect the real position is open.
- **Resume side effect, as first described:** if the user plays a Moment near the end of a film and stops past 90%, Jellyfin marks the film played and resets its resume point. Revisit with a non-reporting playback path if this bites in real use.
- **Verified by the prototype:** the fork patch is small, and Jellyfin serves it cleanly from a replaced web directory. **Not verified:** the cost of rebasing it on a new Jellyfin version. If the patch grows large or rebases become painful, re-evaluate a JS-injection plugin (B′).
- **No reach beyond the web client.** Registering a search provider for unmodified clients would be a separate, post-v1 decision.
