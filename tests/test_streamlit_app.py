import os
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pyarrow as pa
from streamlit.testing.v1 import AppTest

from mobile_dashboard import cover_url, render_recent_cards
from spoty_data_reader import SpotySnapshot
from streamlit_app import (
    COMPACT_BREAKPOINT,
    COMPACT_ONLY_CONTAINERS, WIDE_ONLY_CONTAINERS,
    SMALL_HORIZONTAL_DASHBOARD, VERTICAL_DASHBOARD,
    browser_timezone, growth_period_bounds, listening_growth, load_snapshot, main, render_dashboard,
    render_listening_calendar, render_listening_day, render_listening_growth,
    snapshot_reader,
)


class DashboardStartupTest(unittest.TestCase):
    def test_application_entry_point_opens_the_public_summary(self):
        app = AppTest.from_file(Path(__file__).resolve().parents[1] / "streamlit_app.py")
        with (
            patch.dict(os.environ, {"SPOTY_DATA_READ_TOKEN": "test-startup", "SPOTY_DATA_CORE": "0"}),
            patch("streamlit.context", SimpleNamespace(timezone="UTC")),
            patch("spoty_data_reader.GitHubDataReader") as reader,
        ):
            reader.return_value.load.return_value = SpotySnapshot("commit", (), (), (), ())
            app.run()

        self.assertFalse(app.exception, [item.message for item in app.exception])
        self.assertFalse(app.error)
        self.assertEqual(app.title[0].value, "spoty · Resumen de escuchas")


