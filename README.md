# spoty

## Reproducción

La página **Reproducción** conserva las tres tarjetas de la interfaz antigua
(1:2:1, horizontal o vertical), ajustadas a la pantalla sin desplazamiento.
Cada franja ocupa el 20 % del alto de su tarjeta, con botones de ese mismo alto.
El navegador amplía el título, el artista y el álbum hasta donde caben.
La cabecera alinea **Resumen**, **Reproducción** y, si Spotify está conectado,
**Cuenta** en una sola fila con la misma altura. El progreso es naranja, sin
texto de tiempo, y se suaviza en el navegador sin consultas adicionales.
Los avisos duran 3 s.
Resumen sigue siendo independiente.
Controla Spotify en un dispositivo activo; no reproduce audio en el navegador.

- Configura `SPOTIFY_CLIENT_ID` y `SPOTIFY_REDIRECT_URI` en el entorno,
  `.env` o secretos de Streamlit. Registra esa URL exacta en Spotify:
  por ejemplo `http://127.0.0.1:8502/` en local; HTTPS en despliegue.
- Cada visitante pulsa **Conectar Spotify**, autoriza en otra pestaña y
  vuelve a la original. OAuth usa PKCE y permisos de reproducción,
  historial reciente y favoritos. Requiere Premium y acceso autorizado a la app.
- Reproducción requiere iniciar sesión con Google. El token de Spotify se guarda
  cifrado en PostgreSQL y asociado a esa identidad. No se usa el token del capturador.
- **Cerrar sesión de Google** conserva la conexión; **Desconectar Spotify** la borra.
- El retorno OAuth entrega la cuenta solo a la pestaña iniciadora.
  La autorización pendiente caduca en 10 minutos. El flujo requiere un único
  proceso servidor (o afinidad al mismo proceso); no implementa sesiones distribuidas.
- `<<`, `>||`, `>>` controlan el dispositivo y ajustan el texto al tamaño del
  botón, sin partirlo en dos líneas. Spotify puede reiniciar la canción con
  `<<`. `♪` cambia los favoritos de canciones. **Artista** sigue a todos los
  artistas acreditados con ID de Spotify y **Álbum** guarda el disco en **Tu biblioteca**.
  Estos dos botones solo guardan: se marcan tras la confirmación de Spotify
  en la sesión, sin consultar si ya estaban en la biblioteca. Para seguir
  artistas desde una conexión anterior, vuelve a conectar y autoriza `user-follow-modify`.
  Cada pulsación envía la acción mostrada, antes de actualizar el estado.
  Sin dispositivo o ante errores se informa y se desactivan los controles.
  Tras una pausa aceptada conserva canción, posición y contexto/cola.
  Si el iPhone desaparece de Connect, mantiene la ficha y pide abrir Spotify allí;
  detiene las consultas hasta pulsar **Ya abrí Spotify: comprobar**.
  Si detecta el mismo dispositivo, habilita Reanudar. No cambia de dispositivo
  ni reanuda automáticamente.

### Consultas y frecuencia

| Sistema | Qué dispara las llamadas |
|---|---|
| Conexión Spotify | El navegador abre la autorización al pulsar **Autorizar Spotify**. Al volver, el servidor intercambia el código por el token y lee el perfil una vez. Renovación del token solo al hacer una llamada si está caducado o le quedan 30 s o menos. La espera de OAuth se comprueba localmente cada 2 s. |
| Reproducción pasiva | Primera carga: una lectura de estado y, si hay canción, hasta tres lecturas adicionales (historial, cola y favoritos). La barra avanza localmente cada 2 s. La siguiente lectura de estado se programa al final previsto de la canción más 2 s, con un mínimo de 30 s entre lecturas programadas; si no se puede estimar el final, se comprueba a los 120 s. En pausa o sin dispositivo no hay consultas automáticas. |
| Cola e historial | El historial se lee al iniciar. Si aparece la canción esperada y quedan elementos en la cola en memoria, se reutiliza; se lee de nuevo si se agota, cambia el dispositivo, la canción no coincide o se pulsa **Actualizar reproducción**. Los favoritos que faltan se leen juntos, aprovechando la misma llamada para incluir canciones de la cola (hasta 40). |
| Varias pestañas | Dentro del mismo proceso, dos lecturas iguales con menos de 4 s de separación pueden reutilizar la respuesta si están conectadas a la misma cuenta. Las actualizaciones manuales y confirmaciones de comandos piden estado fresco. |
| Controles | Siguiente/anterior/reanudar envían el comando y comprueban el estado. Pausar lee antes el estado y solo lee la cola si no hay contexto para reanudar. Si el primer estado no refleja el cambio, se comprueba como máximo una vez más a los 2 s sin reenviar el comando. Marcar una canción o guardar un álbum hace una escritura. Los artistas se siguen en lotes de hasta 40 por escritura, sin duplicados. Ninguna de estas acciones añade lecturas de biblioteca. La recuperación de dispositivo al reanudar puede verificarlo hasta tres veces: inmediatamente y, si hace falta, a 1 y 2 s. |
| Errores Spotify | `429` bloquea nuevas llamadas al mismo host durante `Retry-After` en ese proceso. Se permite como máximo una comprobación automática tras un límite temporal (nunca antes de 30 s); una cuota agotada exige actualizar manualmente. El resto de errores no deja un bucle de consultas. |
| Resumen | Cero llamadas a Spotify. GitHub se consulta al cargar si no hay caché válida de 5 min, o al pulsar **Actualizar datos**; no hay temporizador de red. El lector normal hace 6 peticiones en frío, 1 si el commit no cambió y, al cambiar, 2 más una por cada CSV modificado. El lector `data-core` también ahorra las descargas si el commit no cambia. |
| Captura y publicación | Solo al ejecutar el script o disparar su workflow manualmente o por cron externo: una renovación de token y una lectura de hasta 50 escuchas. Después, GitHub recibe un `repository_dispatch` por lote no vacío; el escritor de `spoty-data` reacciona al evento y no consulta a Spotify. El repositorio no fija el intervalo del cron externo. |
| Portadas y enlaces | El navegador puede descargar portadas desde el CDN al mostrarlas y sigue los enlaces solo al pulsarlos. No son consultas a la Web API de Spotify. |

