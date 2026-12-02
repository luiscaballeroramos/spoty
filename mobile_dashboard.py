from __future__ import annotations

import base64
import calendar
import colorsys
import html
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

import streamlit as st

from spoty_data_reader import SPOTIFY_ID


LOGGER = logging.getLogger(__name__)
LOGO = Path(__file__).parent / "assets" / "spotify-full-logo-white.svg"


class RankingEntry(TypedDict):
    Etiqueta: str
    Nombre: str
    Artistas: str
    Escuchas: int


class RecentEntry(TypedDict):
    name: str
    artists: str
    timestamp: str
    track_id: str
    album_id: str | None
    image: str | None


def render_mobile_styles(layout_css: str) -> None:
    st.html(f"""
    <style>
    [data-testid="stLayoutWrapper"]:has(> [class*="st-key-spoty-compact-"]) {{
        display: none;
    }}
    @media (max-width: 599px), (max-height: 599px) {{
        [data-testid="stAppViewContainer"] .st-key-spoty-dashboard-grid {{ {layout_css} }}
        [data-testid="stLayoutWrapper"]:has(> [class*="st-key-spoty-compact-"]) {{
            display: flex;
        }}
        [data-testid="stLayoutWrapper"]:has(> [class*="st-key-spoty-desktop-"]) {{
            display: none;
        }}
        .st-key-spoty-dashboard-grid > [data-testid="stLayoutWrapper"] {{
            min-width: 0;
        }}
        [data-testid="stAppViewContainer"] .st-key-spoty-dashboard-ranking,
        [data-testid="stAppViewContainer"] .st-key-spoty-dashboard-artist-ranking,
        [data-testid="stAppViewContainer"] .st-key-spoty-dashboard-album-ranking {{
            padding: 6px;
        }}
        [data-testid="stAppViewContainer"] .st-key-spoty-dashboard-calendar {{
            padding: 8px;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stHorizontalBlock"],
        .st-key-spoty-dashboard-day [data-testid="stHorizontalBlock"],
        .st-key-spoty-dashboard-calendar [data-testid="stHorizontalBlock"] {{
            flex-wrap: nowrap;
            gap: 0.35rem;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stColumn"],
        .st-key-spoty-dashboard-day [data-testid="stColumn"],
        .st-key-spoty-dashboard-calendar [data-testid="stColumn"] {{
            min-width: 0 !important;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stMetricValue"],
        .st-key-spoty-dashboard-day [data-testid="stMetricValue"] {{
            font-size: 1rem;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stMetricLabel"] p,
        .st-key-spoty-dashboard-day [data-testid="stMetricLabel"] p {{
            font-size: 0.65rem;
            white-space: normal !important;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stMetricLabel"],
        .st-key-spoty-dashboard-day [data-testid="stMetricLabel"] {{
            min-height: 2.5em;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stMetricLabel"] [data-testid="stMarkdownContainer"],
        .st-key-spoty-dashboard-day [data-testid="stMetricLabel"] [data-testid="stMarkdownContainer"] {{
            white-space: normal;
        }}
        .st-key-spoty-dashboard-metrics [data-testid="stMetricValue"] p,
        .st-key-spoty-dashboard-day [data-testid="stMetricValue"] p {{
            white-space: normal !important;
            overflow-wrap: anywhere;
        }}
        [class*="st-key-spoty-compact-rank-"] {{
            gap: 4px !important;
        }}
        [class*="st-key-spoty-compact-rank-"] h3 {{
            font-size: 0.75rem;
        }}
        [class*="st-key-spoty-compact-rank-"] button {{
            display: flex;
            justify-content: space-between;
            min-height: 44px;
            padding: 0 4px;
            border: 0;
            color: white;
        }}
        [class*="st-key-spoty-compact-rank-"] button > div {{
            flex: 1 1 0;
            min-width: 0;
            overflow: hidden;
        }}
        [class*="st-key-spoty-compact-rank-"] button > div > span {{
            flex: 1 1 auto;
            min-width: 0;
        }}
        [class*="st-key-spoty-compact-rank-"] button [data-testid="stMarkdownContainer"] {{
            min-width: 0;
            flex: 1 1 auto;
            overflow: hidden;
        }}
        [class*="st-key-spoty-compact-rank-"] button p {{
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            font-size: 0.68rem;
            text-align: left;
        }}
        [class*="st-key-spoty-compact-rank-"] button::after {{
            flex: 0 0 auto;
            padding-left: 3px;
            font-size: 0.65rem;
        }}
        [data-testid="stDialog"]:has(.st-key-spoty-ranking-dialog-close) {{
            align-items: safe center;
        }}
        .st-key-spoty-calendar-grid {{
            display: grid !important;
            grid-template-columns: repeat(7, minmax(0, 1fr));
            gap: 3px !important;
        }}
        .st-key-spoty-calendar-grid > [data-testid="stLayoutWrapper"] {{
            min-width: 0;
        }}
        .st-key-spoty-calendar-grid button {{
            width: 100%;
            min-height: 44px;
            padding: 0;
            border-radius: 4px;
        }}
        .spoty-weekday {{
            color: inherit;
            font-size: 0.75rem;
            text-align: center;
        }}
        .spoty-recent-list {{
            display: grid;
            gap: 8px;
            max-height: 600px;
            overflow-y: auto;
        }}
        .spoty-recent-card {{
            display: flex;
            gap: 10px;
            min-width: 0;
            padding: 10px;
            border: 1px solid #536576;
            border-radius: 8px;
            background: #202936;
            color: #f8fafc;
        }}
        .spoty-recent-cover {{
            display: block;
            flex: 0 0 64px;
            width: 64px;
            height: 64px;
            object-fit: contain;
        }}
        .spoty-recent-cover-link {{
            display: block;
            flex: 0 0 64px;
            width: 64px;
            height: 64px;
        }}
        .spoty-cover-missing {{
            display: flex;
            align-items: center;
            justify-content: center;
            background: #34414c;
            font-size: 0.6rem;
            text-align: center;
        }}
        .spoty-recent-details {{
            min-width: 0;
            overflow-wrap: anywhere;
        }}
        .spoty-recent-details p {{
            margin: 0 0 4px;
        }}
        .spoty-recent-details a {{
            color: #f8fafc;
            font-weight: 600;
        }}
        .spoty-recent-time {{
            color: #cbd5e1;
            font-size: 0.75rem;
        }}
        .spoty-attribution {{
            display: inline-block;
            margin-top: 10px;
            padding: 6px;
            border-radius: 4px;
            background: #101010;
        }}
        .spoty-attribution img {{
            display: block;
            width: 70px;
            height: auto;
        }}
    }}
    </style>
    """)