class DashboardChartTest(unittest.TestCase):
    def test_dashboard_uses_fluid_auto_layout_for_all_regions(self):
        snapshot = SpotySnapshot("abcdef123", (), (), (), ())
        with patch("streamlit_app.render_layout") as layout, patch(
            "streamlit_app.render_mobile_styles",
        ):
            render_dashboard(snapshot, timezone.utc)

        options = layout.call_args.kwargs
        self.assertEqual(options["key"], "spoty-dashboard")
        self.assertEqual(options["orientation"], "auto")
        self.assertEqual(options["height"], "fluid")
        self.assertEqual(options["compact"].max_width, COMPACT_BREAKPOINT)
        self.assertEqual(options["compact"].max_height, COMPACT_BREAKPOINT)
        self.assertEqual(options["compact"].compact_only, COMPACT_ONLY_CONTAINERS)
        self.assertEqual(options["compact"].wide_only, WIDE_ONLY_CONTAINERS)
        self.assertIn("spoty-compact-growth", options["compact"].compact_only)
        self.assertIn("spoty-desktop-growth", options["compact"].wide_only)
        self.assertEqual(
            set(options["regions"]),
            {
                "metrics", "growth", "calendar", "day", "ranking-controls", "ranking",
                "artist-ranking", "album-ranking", "recent",
            },
        )
        self.assertEqual(
            options["horizontal"].areas,
            (
                ("metrics", "metrics", "metrics", "metrics", "metrics", "metrics"),
                ("growth", "growth", "growth", "growth", "growth", "growth"),
                ("calendar", "calendar", "calendar", "day", "day", "day"),
                ("ranking-controls", "ranking-controls", "ranking-controls", "ranking-controls", "ranking-controls", "ranking-controls"),
                ("ranking", "ranking", "artist-ranking", "artist-ranking", "album-ranking", "album-ranking"),
                ("recent", "recent", "recent", "recent", "recent", "recent"),
            ),
        )
        self.assertEqual(
            options["vertical"].areas,
            (
                ("metrics",), ("growth",), ("calendar",), ("day",),
                ("ranking-controls",), ("ranking",), ("artist-ranking",),
                ("album-ranking",), ("recent",),
            ),
        )

    def test_summary_shows_tracks_albums_and_artists_without_duplicate_song_counts(self):
        app = AppTest.from_string("""
from datetime import timezone
from spoty_data_reader import SpotySnapshot
from streamlit_app import render_dashboard

render_dashboard(SpotySnapshot(
    "abcdef123",
    (
        {"track_id": "first", "played_at": 1704067200},
        {"track_id": "first", "played_at": 1704067201},
    ),
    ({"id": "first"}, {"id": "second"}, {"id": "third"}),
    ({"id": "artist"},),
    ({"id": "album1"}, {"id": "album2"}),
), timezone.utc)
""").run()
        self.assertFalse(app.exception)
        self.assertEqual(
            [(metric.label, metric.value) for metric in list(app.metric)[:4]],
            [
                ("Escuchas", "2"),
                ("Canciones en catálogo", "3"),
                ("Álbumes en catálogo", "2"),
                ("Artistas en catálogo", "1"),
            ],
        )

    def test_chart_counts_tracks_separately_and_labels_ranking(self):
        events = tuple(
            {"track_id": track_id, "played_at": 1793959200 + index}
            for index, track_id in enumerate(["first", "second", "first", "missing"])
        )
        snapshot = SpotySnapshot(
            commit="abcdef123",
            listening_events=events,
            tracks=(
                {"id": "first", "name": "Same name", "artists_ids": ["artist"]},
                {"id": "second", "name": "Same name", "artists_ids": ["artist"]},
            ),
            artists=({"id": "artist", "name": "Artist"},),
            albums=(),
        )
        with patch("streamlit_app.st") as streamlit, patch("mobile_dashboard.st", streamlit):
            streamlit.session_state = {}
            streamlit.selectbox.side_effect = lambda *_, **kwargs: (
                10 if kwargs.get("key") == "ranking_limit" else "Todo"
            )
            streamlit.date_input.return_value = datetime.fromtimestamp(
                events[0]["played_at"], timezone.utc,
            ).date()
            render_dashboard(snapshot, timezone.utc)
        chart = next(
            call.args[0] for call in streamlit.altair_chart.call_args_list
            if "Etiqueta" in call.args[0].data.columns
        )
        rows = chart.data.to_dict("records")
        self.assertEqual([row["Escuchas"] for row in rows], [2, 1, 1])
        self.assertEqual(
            [row["Etiqueta"] for row in rows],
            ["1. Same name · Artist", "2. Same name · Artist", "3. missing"],
        )
        spec = chart.to_dict()
        self.assertEqual(spec["layer"][0]["mark"]["type"], "bar")
        self.assertEqual(spec["layer"][1]["mark"]["type"], "text")
        self.assertFalse(spec["layer"][1]["mark"]["aria"])
        self.assertEqual(spec["layer"][2]["mark"]["type"], "text")
        self.assertEqual(spec["layer"][0]["encoding"]["x"]["axis"]["tickMinStep"], 1)
        self.assertTrue(
            any("Todo el historial guardado" in call.args[0] for call in streamlit.caption.call_args_list)
        )

    def render_ranking_charts(self, snapshot, limit=10):
        with patch("streamlit_app.st") as streamlit, patch("mobile_dashboard.st", streamlit):
            streamlit.session_state = {}
            streamlit.selectbox.side_effect = lambda *_, **kwargs: (
                limit if kwargs.get("key") == "ranking_limit" else "Todo"
            )
            streamlit.date_input.return_value = date(2024, 1, 1)
            render_dashboard(snapshot, timezone.utc)
        charts = [
            call.args[0] for call in streamlit.altair_chart.call_args_list
            if "Etiqueta" in call.args[0].data.columns
        ]
        return streamlit, charts

    def test_artist_and_album_rankings_count_plays_by_id_and_handle_missing_metadata(self):
        track_ids = [
            "first", "first", "first", "second", "second",
            "third", "missing", "missing", "missing", "missing",
        ]
        snapshot = SpotySnapshot(
            "commit",
            tuple(
                {"track_id": track_id, "played_at": 1704067200 + index * 86400}
                for index, track_id in enumerate(track_ids)
            ),
            (
                {"id": "first", "name": "Compartida", "artists_ids": ["a", "a", "b"], "album_id": "album1"},
                {"id": "second", "name": "Compartida", "artists_ids": ["b"], "album_id": "album1"},
                {"id": "third", "name": "Tercera", "artists_ids": ["missing-artist"], "album_id": "album2"},
            ),
            ({"id": "a", "name": "Mismo"}, {"id": "b", "name": "Mismo"}),
            ({"id": "album1", "name": "Álbum A", "artists": ["a", "b"]},),
        )
        _, charts = self.render_ranking_charts(snapshot)
        self.assertEqual(len(charts), 3)
        songs, artists, albums = [chart.data.to_dict("records") for chart in charts]
        self.assertEqual([row["Escuchas"] for row in songs], [4, 3, 2, 1])
        self.assertEqual(
            [(row["Etiqueta"], row["Escuchas"]) for row in artists],
            [("1. Mismo", 5), ("2. Mismo", 3), ("3. missing-artist", 1)],
        )
        self.assertEqual(
            [(row["Etiqueta"], row["Escuchas"]) for row in albums],
            [("1. Álbum A · Mismo, Mismo", 5), ("2. album2", 1)],
        )
        artist_tooltips = charts[1].to_dict()["layer"][0]["encoding"]["tooltip"]
        album_tooltips = charts[2].to_dict()["layer"][0]["encoding"]["tooltip"]
        self.assertEqual([item["field"] for item in artist_tooltips], ["Nombre", "Escuchas"])
        self.assertEqual([item["field"] for item in album_tooltips], ["Nombre", "Artistas", "Escuchas"])

    def test_rankings_limit_results_and_show_all_when_fewer_are_available(self):
        track_ids = [f"track-{index}" for index in range(12) for _ in range(index + 1)]
        snapshot = SpotySnapshot(
            "commit",
            tuple(
                {"track_id": track_id, "played_at": 1704067200 + index}
                for index, track_id in enumerate(track_ids)
            ),
            tuple(
                {"id": f"track-{index}", "artists_ids": [f"artist-{index}"], "album_id": f"album-{index}"}
                for index in range(12)
            ),
            tuple({"id": f"artist-{index}", "name": f"Artista {index}"} for index in range(12)),
            tuple({"id": f"album-{index}", "name": f"Álbum {index}"} for index in range(12)),
        )
        for limit, expected in ((10, list(range(12, 2, -1))), (20, list(range(12, 0, -1)))):
            with self.subTest(limit=limit):
                _, charts = self.render_ranking_charts(snapshot, limit=limit)
                self.assertEqual(len(charts), 3)
                for chart in charts:
                    self.assertEqual(chart.data["Escuchas"].tolist(), expected)

    def test_shared_selector_updates_all_rankings(self):
        app = AppTest.from_string("""
from datetime import timezone
from unittest.mock import patch
from spoty_data_reader import SpotySnapshot
from streamlit_app import render_dashboard

snapshot = SpotySnapshot(
    "commit",
    tuple(
        {"track_id": f"track-{index}", "played_at": 1704067200 + index * 200 + play}
        for index in range(105) for play in range(index + 1)
    ),
    tuple(
        {"id": f"track-{index}", "artists_ids": [f"artist-{index}"], "album_id": f"album-{index}"}
        for index in range(105)
    ),
    tuple({"id": f"artist-{index}"} for index in range(105)),
    tuple({"id": f"album-{index}"} for index in range(105)),
)
with patch("streamlit_app.render_listening_growth"), patch(
    "streamlit_app.render_listening_calendar"
), patch("streamlit_app.render_listening_day"):
    render_dashboard(snapshot, timezone.utc)
""").run(timeout=30)

        self.assertFalse(app.exception)
        self.assertEqual(len(app.selectbox), 1)
        self.assertEqual(app.selectbox(key="ranking_limit").options, ["5", "10", "20", "50", "100"])
        self.assertEqual(app.selectbox(key="ranking_limit").value, 10)

        for index, limit in enumerate((10, 5, 20, 50, 100, 10)):
            with self.subTest(limit=limit):
                if index:
                    app.selectbox(key="ranking_limit").select(limit).run(timeout=30)
                self.assertFalse(app.exception)
                self.assertEqual(
                    [heading.value for heading in app.subheader if heading.value.startswith("Top ")],
                    [
                        f"Top {limit} canciones por escuchas registradas",
                        f"Top {limit} artistas por escuchas registradas",
                        f"Top {limit} álbumes por escuchas registradas",
                    ],
                )
                charts = app.get("vega_lite_chart")
                self.assertEqual(len(charts), 3)
                for chart in charts:
                    data = pa.ipc.open_stream(chart.proto.datasets[0].data.data).read_all()
                    self.assertEqual(data.num_rows, limit)
                    self.assertEqual(
                        data.column("Escuchas").to_pylist(),
                        list(range(105, 105 - limit, -1)),
                    )
                for kind in ("tracks", "artists", "albums"):
                    self.assertIsNotNone(app.button(key=f"spoty-rank-{kind}-{limit}"))
                    self.assertNotIn(
                        f"spoty-rank-{kind}-{limit + 1}", [button.key for button in app.button],
                    )

    def test_rankings_without_artist_or_album_metadata_show_an_explanation(self):
        snapshot = SpotySnapshot(
            "commit", ({"track_id": "missing", "played_at": 1704067200},), (), (), (),
        )
        streamlit, charts = self.render_ranking_charts(snapshot)
        self.assertEqual(len(charts), 1)
        self.assertEqual(
            sum(
                call.args[0] == "No hay escuchas con metadatos para este ranking."
                for call in streamlit.info.call_args_list
            ),
            2,
        )

    def test_empty_history_does_not_render_chart(self):
        snapshot = SpotySnapshot("abcdef123", (), (), (), ())
        with patch("streamlit_app.st") as streamlit, patch("mobile_dashboard.st", streamlit):
            streamlit.selectbox.return_value = 10
            render_dashboard(snapshot, timezone.utc)
        streamlit.altair_chart.assert_not_called()
        self.assertEqual(streamlit.info.call_count, 5)