### Acceso y conexión recordada

En Streamlit Secrets configura [OIDC de Google](https://docs.streamlit.io/develop/tutorials/authentication/google) en `[auth]` (`redirect_uri`,
`cookie_secret`, `client_id`, `client_secret`, `server_metadata_url`) y las
claves `SPOTIFY_ALLOWED_EMAIL`, `SPOTIFY_TOKEN_DB_URL` y
`SPOTIFY_TOKEN_ENCRYPTION_KEY`. Registra como retorno de Google
`https://luispoty.streamlit.app/oauth2callback`. Sin configurar Google, solo se puede
usar **Resumen**. PostgreSQL crea la tabla al usar el almacén por primera vez.

Genera la clave de cifrado con:

```powershell
.\venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

La sesión de Google dura hasta 30 días; volver a iniciar sesión no requiere
autorizar Spotify otra vez. La base y la clave deben ser privadas.

### Límites preventivos y opciones futuras

Todas las peticiones HTTP de servidor a Spotify (reproductor, perfil, OAuth y
captura) pasan por un control común **por proceso**, para todas sus cuentas y
pestañas. Admite **una petición en vuelo**, separa sus inicios al menos **1 s**
y permite hasta **15 en cualquier ventana de 30 s** y **240 en cualquier
ventana de 60 min**. Los intentos enviados, incluso si fallan, cuentan;
las respuestas de caché y los rechazos locales no. La espera de admisión por
concurrencia o separación es como máximo **2 s por petición**; los presupuestos
agotados se rechazan de inmediato. El timeout HTTP es independiente.

**Actualizar reproducción** y la comprobación manual de dispositivo comparten
un máximo de una pulsación admitida cada **5 s por sesión**. Un rechazo local
indica cuándo volver a intentar y no acumula comandos. Si Spotify aceptó una
acción cuya lectura de estado se aplaza, se muestra **confirmación pendiente**;
solo se puede volver a consultar el estado, no se reenvía la acción. El `429`
bloquea el host durante `Retry-After`, sin excepción por refresco manual. Si
falta una espera válida, se aplican **60 s** por defecto o **1 h** para
`QUOTA_EXCEEDED`; esa cuota agotada no provoca comprobaciones automáticas.

Son límites propios, no los de [Spotify](https://developer.spotify.com/personal/documentation/web-api/concepts/rate-limits-personal).
No garantizan cero `429`: local, Cloud y cada ejecución del capturador tienen
estados separados, y al reiniciar se pierden contadores y esperas. La carga
inicial puede ser más lenta y los controles pueden quedar temporalmente
indisponibles. No se modifica la frecuencia de captura.

Opciones pendientes, no implementadas:

| Opción | Qué resuelve y qué implica |
|---|---|
| SQLite en disco duradero | Conserva límites tras reiniciar y coordina procesos de una máquina; no coordina Cloud con GitHub Actions. |
| Coordinador externo atómico | Comparte presupuestos y `Retry-After` entre entornos, incluso entre ejecuciones del capturador. Requiere servicio, secretos y bloquear las llamadas si falla. |
| Servicio único de acceso | Centraliza coordinación, caché y recuperación. Solo funciona si todos los emisores pasan por él. |
| Prioridades y métricas | Reservar capacidad para controles y captura; posponer metadatos. Medir llamadas, rechazos y caducidad de la captura sin registrar credenciales. |

Si adelantas, pausas o cambias de canción desde otro dispositivo, usa
**Cuenta → Actualizar reproducción** para no esperar al final previsto. Las
pestañas que ya estaban conectadas antes de este cambio deben reconectar para
compartir lecturas por cuenta.

**Dependencia local pendiente de publicar:** las nuevas APIs de la plantilla
todavía no están en el SHA fijado abajo. Para desarrollar con ambos repositorios:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements-dashboard.txt
.\venv\Scripts\python.exe -m pip install --no-deps -e ..\streamlit-template
.\venv\Scripts\python.exe -m unittest tests.test_playback tests.test_streamlit_app
```

Antes de desplegar, publicar la plantilla y fijar su nuevo SHA en
`requirements-dashboard.txt`. No desplegar esta página con el pin anterior.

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
On HTTP 429 the script reports Spotify's `Retry-After` when provided and
exits without making another attempt in that run.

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
write to `spoty-data` or use Spotify credentials. On refresh the default reader
checks the current commit and only downloads new or modified CSV blobs.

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
The compact layout and visibility rules come from `streamlit-template`; Spoty's
breakpoint remains 599 CSS pixels for either width or height. The layout is
fluid so the dashboard scrolls as a page.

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

The latest 50 plays are shown as cards in as many columns as fit, with small,
progressively loaded album artwork;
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
