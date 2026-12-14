from __future__ import annotations

import os
from calendar import monthrange
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import altair as alt
import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError
from streamlit_template import CompactLayout, Layout, render_layout

from mobile_dashboard import (
    COMPACT_BREAKPOINT,
    RankingEntry,
    RecentEntry,
    cover_url,
    render_mobile_calendar,
    render_mobile_ranking,
    render_mobile_styles,
    render_recent_cards,
)
from spoty_data_reader import (
    DATA_BRANCH,
    DATA_REPOSITORY_NAME,
    DATA_REPOSITORY_OWNER,
    DataReadError,
    GitHubDataReader,
    SpotySnapshot,
)

RECENT_LISTENING_LIMIT = 50
SMALL_SCREEN_ORIENTATION = "horizontal"
MONTH_NAMES = (
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
)
HORIZONTAL_DASHBOARD = Layout(
    areas=(
        ("metrics", "metrics", "metrics", "metrics", "metrics", "metrics"),
        ("growth", "growth", "growth", "growth", "growth", "growth"),
        ("calendar", "calendar", "calendar", "day", "day", "day"),
        ("ranking-controls", "ranking-controls", "ranking-controls", "ranking-controls", "ranking-controls", "ranking-controls"),
        ("ranking", "ranking", "artist-ranking", "artist-ranking", "album-ranking", "album-ranking"),
        ("recent", "recent", "recent", "recent", "recent", "recent"),
    ),
    columns=(1, 1, 1, 1, 1, 1),
    rows=(1, 1, 1, 1, 1, 1),
    min_height=0,
)
VERTICAL_DASHBOARD = Layout(
    areas=(
        ("metrics",), ("growth",), ("calendar",), ("day",),
        ("ranking-controls",), ("ranking",), ("artist-ranking",),
        ("album-ranking",), ("recent",),
    ),
    columns=(1,),
    rows=(1, 1, 1, 1, 1, 1, 1, 1, 1),
    min_height=0,
)
SMALL_HORIZONTAL_DASHBOARD = Layout(
    areas=(
        ("metrics", "metrics", "metrics"),
        ("growth", "growth", "growth"),
        ("calendar", "calendar", "calendar"),
        ("day", "day", "day"),
        ("ranking-controls", "ranking-controls", "ranking-controls"),
        ("ranking", "artist-ranking", "album-ranking"),
        ("recent", "recent", "recent"),
    ),
    columns=(1, 1, 1),
    rows=(1, 1, 1, 1, 1, 1, 1),
    min_height=0,
)
COMPACT_ONLY_CONTAINERS = (
    "spoty-compact-growth",
    "spoty-compact-calendar",
    "spoty-compact-rank-tracks",
    "spoty-compact-rank-artists",
    "spoty-compact-rank-albums",
)
WIDE_ONLY_CONTAINERS = (
    "spoty-desktop-growth",
    "spoty-desktop-calendar",
    "spoty-desktop-rank-tracks",
    "spoty-desktop-rank-artists",
    "spoty-desktop-rank-albums",
)


@st.cache_resource(max_entries=4, show_spinner=False)
def snapshot_reader(token: str | None, use_data_core: bool) -> GitHubDataReader:
    return GitHubDataReader(token=token, use_data_core=use_data_core)


@st.cache_data(ttl=300)
def load_snapshot(token: str | None, use_data_core: bool = False) -> SpotySnapshot:
    return snapshot_reader(token, use_data_core).load()


def _track_name(track_id: str, tracks: dict[str, dict]) -> str:
    track = tracks.get(track_id)
    return track.get("name") or track_id if track else track_id


def _artist_names(artist_ids: list[str] | None, artists: dict[str, str | None]) -> str:
    return ", ".join(
        artists.get(artist_id) or artist_id for artist_id in artist_ids or []
    )


def browser_timezone(name: str | None) -> ZoneInfo:
    if not name:
        raise ValueError("No se pudo detectar la zona horaria del navegador.")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("La zona horaria del navegador no está disponible.") from None


def listening_growth(
    snapshot: SpotySnapshot, start: date, end: date, zone: tzinfo,
) -> pd.DataFrame:
    tracks = {track["id"]: track for track in snapshot.tracks}
    daily = Counter()
    first_seen: dict[str, dict[str, date]] = {
        "Canciones": {}, "Artistas": {}, "Álbumes": {},
    }
    for event in snapshot.listening_events:
        day = datetime.fromtimestamp(event["played_at"], zone).date()
        if day > end:
            continue
        daily[day] += 1
        track_id = event["track_id"]
        track = tracks.get(track_id, {})
        entities = {
            "Canciones": (track_id,),
            "Artistas": track.get("artists_ids") or (),
            "Álbumes": (track["album_id"],) if track.get("album_id") else (),
        }
        for kind, identifiers in entities.items():
            for identifier in identifiers:
                previous = first_seen[kind].get(identifier)
                if previous is None or day < previous:
                    first_seen[kind][identifier] = day

    daily_new = {
        kind: Counter(dates.values()) for kind, dates in first_seen.items()
    }
    totals = {
        kind: sum(day < start for day in dates.values())
        for kind, dates in first_seen.items()
    }
    rows = []
    for timestamp in pd.date_range(start, end, freq="D"):
        day = timestamp.date()
        for kind, counts in daily_new.items():
            totals[kind] += counts[day]
        rows.append({
            "Fecha": day.isoformat(),
            "FechaFin": (day + timedelta(days=1)).isoformat(),
            "Escuchas": daily[day],
            **totals,
        })
    return pd.DataFrame(rows)