class DashboardRefreshTest(unittest.TestCase):
    def test_explicit_refresh_rechecks_github_without_discarding_the_cached_reader(self):
        token = "test-dashboard-cache"
        self.addCleanup(snapshot_reader.clear, token, False)
        self.addCleanup(load_snapshot.clear, token, False)
        with (
            patch.dict(os.environ, {"SPOTY_DATA_READ_TOKEN": token, "SPOTY_DATA_CORE": "0"}),
            patch("streamlit_app.GitHubDataReader") as reader,
            patch("streamlit_app.browser_timezone", return_value=timezone.utc),
            patch("streamlit_app.render_dashboard"),
        ):
            reader.return_value.load.return_value = SpotySnapshot("commit", (), (), (), ())
            app = AppTest.from_string("from streamlit_app import main; main()").run()
            app.run()
            reader.return_value.load.assert_called_once()

            app.button[0].click().run()
            self.assertFalse(app.exception)
            self.assertEqual(reader.return_value.load.call_count, 2)
            reader.assert_called_once_with(token=token, use_data_core=False)


class BrowserTimezoneTest(unittest.TestCase):
    def test_browser_timezone_is_required_and_invalid_names_are_reported(self):
        self.assertEqual(browser_timezone("Europe/Madrid").key, "Europe/Madrid")
        for value in (None, "", "Not/A_Real_Zone", "../invalid"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                browser_timezone(value)

        with patch("streamlit_app.st") as streamlit, patch("streamlit_app.load_snapshot") as load:
            streamlit.context.timezone = None
            main()
        streamlit.error.assert_called_once_with(
            "No se pudo detectar la zona horaria del navegador.",
        )
        load.assert_not_called()

    def test_the_same_listen_is_grouped_by_each_devices_local_day(self):
        timestamp = int(datetime.fromisoformat("2024-05-01T22:30:00+00:00").timestamp())
        snapshot = SpotySnapshot(
            "commit", ({"track_id": "track", "played_at": timestamp},), (), (), (),
        )
        for zone, expected_counts, expected_day in (
            (ZoneInfo("Europe/Madrid"), [0, 1], 2),
            (ZoneInfo("America/Los_Angeles"), [1, 0], 1),
        ):
            with self.subTest(zone=zone.key):
                rows = listening_growth(
                    snapshot, date(2024, 5, 1), date(2024, 5, 2), zone,
                )
                self.assertEqual(rows["Escuchas"].tolist(), expected_counts)
                with patch("streamlit_app.st") as streamlit, patch("mobile_dashboard.st", streamlit):
                    streamlit.session_state = {"calendar_year": 2024, "calendar_month": 5}
                    render_listening_calendar(snapshot, zone)
                days = streamlit.altair_chart.call_args.args[0].data
                self.assertEqual(days.loc[days["Dia"] == expected_day, "Escuchas"].iloc[0], 1)

    def test_summary_and_recent_cards_use_the_same_local_timestamp(self):
        timestamp = int(datetime.fromisoformat("2024-05-01T22:30:00+00:00").timestamp())
        snapshot = SpotySnapshot(
            "commit", ({"track_id": "track", "played_at": timestamp},), (), (), (),
        )
        for zone, expected in (
            (ZoneInfo("Europe/Madrid"), "2024-05-02 00:30"),
            (ZoneInfo("America/Los_Angeles"), "2024-05-01 15:30"),
        ):
            with self.subTest(zone=zone.key), patch("streamlit_app.st") as streamlit, patch(
                "mobile_dashboard.st", streamlit,
            ), patch("streamlit_app.render_recent_cards") as recent:
                streamlit.session_state = {}
                streamlit.selectbox.side_effect = lambda *_, **kwargs: (
                    10 if kwargs.get("key") == "ranking_limit" else "Todo"
                )
                streamlit.date_input.return_value = datetime.fromtimestamp(timestamp, zone).date()
                render_dashboard(snapshot, zone)
                streamlit.caption.assert_any_call(f"Ultima escucha registrada: {expected}")
                self.assertEqual(recent.call_args.args[0][0]["timestamp"], expected)

    def test_recent_plays_use_cards_without_a_table_or_a_viewport_gate(self):
        snapshot = SpotySnapshot(
            "commit", ({"track_id": "track", "played_at": 1714602600},), (), (), (),
        )
        with patch("streamlit_app.render_layout") as layout, patch(
            "streamlit_app.st",
        ) as streamlit, patch("mobile_dashboard.st", streamlit):
            render_dashboard(snapshot, timezone.utc)
            options = layout.call_args.kwargs
            options["regions"]["recent"]()

        streamlit.dataframe.assert_not_called()
        self.assertIn('class="spoty-recent-card"', streamlit.html.call_args.args[0])
        container_key = streamlit.container.call_args.kwargs["key"]
        self.assertNotIn(container_key, options["compact"].compact_only)
        self.assertNotIn(container_key, options["compact"].wide_only)

    def test_hourly_counts_handle_both_daylight_saving_transitions(self):
        zone = ZoneInfo("Europe/Madrid")
        for timestamps, day, expected in (
            (
                ("2024-03-31T00:30:00+00:00", "2024-03-31T01:30:00+00:00"),
                date(2024, 3, 31), {1: 1, 2: 0, 3: 1},
            ),
            (
                ("2024-10-27T00:30:00+00:00", "2024-10-27T01:30:00+00:00"),
                date(2024, 10, 27), {1: 0, 2: 2, 3: 0},
            ),
        ):
            events = tuple(
                {"track_id": "track", "played_at": int(datetime.fromisoformat(value).timestamp())}
                for value in timestamps
            )
            snapshot = SpotySnapshot("commit", events, (), (), ())
            with self.subTest(day=day), patch("streamlit_app.st") as streamlit:
                streamlit.date_input.return_value = day
                render_listening_day(snapshot, zone)
                chart = streamlit.altair_chart.call_args.args[0].data
                for hour, count in expected.items():
                    self.assertEqual(chart.iloc[hour]["Escuchas"], count)
                self.assertEqual(chart["Escuchas"].sum(), 2)
                self.assertEqual(len(streamlit.dataframe.call_args.args[0]), 2)


class ListeningGrowthTest(unittest.TestCase):
    def test_distinct_counts_carry_into_period_and_include_zero_days(self):
        events = tuple(
            {"track_id": track, "played_at": int(datetime.fromisoformat(time).timestamp())}
            for track, time in [
                ("a", "2024-01-01T23:30:00+00:00"),
                ("a", "2024-01-03T00:00:00+00:00"),
                ("b", "2024-01-03T01:00:00+00:00"),
                ("missing", "2024-01-03T23:30:00+00:00"),
                ("c", "2024-01-04T00:30:00+01:00"),
            ]
        )
        snapshot = SpotySnapshot("commit", events, (
            {"id": "a", "album_id": "album1", "artists_ids": ["one", "two"]},
            {"id": "b", "album_id": "album1", "artists_ids": ["two", "three"]},
            {"id": "c", "album_id": "album2", "artists_ids": ["three"]},
        ), (), ())
        rows = listening_growth(
            snapshot, date(2024, 1, 2), date(2024, 1, 4), timezone.utc,
        ).to_dict("records")
        self.assertEqual(rows, [
            {"Fecha": "2024-01-02", "FechaFin": "2024-01-03", "Escuchas": 0, "Canciones": 1, "Artistas": 2, "Álbumes": 1},
            {"Fecha": "2024-01-03", "FechaFin": "2024-01-04", "Escuchas": 4, "Canciones": 4, "Artistas": 3, "Álbumes": 2},
            {"Fecha": "2024-01-04", "FechaFin": "2024-01-05", "Escuchas": 0, "Canciones": 4, "Artistas": 3, "Álbumes": 2},
        ])

    def test_calendar_periods_use_the_supplied_today(self):
        today = date(2024, 3, 31)
        first, last = date(2022, 1, 1), today
        expected = {
            "Todo": first, "Último año": date(2023, 3, 31),
            "Últimos 6 meses": date(2023, 9, 30),
            "Último mes": date(2024, 2, 29), "Últimos 7 días": date(2024, 3, 25),
        }
        for period, start in expected.items():
            with self.subTest(period=period):
                self.assertEqual(growth_period_bounds(period, today, first, last), (start, today))
        self.assertEqual(
            growth_period_bounds("Últimos 7 días", date(2025, 1, 2), first, last),
            (date(2024, 12, 27), date(2025, 1, 2)),
        )

    def test_combined_chart_has_independent_y_scales(self):
        snapshot = SpotySnapshot(
            "commit", ({"track_id": "a", "played_at": 1704067200},),
            ({"id": "a", "album_id": "album", "artists_ids": ["artist"]},), (), (),
        )
        with patch("streamlit_app.st") as streamlit:
            streamlit.selectbox.return_value = "Todo"
            render_listening_growth(snapshot, timezone.utc)
        spec = streamlit.altair_chart.call_args_list[0].args[0].to_dict()
        self.assertEqual(spec["resolve"]["scale"]["y"], "independent")
        self.assertEqual(spec["layer"][0]["mark"]["type"], "bar")
        self.assertEqual(spec["layer"][0]["mark"]["binSpacing"], 0)
        self.assertEqual(spec["layer"][0]["mark"]["orient"], "vertical")
        self.assertEqual(spec["layer"][0]["encoding"]["x2"]["field"], "FechaFin")
        self.assertEqual(spec["layer"][0]["encoding"]["y"]["scale"], {
            "domain": [0, 1], "nice": False, "padding": 0,
        })
        self.assertEqual(spec["layer"][0]["encoding"]["y2"]["datum"], 0)
        self.assertEqual(spec["layer"][1]["mark"]["type"], "line")
        self.assertEqual(spec["layer"][1]["transform"][0]["fold"], ["Canciones", "Artistas", "Álbumes"])

    def test_scales_use_full_history_for_bars_and_period_for_lines(self):
        events = tuple(
            {"track_id": track, "played_at": int(datetime.fromisoformat(day).timestamp()) + second}
            for track, day, count in [
                ("a", "2024-01-01T00:00:00+00:00", 5),
                ("b", "2024-01-02T00:00:00+00:00", 1),
                ("c", "2024-01-03T00:00:00+00:00", 1),
                ("c", "2024-01-04T00:00:00+00:00", 6),
            ]
            for second in range(count)
        )
        snapshot = SpotySnapshot("commit", events, (
            {"id": "a", "album_id": "one", "artists_ids": ["one"]},
            {"id": "b", "album_id": "two", "artists_ids": ["one"]},
            {"id": "c", "album_id": "three", "artists_ids": ["one", "two"]},
        ), (), ())
        for start, end, expected_domain, expected_ticks in [
            (date(2024, 1, 2), date(2024, 1, 3), [1, 3], []),
            (date(2024, 1, 1), date(2024, 1, 1), [1, 2], []),
            (date(2023, 12, 31), date(2023, 12, 31), [0, 1], [0]),
        ]:
            with self.subTest(start=start):
                with patch("streamlit_app.st") as streamlit, patch(
                    "streamlit_app.growth_period_bounds", return_value=(start, end),
                ):
                    render_listening_growth(snapshot, timezone.utc)
                spec = streamlit.altair_chart.call_args_list[0].args[0].to_dict()
                bars = spec["layer"][0]["encoding"]["y"]
                lines = spec["layer"][1]["encoding"]["y"]
                self.assertEqual(bars["scale"]["domain"], [0, 6])
                self.assertFalse(bars["axis"]["grid"])
                self.assertEqual(lines["scale"]["domain"], expected_domain)
                self.assertFalse(lines["scale"]["zero"])
                self.assertEqual(lines["axis"]["values"], expected_ticks)
                self.assertTrue(lines["axis"]["grid"])
                streamlit.caption.assert_not_called()

    def test_line_grid_has_quarter_thousand_steps_with_major_labels_only(self):
        snapshot = SpotySnapshot(
            "commit", ({"track_id": "a", "played_at": 1704067200},), (), (), (),
        )
        for lower, upper, ticks in [
            (4608, 6309, [4750, 5000, 5250, 5500, 5750, 6000, 6250]),
            (1000, 3000, [1000, 1250, 1500, 1750, 2000, 2250, 2500, 2750, 3000]),
            (5100, 5900, [5250, 5500, 5750]),
        ]:
            with self.subTest(limits=(lower, upper)):
                data = listening_growth(
                    snapshot, date(2024, 1, 1), date(2024, 1, 1), timezone.utc,
                )
                data["Canciones"] = upper
                data["Artistas"] = lower
                data["Álbumes"] = lower
                with patch("streamlit_app.st") as streamlit, patch(
                    "streamlit_app.listening_growth", return_value=data,
                ):
                    streamlit.selectbox.return_value = "Todo"
                    render_listening_growth(snapshot, timezone.utc)
                spec = streamlit.altair_chart.call_args_list[0].args[0].to_dict()
                y = spec["layer"][1]["encoding"]["y"]
                self.assertEqual(y["scale"]["domain"], [lower, upper])
                self.assertEqual(y["axis"]["values"], ticks)
                self.assertEqual(
                    y["axis"]["labelExpr"],
                    "datum.value % 1000 === 0 ? format(datum.value, 'd') : ''",
                )
                self.assertEqual(y["axis"]["gridOpacity"]["expr"], "datum.value % 1000 === 0 ? 0.5 : 0.15")
                self.assertEqual(y["axis"]["gridWidth"]["expr"], "datum.value % 1000 === 0 ? 1 : 0.5")


class ListeningDayTest(unittest.TestCase):
    @staticmethod
    def snapshot():
        events = tuple(
            {"track_id": track, "played_at": int(datetime.fromisoformat(time).timestamp())}
            for track, time in [
                ("before", "2024-02-28T23:59:59+00:00"),
                ("a", "2024-02-29T00:00:00+00:00"),
                ("a", "2024-02-29T00:30:00+00:00"),
                ("b", "2024-02-29T13:15:00+00:00"),
                ("missing", "2024-03-01T00:30:00+01:00"),
                ("after", "2024-03-01T00:00:00+00:00"),
                ("after", "2024-03-03T08:00:00+00:00"),
            ]
        )
        return SpotySnapshot("commit", events, (
            {"id": "a", "name": "Primera", "artists_ids": ["one", "two"], "album_id": "album"},
            {"id": "b", "name": "Segunda", "artists_ids": ["two", "three"], "album_id": "album"},
        ), (
            {"id": "one", "name": "Uno"}, {"id": "two", "name": "Dos"},
        ), ())

    def create_day_app(self):
        return AppTest.from_string(f"""
from datetime import timezone
from spoty_data_reader import SpotySnapshot
from streamlit_app import render_listening_day

render_listening_day({self.snapshot()!r}, timezone.utc)
""").run()

    def test_chart_counts_all_utc_hours_and_excludes_other_days(self):
        with patch("streamlit_app.st") as streamlit:
            streamlit.date_input.return_value = date(2024, 2, 29)
            render_listening_day(self.snapshot(), timezone.utc)
        streamlit.date_input.assert_called_once_with(
            "Día", value=None,
            min_value=date(2024, 2, 28), max_value=date(2024, 3, 3),
            format="DD/MM/YYYY", key="listening_day",
        )
        chart = streamlit.altair_chart.call_args.args[0]
        rows = chart.data.to_dict("records")
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows[0], {"Hora": "00:00", "Escuchas": 2})
        self.assertEqual(rows[1], {"Hora": "01:00", "Escuchas": 0})
        self.assertEqual(rows[13], {"Hora": "13:00", "Escuchas": 1})
        self.assertEqual(rows[23], {"Hora": "23:00", "Escuchas": 1})
        self.assertEqual(sum(row["Escuchas"] for row in rows), 4)
        spec = chart.to_dict()
        self.assertEqual(spec["mark"]["type"], "bar")
        self.assertEqual(spec["encoding"]["x"]["sort"], [f"{hour:02d}:00" for hour in range(24)])
        self.assertEqual(
            [item["field"] for item in spec["encoding"]["tooltip"]], ["Hora", "Escuchas"],
        )

    def test_empty_day_keeps_all_hours_and_a_visible_scale(self):
        with patch("streamlit_app.st") as streamlit:
            streamlit.date_input.return_value = date(2024, 3, 2)
            render_listening_day(self.snapshot(), timezone.utc)
        chart = streamlit.altair_chart.call_args.args[0]
        self.assertEqual(chart.data["Escuchas"].tolist(), [0] * 24)
        self.assertEqual(chart.to_dict()["encoding"]["y"]["scale"]["domain"], [0, 1])

    def test_tied_top_song_is_identified_as_one_of_the_leaders(self):
        snapshot = self.snapshot()
        extra = {
            "track_id": "a",
            "played_at": int(datetime.fromisoformat("2024-03-01T01:00:00+00:00").timestamp()),
        }
        snapshot = SpotySnapshot(
            snapshot.commit, snapshot.listening_events + (extra,),
            snapshot.tracks, snapshot.artists, snapshot.albums,
        )
        with patch("streamlit_app.st") as streamlit:
            streamlit.date_input.return_value = date(2024, 3, 1)
            render_listening_day(snapshot, timezone.utc)
        streamlit.caption.assert_any_call(
            "Una de las canciones más escuchadas: after (1 reproducción).",
        )

    def test_selecting_a_day_updates_metrics_and_play_details(self):
        app = self.create_day_app()
        self.assertFalse(app.exception)
        self.assertEqual(app.date_input(key="listening_day").value, date(2024, 3, 3))

        app.date_input(key="listening_day").set_value(date(2024, 2, 29)).run()
        self.assertFalse(app.exception)
        self.assertEqual(
            [(metric.label, metric.value) for metric in app.metric],
            [
                ("Escuchas del día", "4"),
                ("Canciones distintas", "3"),
                ("Artistas distintos", "3"),
                ("Álbumes distintos", "1"),
            ],
        )
        self.assertIn(
            "Canción más escuchada: Primera · Uno, Dos (2 reproducciones).",
            [caption.value for caption in app.caption],
        )
        self.assertEqual(app.dataframe[0].value.to_dict("records"), [
            {"Hora": "23:30:00", "Canción": "missing", "Artistas": "Sin datos"},
            {"Hora": "13:15:00", "Canción": "Segunda", "Artistas": "Dos, three"},
            {"Hora": "00:30:00", "Canción": "Primera", "Artistas": "Uno, Dos"},
            {"Hora": "00:00:00", "Canción": "Primera", "Artistas": "Uno, Dos"},
        ])

        app.date_input(key="listening_day").set_value(date(2024, 3, 2)).run()
        self.assertFalse(app.exception)
        self.assertEqual([metric.value for metric in app.metric], ["0", "0", "0", "0"])
        self.assertIn("No hay escuchas registradas en este día.", app.info[0].value)
        self.assertEqual(len(app.get("vega_lite_chart")), 1)
        self.assertFalse(app.dataframe)

    def test_cleared_date_requests_a_selection(self):
        with patch("streamlit_app.st") as streamlit:
            streamlit.date_input.return_value = None
            render_listening_day(self.snapshot(), timezone.utc)
        streamlit.info.assert_called_once_with("Selecciona un día para consultar sus escuchas.")
        streamlit.altair_chart.assert_not_called()