def _calendar_color(count: int, maximum: int) -> str:
    if count == 0:
        return "#000000"
    if maximum <= 1:
        return "#22c55e"
    fraction = (count - 1) / (maximum - 1)
    start = colorsys.rgb_to_hls(34 / 255, 197 / 255, 94 / 255)
    end = colorsys.rgb_to_hls(239 / 255, 68 / 255, 68 / 255)
    hue_delta = (end[0] - start[0] + 0.5) % 1 - 0.5
    hue = (start[0] + fraction * hue_delta) % 1
    lightness = start[1] + fraction * (end[1] - start[1])
    saturation = start[2] + fraction * (end[2] - start[2])
    rgb = colorsys.hls_to_rgb(hue, lightness, saturation)
    return "#{:02x}{:02x}{:02x}".format(*(round(value * 255) for value in rgb))


def _select_calendar_day(selected: date) -> None:
    st.session_state["listening_day"] = selected


def render_mobile_calendar(
    year: int, month: int, daily_plays: Mapping[date, int], maximum: int,
    selected: date | None, first: date, last: date,
) -> None:
    rules = []
    for day in range(1, calendar.monthrange(year, month)[1] + 1):
        current = date(year, month, day)
        count = daily_plays.get(current, 0)
        key = f"spoty-calendar-{current.isoformat()}"
        color = _calendar_color(count, maximum)
        foreground = "white" if count == 0 else "#111827"
        border = "2px solid white" if current == selected else "1px solid white"
        opacity = "0.35" if not first <= current <= last else "1"
        rules.append(
            f".st-key-{key} button {{ background: {color} !important; "
            f"color: {foreground} !important; border: {border} !important; "
            f"opacity: {opacity}; }}"
        )
    with st.container(key="spoty-compact-calendar"):
        st.html(f"<style>{''.join(rules)}</style>")
        with st.container(key="spoty-calendar-grid"):
            for label in ("L", "M", "X", "J", "V", "S", "D"):
                st.html(f'<div class="spoty-weekday">{label}</div>')
            for week in calendar.Calendar(firstweekday=0).monthdayscalendar(year, month):
                for day in week:
                    if not day:
                        st.empty()
                        continue
                    current = date(year, month, day)
                    count = daily_plays.get(current, 0)
                    st.button(
                        str(day), key=f"spoty-calendar-{current.isoformat()}",
                        help=f"{current:%d/%m/%Y}: {count} escuchas",
                        on_click=_select_calendar_day, args=(current,), width="stretch",
                        disabled=not first <= current <= last,
                    )
        if isinstance(selected, date) and (selected.year, selected.month) == (year, month):
            st.caption(f"{selected:%d/%m/%Y} · {daily_plays.get(selected, 0)} escuchas")
        st.caption("Verde: 1 · rojo: máximo diario · negro: sin registros. Elige días del historial.")