def growth_period_bounds(period: str, today: date, first: date, last: date) -> tuple[date, date]:
    if period == "Todo":
        return first, max(today, last)
    if period == "Últimos 7 días":
        return today - timedelta(days=6), today
    months = {"Último año": 12, "Últimos 6 meses": 6, "Último mes": 1}[period]
    return (pd.Timestamp(today) - pd.DateOffset(months=months)).date(), today


def compact_growth_chart(
    data: pd.DataFrame, bars: alt.Chart, lines: alt.Chart, lower: int, upper: int,
) -> alt.LayerChart:
    last = data.iloc[-1]
    ordered = sorted(
        ((kind, int(last[kind])) for kind in ("Canciones", "Artistas", "Álbumes")),
        key=lambda item: item[1],
    )
    span = upper - lower
    bottom, top = lower + span * 0.04, upper - span * 0.04
    spacing = span * 0.07
    positions = []
    for _, value in ordered:
        positions.append(max(float(value), bottom, positions[-1] + spacing if positions else bottom))
    if positions[-1] > top:
        positions[-1] = top
        for index in range(len(positions) - 2, -1, -1):
            positions[index] = min(positions[index], positions[index + 1] - spacing)
    position_by_kind = dict(zip((kind for kind, _ in ordered), positions))

    color = alt.Color("Tipo:N", legend=None, scale=alt.Scale(
        domain=["Canciones", "Artistas", "Álbumes"],
        range=["#1DB954", "#2563eb", "#e76f00"],
    ))
    scale = alt.Scale(domain=[lower, upper], nice=False, zero=False, padding=0)
    annotations = alt.Chart(data).transform_window(
        fila="row_number()", sort=[alt.SortField("Fecha", order="descending")],
    ).transform_filter(
        alt.datum.fila == 1,
    ).transform_fold(
        ["Canciones", "Artistas", "Álbumes"], as_=["Tipo", "Acumulado"],
    ).transform_calculate(
        Etiqueta="datum.Tipo === 'Canciones' ? 'Canc.' : datum.Tipo === 'Artistas' ? 'Art.' : 'Álb.'",
        Posicion=(
            f"datum.Tipo === 'Canciones' ? {position_by_kind['Canciones']} : "
            f"datum.Tipo === 'Artistas' ? {position_by_kind['Artistas']} : "
            f"{position_by_kind['Álbumes']}"
        ),
    ).encode(
        x=alt.X("Fecha:T", scale=alt.Scale(type="utc")),
        color=color,
    )
    connectors = annotations.mark_rule().encode(
        y=alt.Y("Acumulado:Q", scale=scale, axis=None),
        y2=alt.Y2("Posicion:Q"),
    )
    outline = annotations.mark_text(
        align="right", dx=-4, fontSize=11, color="#0f172a",
        stroke="#0f172a", strokeWidth=2, aria=False,
    ).encode(
        y=alt.Y("Posicion:Q", scale=scale, axis=None),
        color=alt.value("#0f172a"),
        text=alt.Text("Etiqueta:N"),
    )
    labels = annotations.mark_text(align="right", dx=-4, fontSize=11).encode(
        y=alt.Y("Posicion:Q", scale=scale, axis=None),
        text=alt.Text("Etiqueta:N"),
        tooltip=[
            alt.Tooltip("Tipo:N", title="Tipo"),
            alt.Tooltip("Acumulado:Q", title="Total acumulado", format="d"),
        ],
    )
    return (
        bars + lines.encode(color=color) + connectors + outline + labels
    ).resolve_scale(y="independent").properties(height=240)


