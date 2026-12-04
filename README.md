# spoty
## Run update listening avents
.\update_local_listening_events.ps1(Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned) ; (& c:\Users\Luis\spoty\.venv\Scripts\Activate.ps1)


## Register listening events

`publish_listening_events.py` fetches the latest 50 Spotify plays and sends flat
event rows to the `spoty-data` Action. It does not import code from `old/`.
No intermediate CSV is needed. The capture also supplies tracks, artists and
albums from the same Spotify response, without extra API requests.

Only the necessary legacy pieces have been recovered: `spotifyapi/spotifyclient.py`
for refresh-token authentication and recent plays, `spotifyapi/timestamps.py`
for UTC timestamp parsing, and `config.py` for loading the root `.env`.
The client is trimmed to this operation; database registration, playback,
Streamlit, OAuth browser login and other legacy features are not included.

Configure the root `.env` or environment with `SPOTIFY_CLIENT_ID`,
`SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`, and `SPOTY_DATA_TOKEN`.
The GitHub token needs Contents write access to `spoty-data`.

Run from this repository root:

```powershell
.\venv\Scripts\python.exe publish_listening_events.py
```

The script requires `requests`. A successful dispatch means GitHub accepted
the request; check the `spoty-data` Action for the final CSV update.

## Manual or external cron registration

The `Publish listening events` Action has no built-in schedule. Run it manually
through `Run workflow`, or have an external cron trigger its `workflow_dispatch`
event. The Python script also runs once and exits; it has no internal timer.

For example, an authenticated GitHub CLI session with Actions write permission
on `spoty` can trigger the workflow from a cron job or manually:

```powershell
gh workflow run registration.yml --repo luiscaballeroramos/spoty --ref main
```

Use the default branch instead of `main` if it differs. Alternatively, the cron
can call GitHub's `POST /repos/luiscaballeroramos/spoty/actions/workflows/registration.yml/dispatches`
API with a JSON body containing `{"ref":"main"}` and a token with Actions write
permission. The external cron owns the capture frequency.

Add the four credentials above as Actions secrets in `spoty`. The refresh token
must authorize `user-read-recently-played`. Use a fine-grained GitHub token with
Contents write permission only for `spoty-data`; the built-in `GITHUB_TOKEN`
cannot dispatch to another repository.

Publish both repositories' workflows to their default branches and enable
Actions. Each run fetches the latest 50 plays and sends them to `spoty-data`,
whose Action appends new rows and commits the CSV. An accepted dispatch is not
confirmation of a completed save: check both Actions for failures.

Only `spoty-data` owns the CSV schema and writes CSV. `register/listeningevent.py`
only validates and serializes events for dispatch. There is no local CSV buffer.
More than 50 plays between successful captures can leave gaps; the chosen capture
frequency does not guarantee complete history.

## Common data entry

`publish_data.py` sends a source label and any combination of `events`, `tracks`,
`artists` and `albums`. Future source adapters can use this entry independently
of listening capture. IDs must be Spotify IDs.

`register/spotify_data.py` extracts the catalog using the original database
columns. Lists are JSON arrays, missing values are null, and album `tracks`
contains only known songs.

Large payloads are split into bounded dispatches, each committed separately.
If delivery fails, retry the same data: merging is idempotent. Acceptance by
GitHub is not confirmation that the data Action completed.

## Local read-only Streamlit dashboard

The initial dashboard reads `listening_events.csv`, `tracks.csv`, `artists.csv`
and `albums.csv` from one immutable commit of `spoty-data`. It resolves the
configured branch once, verifies each downloaded Git blob, validates CSV
headers and duplicate keys, and caches the result for five minutes. It does not
write to `spoty-data` or use Spotify credentials.

The shared reader is optional: install dashboard requirements and set
`SPOTY_DATA_CORE=1` before starting the dashboard. Unset it or use `0` to keep
the existing reader. The package is pinned; a synthetic remote test passed on
an isolated private branch. The production dashboard remains unchanged.

The summary shows registered plays and catalog totals for songs, albums and
artists, with a single song counter.

The dashboard uses the responsive layout API from `streamlit-template`, pinned
to a published Git commit in [requirements-dashboard.txt](requirements-dashboard.txt).
Local installs and Streamlit Community Cloud use that same revision; updating it
requires changing the pinned commit and reinstalling or redeploying. This is
independent of the current data commit on `spoty-data/main`.
On larger screens, landscape places the calendar beside the selected-day
details and the three rankings in one row; portrait stacks the regions.
Screens whose smaller viewport dimension is below 600 CSS pixels use a compact
view in either orientation: the calendar and day details stack, while the three
rankings remain side by side. Tablets at least 600 pixels in both dimensions
keep the detailed view. A very short desktop window can also use the compact
view. `SMALL_SCREEN_ORIENTATION` in `streamlit_app.py` selects the compact
rankings' horizontal or vertical arrangement; it defaults to horizontal.
The layout is fluid so the dashboard scrolls as a page.