class ListeningCalendarTest(unittest.TestCase):
    def render_month(self, timestamps, month):
        events = tuple(
            {"track_id": "track", "played_at": int(datetime.fromisoformat(value).timestamp())}
            for value in timestamps
        )
        snapshot = SpotySnapshot("abcdef123", events, (), (), ())
        with patch("streamlit_app.st") as streamlit, patch("mobile_dashboard.st", streamlit):
            selected = datetime.fromisoformat(f"{month}-01")
            streamlit.session_state = {
                "calendar_year": selected.year, "calendar_month": selected.month,
            }
            render_listening_calendar(snapshot, timezone.utc)
        return streamlit, streamlit.altair_chart.call_args.args[0]

    def test_calendar_counts_utc_days_and_includes_leap_day_and_zeroes(self):
        streamlit, chart = self.render_month([
            "2024-02-01T00:00:00+00:00",
            "2024-02-01T23:59:59+00:00",
            "2024-03-01T00:30:00+01:00",
            "2024-03-01T00:00:00+00:00",
        ], "2024-02")
        rows = chart.data.to_dict("records")
        self.assertEqual(len(rows), 29)
        self.assertEqual(rows[0], {
            "Fecha": "2024-02-01", "Dia": 1, "DiaSemana": "Jue", "Semana": 0, "Escuchas": 2,
        })
        self.assertEqual(rows[1]["Escuchas"], 0)
        self.assertEqual(rows[-1]["Fecha"], "2024-02-29")
        self.assertEqual(rows[-1]["Escuchas"], 1)
        self.assertEqual(sum(row["Escuchas"] for row in rows), 3)
        self.assertEqual(
            list(streamlit.selectbox.call_args.kwargs["options"]), [2, 3],
        )
        spec = chart.to_dict()
        cells = spec["layer"][0]
        self.assertEqual(cells["mark"]["type"], "rect")
        color = cells["encoding"]["color"]
        self.assertEqual(color["condition"], {
            "test": "(datum.Escuchas === 0)", "value": "#000000",
        })
        self.assertEqual(color["scale"]["domain"], [1, 2])
        self.assertEqual(color["scale"]["range"], ["#22c55e", "#ef4444"])
        self.assertFalse(color["scale"]["zero"])
        self.assertEqual(
            [item["field"] for item in cells["encoding"]["tooltip"]], ["Fecha", "Escuchas"],
        )
        self.assertEqual(spec["layer"][1]["encoding"]["text"]["field"], "Dia")

    def test_calendar_keeps_empty_months_across_year_boundary(self):
        streamlit, chart = self.render_month([
            "2023-12-31T23:59:59+00:00",
            "2024-02-01T00:00:00+00:00",
        ], "2024-01")
        self.assertEqual(
            list(streamlit.selectbox.call_args_list[0].kwargs["options"]), [2024, 2023],
        )
        self.assertEqual(
            list(streamlit.selectbox.call_args_list[1].kwargs["options"]), [1, 2],
        )
        rows = chart.data.to_dict("records")
        self.assertEqual(len(rows), 31)
        self.assertEqual(sum(row["Escuchas"] for row in rows), 0)
        self.assertEqual(rows[0]["DiaSemana"], "Lun")
        self.assertIsNotNone(chart.to_dict()["layer"][0]["encoding"]["color"]["legend"])

    def test_calendar_uses_same_historical_daily_scale_across_months_and_years(self):
        timestamps = [
            f"{day}T00:00:{second:02d}+00:00"
            for day, count in (
                ("2023-12-28", 4), ("2023-12-29", 3),
                ("2024-02-01", 2), ("2024-02-02", 2), ("2024-03-01", 1),
            )
            for second in range(count)
        ]
        _, historical_chart = self.render_month(timestamps, "2023-12")
        historical_color = historical_chart.to_dict()["layer"][0]["encoding"]["color"]
        self.assertEqual(historical_color["scale"]["domain"], [1, 4])
        for month in ("2024-01", "2024-02", "2024-03"):
            with self.subTest(month=month):
                _, chart = self.render_month(timestamps, month)
                color = chart.to_dict()["layer"][0]["encoding"]["color"]
                self.assertEqual(color, historical_color)

    def test_calendar_supports_six_week_month_with_single_play_in_green(self):
        _, chart = self.render_month(["2026-03-01T12:00:00+00:00"], "2026-03")
        rows = chart.data.to_dict("records")
        self.assertEqual(rows[0]["DiaSemana"], "Dom")
        self.assertEqual(rows[0]["Semana"], 0)
        self.assertEqual(rows[-1]["Fecha"], "2026-03-31")
        self.assertEqual(rows[-1]["DiaSemana"], "Mar")
        self.assertEqual(rows[-1]["Semana"], 5)
        color = chart.to_dict()["layer"][0]["encoding"]["color"]
        self.assertEqual(color["scale"]["domain"], [1, 1])
        self.assertEqual(color["scale"]["range"], ["#22c55e", "#22c55e"])

    def create_calendar_app(self):
        return AppTest.from_string("""
from datetime import datetime, timezone
from spoty_data_reader import SpotySnapshot
from streamlit_app import render_dashboard

render_dashboard(SpotySnapshot(
    "abcdef123",
    tuple(
        {"track_id": "track", "played_at": int(datetime.fromisoformat(value).timestamp())}
        for value in ("2023-12-31T12:00:00+00:00", "2025-02-01T00:00:00+00:00")
    ),
    (), (), (),
), timezone.utc)
""").run()

    def test_calendar_arrows_cross_years_and_update_selectors(self):
        app = self.create_calendar_app()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="calendar_year").value, 2025)
        self.assertEqual(app.selectbox(key="calendar_month").value, 2)
        self.assertTrue(app.button(key="calendar_next").disabled)
        app.button(key="calendar_previous").click().run()
        self.assertEqual(app.selectbox(key="calendar_month").value, 1)
        app.button(key="calendar_previous").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="calendar_year").value, 2024)
        self.assertEqual(app.selectbox(key="calendar_month").value, 12)
        self.assertIn("### Diciembre 2024", [element.value for element in app.markdown])
        app.button(key="calendar_next").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="calendar_year").value, 2025)
        self.assertEqual(app.selectbox(key="calendar_month").value, 1)
        self.assertEqual(len(app.get("vega_lite_chart")), 5)

    def test_separate_year_and_month_selectors_respect_history_bounds(self):
        app = self.create_calendar_app()
        app.selectbox(key="calendar_year").select(2023).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="calendar_month").value, 12)
        self.assertEqual(app.selectbox(key="calendar_month").options, ["Diciembre"])
        self.assertTrue(app.button(key="calendar_previous").disabled)
        app.selectbox(key="calendar_year").select(2024).run()
        app.selectbox(key="calendar_month").select(2).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="calendar_year").value, 2024)
        self.assertEqual(app.selectbox(key="calendar_month").value, 2)
        self.assertIn("### Febrero 2024", [element.value for element in app.markdown])
        self.assertFalse(app.button(key="calendar_previous").disabled)
        self.assertFalse(app.button(key="calendar_next").disabled)
        self.assertEqual(len(app.get("vega_lite_chart")), 5)