def render_listening_growth(snapshot: SpotySnapshot, zone: tzinfo) -> None:
    if not snapshot.listening_events:
        return
    st.subheader("Escuchas diarias y evolución acumulada")
    period = st.selectbox(
        "Periodo",
        ("Todo", "Último año", "Últimos 6 meses", "Último mes", "Últimos 7 días"),
        key="growth_period",
    )
    dates = [
        datetime.fromtimestamp(event["played_at"], zone).date()
        for event in snapshot.listening_events
    ]
    start, end = growth_period_bounds(
        period, datetime.now(zone).date(), min(dates), max(dates),
    )
    if start > end:
        st.info("No hay escuchas en el periodo seleccionado.")
        return
    data = listening_growth(snapshot, start, end, zone)
    if not data["Escuchas"].any():
        st.info("No hay escuchas registradas en este periodo.")
    historical_max = max(Counter(dates).values())
    cumulative = data[["Canciones", "Artistas", "Álbumes"]]
    cumulative_min = int(cumulative.min().min())
    cumulative_max = int(cumulative.max().max())
    axis_max = cumulative_max if cumulative_max > cumulative_min else cumulative_min + 1
    cumulative_ticks = list(range(((cumulative_min + 249) // 250) * 250, axis_max + 1, 250))
    # Local calendar dates must not be shifted again by the browser's timezone.
    base = alt.Chart(data).encode(
        x=alt.X(
            "Fecha:T", title="Fecha", scale=alt.Scale(type="utc"),
            axis=alt.Axis(
                format="%d/%m/%Y", tickMinStep=86400000,
                description="Fecha local",
            ),
        ),
    )
    bars = base.mark_bar(color="#94a3b8", binSpacing=0, orient="vertical").encode(
        x2=alt.X2("FechaFin:T"),
        y=alt.Y(
            "Escuchas:Q", title="Escuchas por día",
            scale=alt.Scale(domain=[0, historical_max], nice=False, padding=0),
            axis=alt.Axis(tickMinStep=1, format="d", grid=False),
        ),
        y2=alt.Y2(datum=0),
        tooltip=[alt.Tooltip("Fecha:N", title="Fecha"),
                 alt.Tooltip("Escuchas:Q", title="Escuchas", format="d")],
    )
    lines = base.transform_fold(
        ["Canciones", "Artistas", "Álbumes"], as_=["Tipo", "Acumulado"],
    ).mark_line(point=len(data) == 1).encode(
        y=alt.Y(
            "Acumulado:Q", title="Elementos distintos acumulados",
            scale=alt.Scale(domain=[cumulative_min, axis_max], nice=False, zero=False, padding=0),
            axis=alt.Axis(
                values=cumulative_ticks, grid=True,
                labelExpr="datum.value % 1000 === 0 ? format(datum.value, 'd') : ''",
                gridOpacity=alt.ExprRef(expr="datum.value % 1000 === 0 ? 0.5 : 0.15"),
                gridWidth=alt.ExprRef(expr="datum.value % 1000 === 0 ? 1 : 0.5"),
            ),
        ),
        color=alt.Color("Tipo:N", title="Acumulado", scale=alt.Scale(
            domain=["Canciones", "Artistas", "Álbumes"],
            range=["#1DB954", "#2563eb", "#e76f00"],
        )),
        tooltip=[alt.Tooltip("Fecha:N", title="Fecha"),
                 alt.Tooltip("Tipo:N", title="Tipo"),
                 alt.Tooltip("Acumulado:Q", title="Total acumulado", format="d")],
    )
    with st.container(key="spoty-desktop-growth"):
        st.altair_chart(
            (bars + lines).resolve_scale(y="independent").properties(height=320),
            width="stretch",
        )
    with st.container(key="spoty-compact-growth"):
        st.altair_chart(
            compact_growth_chart(data, bars, lines, cumulative_min, axis_max),
            width="stretch",
        )


def _shift_calendar_month(offset: int) -> None:
    year, month = divmod(
        st.session_state["calendar_year"] * 12
        + st.session_state["calendar_month"] - 1 + offset,
        12,
    )
    st.session_state["calendar_year"] = year
    st.session_state["calendar_month"] = month + 1


def render_listening_calendar(snapshot: SpotySnapshot, zone: tzinfo) -> None:
    st.subheader("Calendario de escuchas")
    if not snapshot.listening_events:
        st.info("Todavia no hay escuchas registradas para mostrar el calendario.")
        return

    daily_plays = Counter(
        datetime.fromtimestamp(event["played_at"], zone).date()
        for event in snapshot.listening_events
    )
    first_month = min(daily_plays).replace(day=1)
    last_month = max(daily_plays).replace(day=1)
    year = min(
        max(st.session_state.get("calendar_year", last_month.year), first_month.year),
        last_month.year,
    )
    start_month = first_month.month if year == first_month.year else 1
    end_month = last_month.month if year == last_month.year else 12
    month = min(
        max(st.session_state.get("calendar_month", last_month.month), start_month),
        end_month,
    )
    st.session_state["calendar_year"] = year
    st.session_state["calendar_month"] = month
    first_day = date(year, month, 1)

    with st.container(horizontal=True, wrap=False, vertical_alignment="center"):
        st.button(
            "←", key="calendar_previous", help="Mes anterior",
            on_click=_shift_calendar_month, args=(-1,),
            disabled=first_day == first_month,
        )
        st.markdown(
            f"### {MONTH_NAMES[month - 1]} {year}",
            text_alignment="center", width="stretch",
        )
        st.button(
            "→", key="calendar_next", help="Mes siguiente",
            on_click=_shift_calendar_month, args=(1,),
            disabled=first_day == last_month,
        )
    selectors = st.columns([1, 2])
    with selectors[0]:
        st.selectbox(
            "Año", options=range(last_month.year, first_month.year - 1, -1),
            key="calendar_year",
        )
    with selectors[1]:
        st.selectbox(
            "Mes", options=range(start_month, end_month + 1),
            format_func=lambda value: MONTH_NAMES[value - 1], key="calendar_month",
        )

    weekdays = ["Lun", "Mar", "Mie", "Jue", "Vie", "Sab", "Dom"]
    rows = []
    for offset in range(monthrange(first_day.year, first_day.month)[1]):
        day = first_day + timedelta(days=offset)
        rows.append({
            "Fecha": day.isoformat(),
            "Dia": day.day,
            "DiaSemana": weekdays[day.weekday()],
            "Semana": (first_day.weekday() + offset) // 7,
            "Escuchas": daily_plays[day],
        })

    maximum = max(daily_plays.values())
    chart = alt.Chart(pd.DataFrame(rows)).encode(
        x=alt.X(
            "DiaSemana:N", sort=weekdays, title=None,
            axis=alt.Axis(orient="top", labelAngle=0),
        ),
        y=alt.Y("Semana:O", sort="ascending", axis=None, title=None),
        tooltip=[
            alt.Tooltip("Fecha:N", title="Fecha"),
            alt.Tooltip("Escuchas:Q", title="Escuchas registradas", format="d"),
        ],
    )
    cells = chart.mark_rect(cornerRadius=4, stroke="white", strokeWidth=2).encode(
        color=alt.condition(
            alt.datum.Escuchas == 0,
            alt.value("#000000"),
            alt.Color(
                "Escuchas:Q", title="Escuchas",
                scale=alt.Scale(
                    domain=[1, maximum], zero=False, clamp=True,
                    range=["#22c55e", "#ef4444" if maximum > 1 else "#22c55e"],
                    interpolate="hsl",
                ),
                legend=alt.Legend(orient="bottom", tickMinStep=1, format="d"),
            ),
        ),
    )
    labels = chart.mark_text(fontSize=14).encode(
        text=alt.Text("Dia:O"),
        color=alt.condition(
            alt.datum.Escuchas == 0, alt.value("white"), alt.value("#111827"),
        ),
    )
    with st.container(key="spoty-desktop-calendar"):
        st.caption(
            "Cada casilla es un dia. La escala va de verde (1 escucha) a rojo "
            f"(maximo historico diario: {maximum}). La escala es la misma en todos los meses. "
            "Pasa el cursor para ver el recuento. Negro: 0 registros, "
            "lo que no implica necesariamente que no hayas escuchado musica."
        )
        st.altair_chart((cells + labels).properties(height=280), width="stretch")
    selected = st.session_state.get("listening_day", max(daily_plays))
    render_mobile_calendar(
        year, month, daily_plays, maximum,
        selected if isinstance(selected, date) else None,
        min(daily_plays), max(daily_plays),
    )


def render_listening_day(snapshot: SpotySnapshot, zone: tzinfo) -> None:
    st.subheader("Detalle de un día")
    if not snapshot.listening_events:
        st.info("Todavía no hay escuchas registradas para mostrar el detalle diario.")
        return

    timed_events = [
        (event, datetime.fromtimestamp(event["played_at"], zone))
        for event in snapshot.listening_events
    ]
    first = min(timestamp.date() for _, timestamp in timed_events)
    last = max(timestamp.date() for _, timestamp in timed_events)
    if "listening_day" not in st.session_state:
        st.session_state["listening_day"] = last
    selected_day = st.date_input(
        "Día", value=None, min_value=first, max_value=last,
        format="DD/MM/YYYY", key="listening_day",
    )
    if not isinstance(selected_day, date):
        st.info("Selecciona un día para consultar sus escuchas.")
        return

    day_events = [
        (event, timestamp) for event, timestamp in timed_events
        if timestamp.date() == selected_day
    ]
    tracks = {track["id"]: track for track in snapshot.tracks}
    artists = {artist["id"]: artist.get("name") for artist in snapshot.artists}
    track_plays = Counter(event["track_id"] for event, _ in day_events)
    known_tracks = [tracks[track_id] for track_id in track_plays if track_id in tracks]
    artist_ids = {
        artist_id for track in known_tracks for artist_id in track.get("artists_ids") or []
    }
    album_ids = {track["album_id"] for track in known_tracks if track.get("album_id")}
    columns = st.columns(4)
    columns[0].metric("Escuchas del día", f"{len(day_events):,}")
    columns[1].metric("Canciones distintas", f"{len(track_plays):,}")
    columns[2].metric("Artistas distintos", f"{len(artist_ids):,}")
    columns[3].metric("Álbumes distintos", f"{len(album_ids):,}")
    st.caption(
        "Las barras muestran escuchas registradas por hora, no minutos. "
        "Los artistas y álbumes se cuentan solo cuando hay metadatos disponibles."
    )

    if track_plays:
        top_id, top_count = track_plays.most_common(1)[0]
        top_artist = _artist_names(tracks.get(top_id, {}).get("artists_ids"), artists)
        top_label = _track_name(top_id, tracks)
        if top_artist:
            top_label += f" · {top_artist}"
        title = (
            "Una de las canciones más escuchadas"
            if sum(count == top_count for count in track_plays.values()) > 1
            else "Canción más escuchada"
        )
        unit = "reproducción" if top_count == 1 else "reproducciones"
        st.caption(f"{title}: {top_label} ({top_count} {unit}).")
    else:
        st.info(
            "No hay escuchas registradas en este día. Puede haber huecos en la captura."
        )

    hourly = Counter(timestamp.hour for _, timestamp in day_events)
    data = pd.DataFrame([
        {"Hora": f"{hour:02d}:00", "Escuchas": hourly[hour]}
        for hour in range(24)
    ])
    chart = alt.Chart(data).mark_bar(color="#1DB954").encode(
        x=alt.X(
            "Hora:N", title="Hora", sort=list(data["Hora"]),
            axis=alt.Axis(labelAngle=0, labelOverlap=True),
        ),
        y=alt.Y(
            "Escuchas:Q", title="Escuchas registradas",
            scale=alt.Scale(domain=[0, max(1, max(hourly.values(), default=0))], nice=False),
            axis=alt.Axis(tickMinStep=1, format="d"),
        ),
        tooltip=[
            alt.Tooltip("Hora:N", title="Hora"),
            alt.Tooltip("Escuchas:Q", title="Escuchas", format="d"),
        ],
    )
    st.altair_chart(chart.properties(height=260), width="stretch")

    if day_events:
        rows = []
        for event, timestamp in sorted(day_events, key=lambda item: item[1], reverse=True):
            track_id = event["track_id"]
            rows.append({
                "Hora": timestamp.strftime("%H:%M:%S"),
                "Canción": _track_name(track_id, tracks),
                "Artistas": _artist_names(
                    tracks.get(track_id, {}).get("artists_ids"), artists,
                ) or "Sin datos",
            })
        with st.expander("Ver escuchas de este día"):
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=300)


def render_dashboard(snapshot: SpotySnapshot, zone: tzinfo) -> None:
    ranking_limit: int
    tracks = {row["id"]: row for row in snapshot.tracks}
    artist_catalog = {row["id"]: row for row in snapshot.artists}
    artists = {identifier: row.get("name") for identifier, row in artist_catalog.items()}
    albums = {row["id"]: row for row in snapshot.albums}
    plays = Counter(row["track_id"] for row in snapshot.listening_events)
    artist_plays = Counter()
    album_plays = Counter()
    for track_id, count in plays.items():
        track = tracks.get(track_id, {})
        for artist_id in dict.fromkeys(track.get("artists_ids") or []):
            artist_plays[artist_id] += count
        album_id = track.get("album_id")
        if album_id:
            album_plays[album_id] += count
    latest = max(snapshot.listening_events, key=lambda row: row["played_at"], default=None)
    latest_text = (
        datetime.fromtimestamp(latest["played_at"], zone).strftime("%Y-%m-%d %H:%M")
        if latest else "Sin escuchas"
    )

    def render_header() -> None:
        st.title("spoty · Resumen de escuchas")
        st.caption(f"Datos de spoty-data · commit `{snapshot.commit[:7]}`")

    def render_metrics() -> None:
        columns = st.columns(4)
        columns[0].metric("Escuchas", f"{len(snapshot.listening_events):,}")
        columns[1].metric("Canciones en catálogo", f"{len(snapshot.tracks):,}")
        columns[2].metric("Álbumes en catálogo", f"{len(snapshot.albums):,}")
        columns[3].metric("Artistas en catálogo", f"{len(snapshot.artists):,}")
        st.caption(f"Ultima escucha registrada: {latest_text}")

    def render_growth() -> None:
        render_listening_growth(snapshot, zone)

    def render_calendar() -> None:
        render_listening_calendar(snapshot, zone)

    def render_ranking_controls() -> None:
        nonlocal ranking_limit
        ranking_limit = st.selectbox(
            "Número de elementos en cada ranking",
            (5, 10, 20, 50, 100),
            index=1,
            key="ranking_limit",
            width=240,
        )

    def render_ranking(
        title: str, counts: Counter, catalog: dict[str, dict], *,
        name_title: str, description: str, color: str, kind: str,
        compact_title: str, compact_color: str,
        artist_field: str | None = None,
    ) -> None:
        top = counts.most_common(ranking_limit)
        if not top:
            with st.container(key=f"spoty-desktop-rank-{kind}"):
                st.subheader(title)
                st.info(
                    "No hay escuchas registradas para este ranking."
                    if not plays else "No hay escuchas con metadatos para este ranking."
                )
            with st.container(key=f"spoty-compact-rank-{kind}"):
                st.subheader(compact_title)
                st.caption("Sin escuchas" if not plays else "Sin metadatos")
            return
        ranking: list[RankingEntry] = []
        for position, (identifier, count) in enumerate(top, start=1):
            item = catalog.get(identifier, {})
            name = item.get("name") or identifier
            artist_names = _artist_names(item.get(artist_field), artists) if artist_field else ""
            label = f"{position}. {name}"
            if artist_names:
                label += f" · {artist_names}"
            ranking.append({
                "Etiqueta": label,
                "Nombre": name,
                "Artistas": artist_names,
                "Escuchas": count,
            })
        first = min(row["played_at"] for row in snapshot.listening_events)
        start_date = datetime.fromtimestamp(first, zone).strftime("%d/%m/%Y")
        end_date = datetime.fromtimestamp(latest["played_at"], zone).strftime("%d/%m/%Y")
        tooltip = [alt.Tooltip("Nombre:N", title=name_title)]
        if artist_field:
            tooltip.append(alt.Tooltip("Artistas:N", title="Artistas"))
        tooltip.append(alt.Tooltip("Escuchas:Q", title="Reproducciones", format="d"))
        chart = alt.Chart(pd.DataFrame(ranking)).encode(
            x=alt.X(
                "Escuchas:Q", title="Reproducciones registradas",
                scale=alt.Scale(domain=[0, top[0][1] * 1.4]),
                axis=alt.Axis(tickMinStep=1, format="d"),
            ),
            y=alt.Y(
                "Etiqueta:N", title=None,
                sort=[row["Etiqueta"] for row in ranking],
                axis=alt.Axis(labelLimit=120),
            ),
            tooltip=tooltip,
        )
        bars = chart.mark_bar(color=color, cornerRadiusEnd=4)
        # Draw the outline behind the text so counts remain legible in both themes.
        outline = chart.mark_text(
            align="left", dx=6, fontSize=12, color="#0f172a",
            stroke="#0f172a", strokeWidth=2, aria=False,
        ).encode(text=alt.Text("Escuchas:Q", format="d"))
        labels = chart.mark_text(
            align="left", dx=6, fontSize=12, color="#ffffff",
        ).encode(text=alt.Text("Escuchas:Q", format="d"))
        with st.container(key=f"spoty-desktop-rank-{kind}"):
            st.subheader(title)
            st.caption(
                f"Todo el historial guardado: {start_date} – {end_date}. "
                f"{description}"
            )
            st.altair_chart(
                (bars + outline + labels).properties(height=36 * len(ranking)),
                width="stretch",
            )
        render_mobile_ranking(kind, compact_title, ranking, compact_color)

    def render_top_tracks() -> None:
        render_ranking(
            f"Top {ranking_limit} canciones por escuchas registradas", plays, tracks,
            name_title="Canción", artist_field="artists_ids", color="#1DB954",
            kind="tracks", compact_title="Canciones", compact_color="#176b48",
            description="Son reproducciones, no minutos ni solo escuchas recientes.",
        )

    def render_top_artists() -> None:
        render_ranking(
            f"Top {ranking_limit} artistas por escuchas registradas", artist_plays, artist_catalog,
            name_title="Artista", color="#2563eb", kind="artists",
            compact_title="Artistas", compact_color="#174c8a",
            description=(
                "Cada escucha cuenta para todos sus artistas. "
                "Se excluyen escuchas sin artista asociado."
            ),
        )

    def render_top_albums() -> None:
        render_ranking(
            f"Top {ranking_limit} álbumes por escuchas registradas", album_plays, albums,
            name_title="Álbum", artist_field="artists", color="#e76f00",
            kind="albums", compact_title="Álbumes", compact_color="#87500c",
            description="Se excluyen escuchas sin álbum asociado.",
        )

    def render_recent() -> None:
        recent = sorted(
            snapshot.listening_events,
            key=lambda row: row["played_at"],
            reverse=True,
        )[:RECENT_LISTENING_LIMIT]
        if not recent:
            return
        rows: list[RecentEntry] = []
        for event in recent:
            track = tracks.get(event["track_id"], {})
            timestamp = datetime.fromtimestamp(
                event["played_at"], zone,
            ).strftime("%Y-%m-%d %H:%M")
            name = track.get("name") or event["track_id"]
            artist_names = _artist_names(track.get("artists_ids"), artists)
            album_id = track.get("album_id")
            rows.append({
                "name": name,
                "artists": artist_names,
                "timestamp": timestamp,
                "track_id": event["track_id"],
                "album_id": album_id,
                "image": cover_url(albums.get(album_id, {}).get("images")),
            })
        st.subheader("Escuchas recientes")
        render_recent_cards(rows)

    if SMALL_SCREEN_ORIENTATION == "horizontal":
        compact_layout = SMALL_HORIZONTAL_DASHBOARD
    elif SMALL_SCREEN_ORIENTATION == "vertical":
        compact_layout = VERTICAL_DASHBOARD
    else:
        raise ValueError("La orientacion compacta debe ser horizontal o vertical.")
    render_mobile_styles()
    render_layout(
        key="spoty-dashboard",
        horizontal=HORIZONTAL_DASHBOARD,
        vertical=VERTICAL_DASHBOARD,
        regions={
            "metrics": render_metrics,
            "growth": render_growth,
            "calendar": render_calendar,
            "day": lambda: render_listening_day(snapshot, zone),
            "ranking-controls": render_ranking_controls,
            "ranking": render_top_tracks,
            "artist-ranking": render_top_artists,
            "album-ranking": render_top_albums,
            "recent": render_recent,
        },
        header=render_header,
        orientation="auto",
        compact=CompactLayout(
            compact_layout,
            max_width=COMPACT_BREAKPOINT,
            max_height=COMPACT_BREAKPOINT,
            compact_only=COMPACT_ONLY_CONTAINERS,
            wide_only=WIDE_ONLY_CONTAINERS,
        ),
        height="fluid",
    )


def main() -> None:
    st.set_page_config(page_title="spoty · Resumen", page_icon="🎵", layout="wide")
    try:
        zone = browser_timezone(st.context.timezone)
    except ValueError as error:
        st.title("spoty · Resumen de escuchas")
        st.error(str(error))
        return
    token = os.environ.get("SPOTY_DATA_READ_TOKEN", "").strip() or None
    if token is None:
        try:
            token = st.secrets.get("SPOTY_DATA_READ_TOKEN", "").strip() or None
        except StreamlitSecretNotFoundError:
            token = None
    try:
        backend = os.environ.get("SPOTY_DATA_CORE", "0")
        if backend not in ("0", "1"):
            raise ValueError("SPOTY_DATA_CORE debe ser 0 o 1.")
        use_data_core = backend == "1"
        if st.button("Actualizar datos"):
            load_snapshot.clear(token, use_data_core)
        snapshot = load_snapshot(token, use_data_core)
    except (DataReadError, ValueError) as error:
        st.title("spoty · Resumen de escuchas")
        st.error(str(error))
        st.caption(
            f"Fuente: {DATA_REPOSITORY_OWNER}/{DATA_REPOSITORY_NAME}, "
            f"rama {DATA_BRANCH}. Si es privado, configura SPOTY_DATA_READ_TOKEN "
            "con permiso de solo lectura."
        )
        return
    render_dashboard(snapshot, zone)


def run_app() -> None:
    from config import load_env_file
    from playback_page import (
        SESSION_KEY, PlaybackSession, _refresh_handler, disconnect, process_callback,
        render_connection, render_player,
    )
    from spotifyapi.playback import OAuthConfig, PlaybackClient, Token
    from spotifyapi.token_store import SpotifyTokenStore, TokenStoreError
    from spotifyapi.user_auth import (
        UserAuthError, authorize_google_user, google_auth_configured,
    )

    st.set_page_config(page_title="spoty", page_icon="🎵", layout="wide")
    if process_callback():
        return

    def navigation_bar(account: Callable[[], None] | None = None) -> None:
        st.html("""
        <style>
        .st-key-spoty-navigation { --spoty-nav-height: 2.5rem; container-type: inline-size; }
        .st-key-spoty-navigation [data-testid="stHorizontalBlock"] { flex-wrap: nowrap; }
        .st-key-spoty-navigation [data-testid="stColumn"] { min-width: 0; }
        .st-key-spoty-navigation [data-testid="stElementContainer"]:has(> [data-testid="stPageLink"]),
        .st-key-spoty-navigation [data-testid="stPageLink-NavLink"] { margin-block: 0; }
        .st-key-spoty-navigation :is([data-testid="stPageLink-NavLink"], [data-testid="stPopoverButton"]) {
            box-sizing: border-box;
            height: var(--spoty-nav-height);
            min-height: var(--spoty-nav-height);
        }
        .st-key-spoty-navigation [data-testid="stPageLink-NavLink"] {
            justify-content: center;
            line-height: normal;
        }
        .st-key-playback-shell .st-key-spoty-navigation [data-testid="stPageLink-NavLink"] {
            background: white; border: 1px solid #222; border-radius: 6px; color: #111;
        }
        .st-key-playback-shell .st-key-spoty-navigation [data-testid="stPageLink-NavLink"] :is(p, span) {
            color: #111;
        }
        .st-key-spoty-navigation [data-testid="stPageLink-NavLink"] p { font-size: 0.8125rem; }
        @container (max-width: 420px) {
            .st-key-spoty-navigation :is([data-testid="stPageLink-NavLink"], [data-testid="stPopoverButton"]) {
                padding-inline: 0.25rem;
            }
            .st-key-spoty-navigation [data-testid="stPageLink-NavLink"] > span:has([data-testid="stIconMaterial"]) {
                display: none;
            }
        }
        </style>
        """)
        with st.container(key="spoty-navigation", gap=None):
            columns = st.columns(3 if account is not None else 2, gap=None)
            with columns[0]:
                st.page_link(summary_page, label="Resumen", icon=":material/bar_chart:", width="stretch")
            with columns[1]:
                st.page_link(player_page, label="Reproducción", icon=":material/headphones:", width="stretch")
            if account is not None:
                with columns[2]:
                    account()

    def summary() -> None:
        navigation_bar()
        main()

    def reproduction() -> None:
        load_env_file()

        def setting(name: str) -> str:
            value = os.environ.get(name, "").strip()
            if not value:
                try:
                    value = str(st.secrets.get(name, "")).strip()
                except StreamlitSecretNotFoundError:
                    value = ""
            return value

        navigation_bar()
        try:
            login_configured = google_auth_configured(st.secrets)
        except StreamlitSecretNotFoundError:
            login_configured = False
        if not login_configured:
            st.error("Reproducción requiere iniciar sesión con Google.")
            st.info("Configura la autenticación OIDC de Google en los secretos de Streamlit.")
            return
        allowed_email = setting("SPOTIFY_ALLOWED_EMAIL")
        if not allowed_email:
            st.error("Configura SPOTIFY_ALLOWED_EMAIL para proteger el acceso a Reproducción.")
            return
        if not st.user.is_logged_in:
            st.info("Inicia sesión con la cuenta autorizada para acceder a Reproducción.")
            st.button("Acceder con Google", on_click=st.login, type="primary")
            return

        try:
            identity = authorize_google_user(
                {name: st.user.get(name) for name in ("sub", "email", "email_verified")},
                logged_in=True,
                allowed_email=allowed_email,
                client_id=str(st.secrets["auth"]["client_id"]),
            )
        except (KeyError, UserAuthError) as error:
            st.error(str(error) or "No se pudo verificar la cuenta de Google.")
            st.button("Cerrar sesión de Google", on_click=st.logout)
            return
        if identity is None:
            st.error("Inicia sesión con la cuenta autorizada para acceder a Reproducción.")
            return

        try:
            config = OAuthConfig(setting("SPOTIFY_CLIENT_ID"), setting("SPOTIFY_REDIRECT_URI"))
        except ValueError as error:
            st.error(str(error))
            st.info(
                "Configura el identificador de la aplicación y su URL de retorno en las variables "
                "de entorno, .env o los secretos de Streamlit. No se usa el token del capturador."
            )
            return

        database_url = setting("SPOTIFY_TOKEN_DB_URL")
        encryption_key = setting("SPOTIFY_TOKEN_ENCRYPTION_KEY")
        token_store = None
        if database_url or encryption_key:
            try:
                token_store = SpotifyTokenStore(database_url, encryption_key)
            except TokenStoreError as error:
                st.error(str(error))
        else:
            st.info("Para recordar Spotify, configura PostgreSQL y SPOTIFY_TOKEN_ENCRYPTION_KEY.")

        if st.session_state.get("spotify_auth_user_key") != identity.key:
            if SESSION_KEY in st.session_state:
                disconnect()
            st.session_state.pop("spotify_restored_user", None)
            st.session_state["spotify_auth_user_key"] = identity.key

        if SESSION_KEY in st.session_state:
            render_player(
                navigation_bar, user_key=identity.key, token_store=token_store, logout=st.logout,
            )
            return

        if token_store is not None and st.session_state.get("spotify_restored_user") != identity.key:
            st.session_state["spotify_restored_user"] = identity.key
            try:
                credentials = token_store.load(identity.key)
            except TokenStoreError as error:
                st.error(str(error))
                if st.button("Reintentar recuperar conexión", key="spotify-token-store-retry"):
                    st.session_state.pop("spotify_restored_user", None)
                    st.rerun()
            else:
                if credentials is not None:
                    token = Token("", credentials.refresh_token, 0, credentials.can_follow_artists)
                    client = PlaybackClient(config, token)
                    client.set_refresh_handler(
                        _refresh_handler(token_store, identity.key, credentials)
                    )
                    st.session_state[SESSION_KEY] = PlaybackSession(
                        client, credentials.display_name,
                        account_key=(config.client_id, credentials.account_id),
                    )
                    st.session_state["spotify_playback_user_key"] = identity.key
                    st.rerun()

        render_connection(config, identity.key, token_store)

    summary_page = st.Page(summary, title="Resumen", default=True)
    player_page = st.Page(reproduction, title="Reproducción", url_path="reproduccion")
    st.navigation([summary_page, player_page], position="hidden").run()


if __name__ == "__main__":
    run_app()