@st.dialog("Detalle")
def _show_ranking_detail(name: str, artists: str, count: int) -> None:
    st.text(name, width="stretch")
    if artists:
        st.text(artists, width="stretch")
    st.metric("Escuchas", f"{count:,}")
    if st.button("Cerrar", key="spoty-ranking-dialog-close"):
        st.rerun()


def render_mobile_ranking(
    kind: str, heading: str, ranking: Sequence[RankingEntry], color: str,
) -> None:
    rules = []
    maximum = ranking[0]["Escuchas"]
    for index, row in enumerate(ranking, start=1):
        key = f"spoty-rank-{kind}-{index}"
        percentage = row["Escuchas"] / maximum * 100
        rules.append(
            f".st-key-{key} button {{ background: linear-gradient(90deg, "
            f"{color} {percentage:.2f}%, #27333d {percentage:.2f}%) !important; }}"
            f".st-key-{key} button::after {{ content: '{row['Escuchas']}'; }}"
        )
    with st.container(key=f"spoty-compact-rank-{kind}"):
        st.subheader(heading)
        st.html(f"<style>{''.join(rules)}</style>")
        for index, row in enumerate(ranking, start=1):
            name = re.sub(r"([\\`*_~\[\]])", r"\\\1", row["Nombre"])
            if st.button(
                f"{index}. {name}", key=f"spoty-rank-{kind}-{index}",
                help=f"{row['Nombre']} · {row['Escuchas']} escuchas", width="stretch",
            ) is True:
                artists = row["Artistas"]
                if not artists and kind in ("tracks", "albums"):
                    artists = "Sin datos"
                _show_ranking_detail(row["Nombre"], artists, row["Escuchas"])


def cover_url(images: object) -> str | None:
    if images is None or images == []:
        return None
    if not isinstance(images, list) or not isinstance(images[-1], str):
        LOGGER.warning("Se ha omitido una portada con datos no válidos.")
        return None
    candidate = images[-1]
    try:
        parts = urlsplit(candidate)
        valid = (
            parts.scheme == "https"
            and parts.hostname == "i.scdn.co"
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 443)
            and not parts.query
            and not parts.fragment
            and re.fullmatch(r"/image/[A-Za-z0-9]+", parts.path) is not None
        )
    except ValueError:
        valid = False
    if not valid:
        LOGGER.warning("Se ha omitido una portada con una dirección no admitida.")
        return None
    return candidate


def render_mobile_recent(rows: Sequence[RecentEntry]) -> None:
    cards = []
    for row in rows:
        name = html.escape(row["name"])
        artists = html.escape(row["artists"] or "Sin datos")
        timestamp = html.escape(row["timestamp"])
        track_id, album_id = row["track_id"], row["album_id"]
        if SPOTIFY_ID.fullmatch(track_id):
            name = (
                f'<a href="https://open.spotify.com/track/{track_id}" '
                f'target="_blank" rel="noopener noreferrer">{name}</a>'
            )
        if row["image"]:
            image = html.escape(row["image"], quote=True)
            cover = (
                f'<img class="spoty-recent-cover" src="{image}" '
                'alt="Sin portada" aria-label="Portada del álbum" width="64" height="64" '
                'loading="lazy" decoding="async" referrerpolicy="no-referrer">'
            )
            if album_id and SPOTIFY_ID.fullmatch(album_id):
                cover = (
                    f'<a class="spoty-recent-cover-link" '
                    f'href="https://open.spotify.com/album/{album_id}" '
                    'target="_blank" rel="noopener noreferrer" '
                    f'aria-label="Abrir álbum en Spotify">{cover}</a>'
                )
        else:
            cover = '<span class="spoty-recent-cover spoty-cover-missing">Sin portada</span>'
        cards.append(
            '<article class="spoty-recent-card" role="listitem">'
            f'{cover}<div class="spoty-recent-details"><p>{name}</p>'
            f'<p>{artists}</p><time class="spoty-recent-time">{timestamp}</time>'
            '</div></article>'
        )
    logo = base64.b64encode(LOGO.read_bytes()).decode("ascii")
    with st.container(key="spoty-compact-recent"):
        st.html(
            '<div class="spoty-recent-list" role="list" aria-label="Escuchas recientes">'
            + "".join(cards)
            + '</div><a class="spoty-attribution" href="https://open.spotify.com/" '
            'target="_blank" rel="noopener noreferrer" aria-label="Spotify">'
            f'<img src="data:image/svg+xml;base64,{logo}" alt="Spotify"></a>'
        )