class MobileDashboardTest(unittest.TestCase):
    def test_compact_layout_can_be_set_to_horizontal_or_vertical(self):
        snapshot = SpotySnapshot("commit", (), (), (), ())
        for orientation in ("horizontal", "vertical"):
            with self.subTest(orientation=orientation), patch(
                "streamlit_app.SMALL_SCREEN_ORIENTATION", orientation,
            ), patch("streamlit_app.render_mobile_styles") as styles, patch(
                "streamlit_app.render_layout",
            ) as layout:
                render_dashboard(snapshot, timezone.utc)
            self.assertEqual(styles.call_args.args, ())
            compact_layout = (
                SMALL_HORIZONTAL_DASHBOARD if orientation == "horizontal"
                else VERTICAL_DASHBOARD
            )
            self.assertEqual(layout.call_args.kwargs["compact"].layout, compact_layout)

    def test_calendar_updates_day_detail_and_respects_history_bounds(self):
        app = AppTest.from_string("""
from datetime import datetime, timezone
from spoty_data_reader import SpotySnapshot
from streamlit_app import render_listening_calendar, render_listening_day

snapshot = SpotySnapshot(
    "commit",
    tuple({"track_id": "track", "played_at": int(datetime.fromisoformat(value).timestamp())}
          for value in ("2024-02-28T12:00:00+00:00", "2024-03-03T12:00:00+00:00")),
    (), (), (),
)
render_listening_calendar(snapshot, timezone.utc)
render_listening_day(snapshot, timezone.utc)
""").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.date_input(key="listening_day").value, date(2024, 3, 3))
        self.assertTrue(app.button(key="spoty-calendar-2024-03-04").disabled)

        app.button(key="calendar_previous").click().run()
        self.assertTrue(app.button(key="spoty-calendar-2024-02-27").disabled)
        app.button(key="spoty-calendar-2024-02-29").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.date_input(key="listening_day").value, date(2024, 2, 29))
        self.assertEqual([metric.value for metric in app.metric], ["0", "0", "0", "0"])
        self.assertIn("No hay escuchas registradas en este día.", app.info[0].value)

        app.button(key="spoty-calendar-2024-02-28").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.date_input(key="listening_day").value, date(2024, 2, 28))
        self.assertEqual(app.metric[0].value, "1")

        app.date_input(key="listening_day").set_value(None).run()
        self.assertIn("Selecciona un día", app.info[0].value)
        app.button(key="spoty-calendar-2024-02-29").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.date_input(key="listening_day").value, date(2024, 2, 29))

    def test_ranking_details_can_be_opened_again(self):
        app = AppTest.from_string("""
from mobile_dashboard import render_mobile_ranking

render_mobile_ranking("tracks", "Canciones", [{
    "Etiqueta": "1. Nombre completo",
    "Nombre": "Nombre completo de la canción",
    "Artistas": "Primer artista, Segundo artista",
    "Escuchas": 42,
}, {
    "Etiqueta": "2. Otra canción",
    "Nombre": "Otra canción",
    "Artistas": "",
    "Escuchas": 1,
}], "#176b48")
""").run()
        for _ in range(2):
            app.button(key="spoty-rank-tracks-1").click().run()
            self.assertFalse(app.exception)
            self.assertIn("Nombre completo de la canción", [item.value for item in app.text])
            self.assertIn("Primer artista, Segundo artista", [item.value for item in app.text])
            self.assertEqual(app.metric[0].value, "42")
            app.button(key="spoty-ranking-dialog-close").click().run()
            self.assertFalse(app.exception)
        app.button(key="spoty-rank-tracks-2").click().run()
        self.assertIn("Sin datos", [item.value for item in app.text])

    def test_recent_cards_validate_covers_and_escape_metadata(self):
        valid = "https://i.scdn.co/image/abc123"
        self.assertEqual(cover_url(["https://i.scdn.co/image/larger", valid]), valid)
        self.assertIsNone(cover_url([]))
        for invalid in (
            "http://i.scdn.co/image/abc123",
            "https://i.scdn.co.evil.example/image/abc123",
            "https://user@i.scdn.co/image/abc123",
            "https://i.scdn.co/image/abc123?tracking=1",
            "https://i.scdn.co:444/image/abc123",
        ):
            with self.subTest(invalid=invalid), self.assertLogs("mobile_dashboard", level="WARNING"):
                self.assertIsNone(cover_url([invalid]))

        with patch("mobile_dashboard.st") as streamlit:
            render_recent_cards([
                {
                    "name": '<script>alert("x")</script>',
                    "artists": "Artista & compañía",
                    "timestamp": "2024-05-01 09:00",
                    "track_id": "a" * 22,
                    "album_id": "b" * 22,
                    "image": valid,
                },
                {
                    "name": "Sin imagen", "artists": "", "timestamp": "2024-05-01 08:00",
                    "track_id": "not-an-id", "album_id": None, "image": None,
                },
            ])
        markup = streamlit.html.call_args.args[0]
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", markup)
        self.assertIn("Artista &amp; compañía", markup)
        self.assertNotIn("<script>", markup)
        self.assertIn('loading="lazy"', markup)
        self.assertIn('alt="Sin portada" aria-label="Portada del álbum"', markup)
        self.assertIn("Sin portada", markup)
        self.assertIn(f"https://open.spotify.com/track/{'a' * 22}", markup)
        self.assertIn(f"https://open.spotify.com/album/{'b' * 22}", markup)
        self.assertEqual(markup.count("<img "), 1)


if __name__ == "__main__":
    unittest.main()