Dates, daily groupings and times use the browser device's timezone throughout
the dashboard. The source timestamps are not changed. If the browser does not
provide a supported timezone, the dashboard shows an error rather than silently
using another one. The `tzdata` dependency supplies timezone data where needed.

The combined chart shows daily registered plays as bars and cumulative distinct
listened songs, artists and albums as lines, with independent y-axes. The bar
scale stays fixed from zero to the highest daily count in the full history.
The line scale spans the minimum and maximum across all three series in the
selected period, with labeled major marks at multiples of 1000 and thinner,
fainter unlabeled grid lines every 250 within those limits, regardless of the
selected period. Horizontal grid lines follow only the right axis, not the
daily-play scale. If all values are equal, its upper limit is
extended by one to keep a visible scale. The lines
count entities from their first recorded listen across the full history, even
when a shorter period is selected. Missing track metadata prevents the related
artists and albums from being counted; catalog totals above may therefore differ.
The period selector uses local dates through today, calendar months for the
one-, six- and twelve-month windows, and seven days including today for the
last-seven-days window. Each bar spans its full local day. The compact chart
labels the lines directly rather than showing a separate legend.
Days without saved plays are shown as zero, not proof of no actual listening.

The three horizontal top charts share the **Número de elementos en cada
ranking** selector, with 5, 10, 20, 50 or 100 entries (10 by default). A
ranking shows fewer entries if fewer are available. The charts count plays
across the entire saved history and show its local date range in the detailed
view. Each song play counts once for its album and once for every distinct
associated artist, so
artist totals can exceed total plays. Plays without an associated artist or
album are omitted from that ranking. Missing catalog names are displayed as
IDs. Hover over a bar to read the full song, artist or album name and its play
count in the detailed view. In the compact view, tap a truncated entry to open
its full name, associated artists where applicable, and play count.

The monthly listening calendar opens on the latest month with saved plays.
Use the arrows beside the month/year heading or the separate **Año** and
**Mes** selectors to browse the history, including months with no records.
Navigation stops at the first and last months in the saved history.
Each cell represents a local day. Colors range from green for one registered
play to red for the highest daily count in the entire saved history. All months
and years share this scale, including empty months; when the
historical maximum is one, it stays green.
Hover over a day in the detailed view for its date and exact count. In the
compact view, tap a day within the saved history to update the day details;
days outside the first and last saved dates are disabled. Black cells mean zero
saved records, not necessarily zero actual listening: capture gaps may exist.

The **Detalle de un día** panel defaults to the latest day with saved plays.
Choose any local date between the first and last saved days to see its registered
plays by hour, distinct songs, artists and albums, and one most-played song.
Expand the daily list to see each play's local time, song and artists. If a
daylight-saving transition repeats an hour, both occurrences are counted in
that hour and all plays remain in the daily list. Missing metadata can make
artist and album counts incomplete; song or artist IDs are
shown when names are unavailable. A day without records has a zero-filled
hourly chart, but capture gaps mean this does not prove no music was played.

The latest 50 plays remain available in the recent-play table on larger screens.
The compact view uses cards with small, progressively loaded album artwork;
missing artwork is marked and the text remains available. The browser requests
available artwork from Spotify's `i.scdn.co` image host, and the card links open
Spotify. The dashboard does not display a Spotify attribution logo,
although [Spotify's design guidelines](https://developer.spotify.com/documentation/design)
require one when showing its metadata or artwork.

Install the dashboard dependencies and start it from the repository root:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements-dashboard.txt
.\venv\Scripts\python.exe -m streamlit run streamlit_app.py
```

For a public `spoty-data` repository, the token can be omitted. For a private
repository, use a fine-grained token limited to **Contents: read** on
`spoty-data`; do not use the write token from the capture workflow. Locally,
save it in the ignored `.streamlit/secrets.toml` file:

```toml
SPOTY_DATA_READ_TOKEN = "your read-only GitHub token"
```

Streamlit Community Cloud can use the same key in the app's Secrets settings.
Keep this personal-data dashboard local or restrict access to it before deploying.
Use **Actualizar datos** to bypass the cache and load the latest commit on
`main`. The UI displays the short commit ID used for its metrics.

Run the reader and dashboard tests without network access:

```powershell
.\venv\Scripts\python.exe -m unittest tests.test_spoty_data_reader tests.test_streamlit_app -v
```

## Archived data and Git LFS

The five archived metadata CSVs larger than 50 MB are tracked with Git LFS,
as configured in `.gitattributes`. Install Git LFS before cloning or updating
this repository, then run:

```powershell
git lfs install
git lfs pull
```

Keep these files in LFS when updating them. Pushes upload their contents to
GitHub LFS and are subject to the repository owner's LFS storage and bandwidth
limits.
