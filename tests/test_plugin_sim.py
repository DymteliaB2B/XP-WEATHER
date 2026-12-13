# -*- coding: utf-8 -*-
"""Simulation d'un vol complet avec un faux X-Plane (aucun reseau)."""
import io
import json
import math
import os
import shutil
import tempfile
import time
import unittest

from tests import FIXTURES
from tests.fake_xp import FakeXP
from xpweather import plugin as plugin_mod
from xpweather.engine import interp_layers
from xpweather.xpbridge import FAR_LAYER_FACTOR, WRITE_EPS, WRITE_SETTLE_S, XPBridge
from xpweather.engine import Output

# Plus grande variation entre deux ecritures : le seuil d'ecriture (+ la vitesse max)
STEP_QNH_HPA = WRITE_EPS["qnh"] * 33.8639
STEP_WIND_KT = WRITE_EPS["wind_uv"] * math.sqrt(2.0)
from xpweather.geo import FT_TO_M, distance_km, wind_to_uv
from xpweather.sources import ivao as ivao_mod
from xpweather.sources import openmeteo as openmeteo_mod
from xpweather.sources.net import FetchError
from xpweather.sources import simbrief

LFPG = (49.009722, 2.547778, 392 * FT_TO_M)
LFMN = (43.658411, 7.215872, 12 * FT_TO_M)
DT = 0.5


def ofp_data():
    with open(os.path.join(FIXTURES, "simbrief_lfpg_lfmn.json")) as f:
        return simbrief.parse_ofp(json.load(f))


def offline_aloft(*args, **kwargs):
    raise FetchError("Open-Meteo : hors ligne (tests)")


class Harness(object):
    """Plugin + faux X-Plane + horloge simulee. Aucun acces reseau : `aloft`
    remplace le telechargement Open-Meteo."""

    def __init__(self, ini_text, fake=None, aloft=offline_aloft):
        self._orig_aloft = openmeteo_mod.load
        openmeteo_mod.load = aloft
        self.dir = tempfile.mkdtemp(prefix="xpw_")
        with io.open(os.path.join(self.dir, "XPWeather.ini"), "w", encoding="utf-8") as f:
            f.write(ini_text)
        self.xp = fake or FakeXP()
        self.t = 1000.0
        self.app = plugin_mod.XPWeatherPlugin(self.xp, self.dir)
        self.app.clock = lambda: self.t
        self.app.start()
        self.app.enable()
        self.samples = []

    def tick(self, dt=DT):
        self.t += dt
        return self.xp.loops[0](dt, dt, 0, 0)

    def wait_ready(self, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            self.tick(0.05)
            if self.app.engine.ready and self.app._owning:
                return
            time.sleep(0.01)
        raise AssertionError("donnees jamais chargees : %s" % self.app.status)

    def snapshot(self):
        x = self.xp
        return {
            "qnh": x.value("sim/weather/barometer_sealevel_inhg") * 33.8639,
            "temp": x.value("sim/weather/temperature_sealevel_c"),
            "dew": x.value("sim/weather/dewpoi_sealevel_c"),
            "vis": x.value("sim/weather/visibility_reported_m"),
            "rain": x.value("sim/weather/rain_percent"),
            "wind_alt": x.layer("wind_altitude_msl_m"),
            "wind_dir": x.layer("wind_direction_degt"),
            "wind_spd": x.layer("wind_speed_kt"),
            "cloud_type": x.layer("cloud_type"),
            "cloud_base": x.layer("cloud_base_msl_m"),
        }

    def close(self):
        self.app.stop()
        openmeteo_mod.load = self._orig_aloft
        shutil.rmtree(self.dir, ignore_errors=True)


SIMBRIEF_INI = u"""[general]
source = simbrief
[simbrief]
utilisateur = 123456
"""


class SimbriefFlightTest(unittest.TestCase):
    def setUp(self):
        self._orig = plugin_mod._load_simbrief
        plugin_mod._load_simbrief = lambda user: ofp_data()

    def tearDown(self):
        plugin_mod._load_simbrief = self._orig

    def fly(self, h):
        """Vol LFPG -> LFMN : 5 min au sol, montee, croisiere FL370, descente, 5 min au sol."""
        total_km = distance_km(LFPG[0], LFPG[1], LFMN[0], LFMN[1])
        speed_kms = 0.23  # ~450 kt
        flight_s = total_km / speed_kms
        events = []
        cloud_writes_before = self.cloud_writes(h)

        def at(frac):
            lat = LFPG[0] + (LFMN[0] - LFPG[0]) * frac
            lon = LFPG[1] + (LFMN[1] - LFPG[1]) * frac
            return lat, lon

        phases = [("sol_depart", 300.0), ("vol", flight_s), ("sol_arrivee", 300.0)]
        prev = h.snapshot()
        max_jump = {"qnh": 0.0, "temp": 0.0, "wind": 0.0, "wind_layer": 0.0, "vis_ratio": 1.0,
                    "vis_ratio_sol": 1.0}
        for name, dur in phases:
            steps = int(dur / DT)
            for k in range(steps):
                frac = k / float(steps)
                if name == "sol_depart":
                    lat, lon, alt, agl, gnd = LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True
                elif name == "sol_arrivee":
                    lat, lon, alt, agl, gnd = LFMN[0], LFMN[1], LFMN[2] + 2, 2.0, True
                else:
                    lat, lon = at(frac)
                    ground = LFPG[2] + (LFMN[2] - LFPG[2]) * frac
                    cruise = 37000 * FT_TO_M
                    if frac < 0.2:
                        alt = ground + (cruise - ground) * (frac / 0.2)
                    elif frac > 0.75:
                        alt = ground + (cruise - ground) * ((1.0 - frac) / 0.25)
                    else:
                        alt = cruise
                    agl, gnd = max(0.0, alt - ground), False
                    alt = max(alt, ground)
                h.xp.set_aircraft(lat, lon, alt, agl, gnd)
                n_before = self.cloud_writes(h)
                h.tick()
                cloud_tick = self.cloud_writes(h) != n_before
                if cloud_tick:
                    events.append((name, frac, agl, gnd, h.snapshot()["cloud_type"]))
                cur = h.snapshot()
                max_jump["qnh"] = max(max_jump["qnh"], abs(cur["qnh"] - prev["qnh"]))
                max_jump["temp"] = max(max_jump["temp"], abs(cur["temp"] - prev["temp"]))
                # Vent ressenti par l'avion (meme altitude avant/apres)
                a = interp_layers(list(zip(prev["wind_alt"], prev["wind_dir"], prev["wind_spd"],
                                           [0.0] * 3, [0.0] * 3, [0.0] * 3)), alt)[:2]
                b = interp_layers(list(zip(cur["wind_alt"], cur["wind_dir"], cur["wind_spd"],
                                           [0.0] * 3, [0.0] * 3, [0.0] * 3)), alt)[:2]
                max_jump["wind"] = max(max_jump["wind"], math.hypot(a[0] - b[0], a[1] - b[1]))
                for i in range(3):  # couches eloignees : ecart plus grand permis
                    a = wind_to_uv(prev["wind_dir"][i], prev["wind_spd"][i])
                    b = wind_to_uv(cur["wind_dir"][i], cur["wind_spd"][i])
                    max_jump["wind_layer"] = max(max_jump["wind_layer"], math.hypot(a[0] - b[0], a[1] - b[1]))
                r = cur["vis"] / prev["vis"]
                if gnd:
                    max_jump["vis_ratio_sol"] = max(max_jump["vis_ratio_sol"], r, 1.0 / r)
                elif not cloud_tick:  # avec les nuages, la visibilite rattrape d'un coup
                    max_jump["vis_ratio"] = max(max_jump["vis_ratio"], r, 1.0 / r)
                prev = cur
        return events, max_jump, self.cloud_writes(h) - cloud_writes_before

    @staticmethod
    def cloud_writes(h):
        return sum(1 for name, _ in h.xp.write_log if name == "sim/weather/cloud_type[0]")

    def test_vol_complet(self):
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            self.assertEqual(fake.value("sim/weather/use_real_weather_bool"), 0)
            self.assertEqual(fake.spoken, [])  # aucune annonce vocale
            s = h.snapshot()
            # meteo de LFPG appliquee immediatement au sol
            self.assertAlmostEqual(s["qnh"], 1008.0, delta=0.05)
            self.assertAlmostEqual(s["vis"], 3000.0, delta=1.0)
            self.assertAlmostEqual(s["wind_dir"][0], 220.0, delta=0.5)
            self.assertAlmostEqual(s["wind_spd"][0], 15.0, delta=0.1)
            self.assertGreater(s["rain"], 0.2)
            self.assertEqual(s["cloud_type"], [3, 4, 0])  # BKN008 OVC015
            self.assertAlmostEqual(s["cloud_base"][0], LFPG[2] + 800 * FT_TO_M, delta=1.0)
            self.assertEqual(fake.value("sim/weather/runway_friction"), 1.0)
            self.assertTrue(any("LFPG-LFMN" in t for t in fake.menu_texts()))

            events, jumps, n_clouds = self.fly(h)
            self.assertEqual(fake.commands_run, [])  # pas de "Regenerate weather" par defaut

            # Aucune variation brutale (limites par pas de 0,5 s)
            cfg = h.app.cfg
            self.assertLessEqual(jumps["qnh"], cfg.qnh_rate_hpa_s * DT + STEP_QNH_HPA + 0.003)
            self.assertLessEqual(jumps["temp"], cfg.temp_rate_c_s * DT + WRITE_EPS["temp"] + 1e-3)
            self.assertLessEqual(jumps["wind"], cfg.wind_rate_kt_s * DT + STEP_WIND_KT + 0.02)
            self.assertLessEqual(jumps["wind_layer"], FAR_LAYER_FACTOR * STEP_WIND_KT + 0.1)
            self.assertLessEqual(jumps["vis_ratio_sol"], math.exp(0.02 * DT + WRITE_EPS["vis"]) + 1e-3)
            # En vol, la visibilite attend les nuages, ou change au plus du simple au double
            self.assertLessEqual(jumps["vis_ratio"], 2.0 * math.exp(0.02 * DT) + 1e-3)

            # Peu de redessins de nuages, et jamais en finale
            self.assertGreaterEqual(n_clouds, 1)
            self.assertLessEqual(n_clouds, 3, events)
            for name, frac, agl, gnd, types in events:
                self.assertTrue(gnd or agl >= cfg.cloud_freeze_agl_m, events)

            # A l'arrivee : la meteo de LFMN (CAVOK, Q1021, 060/08)
            s = h.snapshot()
            self.assertAlmostEqual(s["qnh"], 1021.0, delta=0.3)
            self.assertAlmostEqual(s["temp"], 16.0, delta=1.0)
            self.assertGreater(s["vis"], 35000.0)
            self.assertAlmostEqual(s["wind_dir"][0], 60.0, delta=5.0)
            self.assertAlmostEqual(s["wind_spd"][0], 8.0, delta=0.5)
            self.assertEqual(s["cloud_type"], [0, 0, 0])
            self.assertLess(s["rain"], 0.01)
            self.assertEqual(fake.value("sim/weather/runway_friction"), 0.0)

            # Teleportation vers LFPG : application immediate, nuages compris
            fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
            h.tick()
            s = h.snapshot()
            self.assertAlmostEqual(s["qnh"], 1008.0, delta=0.05)
            self.assertEqual(s["cloud_type"], [3, 4, 0])

            # Desactivation : X-Plane recupere sa meteo reelle
            fake.click("Piloter la m")
            self.assertEqual(fake.value("sim/weather/use_real_weather_bool"), 1)
            n = len(fake.write_log)
            for _ in range(10):
                h.tick()
            self.assertEqual(len(fake.write_log), n)
        finally:
            h.close()

    @staticmethod
    def wind_at(fake, alt_m):
        """(u, v) du vent que X-Plane applique a une altitude (couches lues dans le faux X-Plane)."""
        layers = list(zip(fake.layer("wind_altitude_msl_m"), fake.layer("wind_direction_degt"),
                          fake.layer("wind_speed_kt"), [0.0] * 3, [0.0] * 3, [0.0] * 3))
        return interp_layers(layers, alt_m)[:2]

    @staticmethod
    def set_xp_weather(fake, layers, qnh_inhg):
        """Simule la meteo appliquee par X-Plane lui-meme (meteo reelle, reglages...)."""
        for k, (alt, d, spd) in enumerate(layers):
            fake.refs["sim/weather/wind_altitude_msl_m[%d]" % k]["value"] = alt
            fake.refs["sim/weather/wind_direction_degt[%d]" % k]["value"] = d
            fake.refs["sim/weather/wind_speed_kt[%d]" % k]["value"] = spd
        fake.refs["sim/weather/barometer_sealevel_inhg"]["value"] = qnh_inhg

    def test_prise_de_controle_en_vol_sans_saut(self):
        """Plugin active en vol (ou donnees recues apres le decollage) : aucun saut."""
        fx = ofp_data().profile.fixes[5]
        alt = 20000 * FT_TO_M
        fake = FakeXP()
        fake.set_aircraft(fx.lat, fx.lon, alt, alt - 300.0, False)
        self.set_xp_weather(fake, [(1000.0, 90.0, 5.0), (4000.0, 120.0, 40.0), (9000.0, 150.0, 60.0)], 29.50)
        before = self.wind_at(fake, alt)
        h = Harness(SIMBRIEF_INI, fake)
        cfg = h.app.cfg
        try:
            h.wait_ready()
            after = self.wind_at(fake, alt)
            self.assertLess(math.hypot(after[0] - before[0], after[1] - before[1]), 0.1)
            self.assertAlmostEqual(h.snapshot()["qnh"], 29.50 * 33.8639, delta=0.01)

            def fly(seconds, prev, prev_qnh):
                for _ in range(int(seconds / DT)):
                    h.tick()
                    cur, qnh = self.wind_at(fake, alt), h.snapshot()["qnh"]
                    self.assertLessEqual(math.hypot(cur[0] - prev[0], cur[1] - prev[1]),
                                         cfg.wind_rate_kt_s * DT + STEP_WIND_KT + 0.02)
                    self.assertLessEqual(abs(qnh - prev_qnh), cfg.qnh_rate_hpa_s * DT + STEP_QNH_HPA + 0.003)
                    prev, prev_qnh = cur, qnh
                return prev

            last = fly(1200.0, after, h.snapshot()["qnh"])
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertGreaterEqual(log.count("Etat : "), 20)  # une ligne par minute
            self.assertNotIn("Etat : indisponible", log)
            self.assertIn("| METAR LF", log)  # METAR de la station des nuages
            # Vent a l'avion = interpolation par X-Plane des vents OFP aux couches fixes
            prof = ofp_data().profile
            alts = fake.layer("wind_altitude_msl_m")
            s1, s2 = prof.sample(fx.lat, fx.lon, alts[1]), prof.sample(fx.lat, fx.lon, alts[2])
            t = (alt - alts[1]) / (alts[2] - alts[1])
            exp = (s1.u + (s2.u - s1.u) * t, s1.v + (s2.v - s1.v) * t)
            self.assertLess(math.hypot(last[0] - exp[0], last[1] - exp[1]), 1.0)
            smp = prof.sample(fx.lat, fx.lon, alt)
            self.assertLess(math.hypot(last[0] - smp.u, last[1] - smp.v), 5.0)

            # Desactivation en vol, X-Plane change sa meteo, puis reactivation : toujours sans saut
            fake.click("Piloter")
            self.assertFalse(h.app.active)
            self.set_xp_weather(fake, [(500.0, 300.0, 15.0), (6000.0, 300.0, 70.0), (11000.0, 300.0, 90.0)], 30.10)
            before = self.wind_at(fake, alt)
            fake.click("Piloter")
            h.tick(0.05)
            after = self.wind_at(fake, alt)
            self.assertLess(math.hypot(after[0] - before[0], after[1] - before[1]), 0.1)
            self.assertAlmostEqual(h.snapshot()["qnh"], 30.10 * 33.8639, delta=0.01)
            fly(60.0, after, h.snapshot()["qnh"])
        finally:
            h.close()

    def test_meteo_stable_aucune_ecriture(self):
        """Au sol, meteo stable : plus aucune ecriture (X-Plane peut alors dessiner ses nuages)."""
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            for _ in range(int(60 / DT)):
                h.tick()
            n = len(fake.write_log)
            for _ in range(int(300 / DT)):
                h.tick()
            self.assertEqual(fake.write_log[n:], [])
            # Quelqu'un change le QNH dans X-Plane : corrige en moins de 30 s
            fake.refs["sim/weather/barometer_sealevel_inhg"]["value"] = 29.00
            for _ in range(int(30 / DT)):
                h.tick()
            self.assertAlmostEqual(h.snapshot()["qnh"], 1008.0, delta=0.05)
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                self.assertIn("Meteo modifiee hors du plugin : qnh ecrit qnh=29.7", f.read())
        finally:
            h.close()

    def test_sans_regeneration_par_defaut(self):
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            self.assertGreaterEqual(self.cloud_writes(h), 1)
            self.assertEqual(fake.commands_run, [])
        finally:
            h.close()

    def test_x_plane_applique_au_passage_suivant(self):
        """Comme X-Plane : une valeur ecrite n'est relue qu'a l'image suivante. Pas de fausse alerte."""
        class DelayedXP(FakeXP):
            def __init__(self):
                FakeXP.__init__(self)
                self.pending = {}

            def _set(self, ref, value):
                self.write_log.append((ref, value))
                self.pending[ref] = value

            def frame(self):
                for ref, value in self.pending.items():
                    self.refs[ref]["value"] = value
                self.pending = {}

            def registerFlightLoopCallback(self, cb, interval, ref):
                def wrapped(*args):
                    res = cb(*args)
                    self.frame()
                    return res
                self.loops.append(wrapped)

        fake = DelayedXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            for _ in range(int(120 / DT)):
                h.tick()
            n = len(fake.write_log)
            for _ in range(int(120 / DT)):
                h.tick()
            self.assertEqual(fake.write_log[n:], [])
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                self.assertNotIn("Meteo modifiee hors du plugin", f.read())
        finally:
            h.close()

    def test_x_plane_ajuste_une_valeur(self):
        """X-Plane modifie toujours la temperature ecrite : pas de combat sans fin."""
        class AdjustingXP(FakeXP):
            def setDataf(self, ref, v):
                if ref == "sim/weather/temperature_sealevel_c":
                    v = v - 0.7  # X-Plane "arrondit" a sa facon
                FakeXP.setDataf(self, ref, v)
        fake = AdjustingXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            for _ in range(int(120 / DT)):
                h.tick()
            n = len(fake.write_log)
            for _ in range(int(300 / DT)):
                h.tick()
            self.assertEqual(fake.write_log[n:], [])  # plus aucune ecriture
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertIn("X-Plane ajuste lui-meme 'temp'", log)
            self.assertEqual(log.count("Meteo modifiee hors du plugin : temp"), 2)
        finally:
            h.close()

    def test_regeneration_apres_modification_externe(self):
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI + u"[nuages_xp11]\nregenerer = 1\n", fake)
        try:
            h.wait_ready()
            self.assertEqual(fake.commands_run, ["sim/operation/regen_weather"])  # regenerer = 1
            for _ in range(20):
                h.tick()
            # l'utilisateur change les nuages dans la fenetre meteo de X-Plane
            fake.refs["sim/weather/cloud_type[0]"]["value"] = 1
            fake.refs["sim/weather/cloud_coverage[0]"]["value"] = 1.0
            for _ in range(int(300 / DT)):
                h.tick()
            self.assertEqual(h.snapshot()["cloud_type"], [3, 4, 0])
            self.assertEqual(fake.commands_run, ["sim/operation/regen_weather"] * 2)
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertIn("(type=[1, 4, 0] couverture=['1.0', '5.0', '0.0']", log)
            self.assertIn("| regeneration X-Plane |", log)
        finally:
            h.close()

    def test_loin_de_la_route(self):
        """OFP d'un autre vol : alerte dans le menu (pas d'annonce vocale)."""
        fake = FakeXP()
        fake.set_aircraft(51.47, -0.46, 25.0, 2.0, True)  # Londres, loin de LFPG-LFMN
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            self.assertIn("de la route", h.app.status)
            self.assertTrue(any("de la route" in t for t in fake.menu_texts()))
            self.assertEqual(fake.spoken, [])
        finally:
            h.close()

    def test_pause(self):
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            fake.refs["sim/time/paused"]["value"] = 1
            n = len(fake.write_log)
            for _ in range(20):
                h.tick()
            self.assertEqual(len(fake.write_log), n)
        finally:
            h.close()

    def test_meteo_reelle_reactivee(self):
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            fake.refs["sim/weather/use_real_weather_bool"]["value"] = 1
            fake.refs["sim/weather/cloud_type[0]"]["value"] = 0
            h.tick()
            self.assertEqual(fake.value("sim/weather/use_real_weather_bool"), 0)
            self.assertEqual(h.snapshot()["cloud_type"], [3, 4, 0])
        finally:
            h.close()

    def test_identifiant_manquant(self):
        h = Harness(u"[general]\nsource = simbrief\n")
        try:
            for _ in range(5):
                h.tick()
            self.assertTrue(h.app.status_error)
            self.assertEqual(h.xp.value("sim/weather/use_real_weather_bool"), 1)  # on ne touche a rien
            self.assertTrue(any("ERREUR" in t for t in h.xp.menu_texts()))
        finally:
            h.close()


IVAO_FEED = u"""LFPG 121030Z 22015G27KT 3000 -RA BR BKN008 OVC015 09/08 Q1008
LFPO 121030Z 21012KT 6000 -RA BKN012 10/08 Q1009
LFOB 121030Z 23010KT 9999 SCT020 09/06 Q1010
LFMN 121030Z 06008KT CAVOK 16/05 Q1021
KDEN 121053Z 27012KT P6SM FEW100 M02/M10 A3012
"""

AIRPORTS = [
    ("LFPG", 49.009722, 2.547778, 392), ("LFPO", 48.723333, 2.379444, 291),
    ("LFOB", 49.454444, 2.112778, 359), ("LFMN", 43.658411, 7.215872, 12),
    ("KDEN", 39.861667, -104.673056, 5434), ("MMMX", 19.436303, -99.072097, 7316),
    ("FAOR", -26.139166, 28.246, 5558), ("HAAB", 8.977889, 38.799319, 7625),
    ("LF01", 45.0, 3.0, 1000), ("XX", 0.0, 0.0, 0),
]


class IvaoTest(unittest.TestCase):
    def setUp(self):
        self._orig = ivao_mod.fetch_feed
        self.calls = []

        def fake_feed(url, api_key="", timeout=30.0):
            self.calls.append(url)
            return IVAO_FEED.encode("utf-8")
        ivao_mod.fetch_feed = fake_feed

    def tearDown(self):
        ivao_mod.fetch_feed = self._orig

    def run_ivao(self, height_unit):
        fake = FakeXP(airports=AIRPORTS, height_unit=height_unit)
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(u"[general]\nsource = ivao\n[ivao]\nintervalle_minutes = 5\n", fake)
        try:
            h.wait_ready()
            self.assertEqual(h.app.airdb.height_unit, height_unit)
            self.assertAlmostEqual(h.app.airdb.airports["LFPG"][2], LFPG[2], delta=0.5)
            s = h.snapshot()
            # LFPG est a 0 km : sa meteo domine
            self.assertAlmostEqual(s["qnh"], 1008.0, delta=0.1)
            self.assertEqual(s["cloud_type"], [3, 4, 0])
            self.assertAlmostEqual(s["cloud_base"][0], LFPG[2] + 800 * FT_TO_M, delta=1.0)
            # Rafraichissement periodique
            n = len(self.calls)
            for _ in range(int(320 / DT)):
                h.tick()
            deadline = time.time() + 5
            while len(self.calls) == n and time.time() < deadline:
                time.sleep(0.01)
                h.tick(0.01)
            self.assertGreater(len(self.calls), n)
            self.assertTrue(any("IVAO" in t for t in fake.menu_texts()))
        finally:
            h.close()

    def test_altitudes_en_metres(self):
        self.run_ivao("m")

    def test_altitudes_en_pieds(self):
        self.run_ivao("ft")


if __name__ == "__main__":
    unittest.main()


class IvaoAvecVentsSimbriefTest(unittest.TestCase):
    """METAR IVAO + vents et temperatures en altitude de l'OFP SimBrief."""

    INI = u"[general]\nsource = ivao\n[simbrief]\nutilisateur = 123456\n"

    def setUp(self):
        self._orig = (ivao_mod.fetch_feed, plugin_mod._load_simbrief)
        ivao_mod.fetch_feed = lambda url, api_key="", timeout=30.0: IVAO_FEED.encode("utf-8")
        plugin_mod._load_simbrief = lambda user: ofp_data()

    def tearDown(self):
        ivao_mod.fetch_feed, plugin_mod._load_simbrief = self._orig

    def start(self, lat, lon, elev_m):
        fake = FakeXP(airports=AIRPORTS)
        fake.set_aircraft(lat, lon, elev_m + 2, 2.0, True)
        h = Harness(self.INI, fake)
        h.wait_ready()
        deadline = time.time() + 5
        while ("OFP" not in h.app.status and "SimBrief" not in h.app.status) and time.time() < deadline:
            time.sleep(0.01)
            h.tick(0.01)
        return h, fake

    def test_vents_ofp_en_croisiere(self):
        h, fake = self.start(*LFPG)
        try:
            self.assertIn("IVAO", h.app.status)
            self.assertIn("+ vents OFP LFPG-LFMN", h.app.status)
            self.assertIsNotNone(h.app.engine.extra_profile)
            # Croisiere FL370 sur la route : vent de l'OFP a ce niveau
            prof = ofp_data().profile
            fx = prof.fixes[5]
            alt = 37000 * FT_TO_M
            fake.set_aircraft(fx.lat, fx.lon, alt, alt - 200.0, False)
            for _ in range(int(600 / DT)):
                h.tick()
            alts = fake.layer("wind_altitude_msl_m")
            self.assertAlmostEqual(alts[2], prof.cruise_m, delta=1.0)
            got = SimbriefFlightTest.wind_at(fake, alt)
            smp = prof.sample(fx.lat, fx.lon, alt)
            self.assertLess(math.hypot(got[0] - smp.u, got[1] - smp.v), 1.0)
            # Les nuages et la pression restent ceux des METAR IVAO
            self.assertEqual(h.app.engine.data.source, "ivao")
        finally:
            h.close()

    def test_ofp_d_un_autre_vol(self):
        h, fake = self.start(AIRPORTS[4][1], AIRPORTS[4][2], AIRPORTS[4][3] * FT_TO_M)  # KDEN
        try:
            self.assertIn("OFP LFPG-LFMN loin d'ici", h.app.status)
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                self.assertIn("genere un OFP pour ce vol", f.read())
        finally:
            h.close()

    def test_simbrief_indisponible(self):
        def fail(user):
            raise RuntimeError("identifiant inconnu")
        plugin_mod._load_simbrief = fail
        h, fake = self.start(*LFPG)
        try:
            self.assertIn("IVAO", h.app.status)
            self.assertIn("vents SimBrief indisponibles", h.app.status)
            self.assertFalse(h.app.status_error)  # les METAR IVAO fonctionnent
            self.assertIsNone(h.app.engine.extra_profile)
        finally:
            h.close()


OM_T0 = 1765620000  # premiere heure de tests/fixtures/openmeteo_edlp.json


class FixtureAloft(object):
    """Remplace le telechargement Open-Meteo : la reponse enregistree (autour
    de EDLP) est deplacee a la position demandee."""

    def __init__(self, error=None):
        with open(os.path.join(FIXTURES, "openmeteo_edlp.json"), "rb") as f:
            self.raw = f.read()
        self.calls = []
        self.error = error
        self.last = None

    def __call__(self, lat, lon, model="best_match", base=None, timeout=25.0):
        self.calls.append((lat, lon, model))
        if self.error is not None:
            raise self.error
        data = openmeteo_mod.parse(self.raw, center=(lat, lon), model=model)
        for c in data.columns:
            c.lat += lat - 51.6
            c.lon += lon - 8.6
        self.last = data
        return data


class OpenMeteoPluginTest(unittest.TestCase):
    """METAR IVAO au sol + vents et temperatures en altitude d'Open-Meteo."""

    def setUp(self):
        self._orig = ivao_mod.fetch_feed
        ivao_mod.fetch_feed = lambda url, api_key="", timeout=30.0: IVAO_FEED.encode("utf-8")

    def tearDown(self):
        ivao_mod.fetch_feed = self._orig

    def start(self, aloft):
        fake = FakeXP(airports=AIRPORTS)
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(u"[general]\nsource = ivao\n", fake, aloft=aloft)
        h.app.wallclock = lambda: OM_T0
        h.wait_ready()
        self.wait(h, lambda: "Open-Meteo" in h.app.status)
        return h, fake

    @staticmethod
    def wait(h, cond, timeout=5.0):
        end = time.time() + timeout
        while not cond() and time.time() < end:
            time.sleep(0.01)
            h.tick(0.01)
        return cond()

    def test_vents_en_altitude(self):
        aloft = FixtureAloft()
        h, fake = self.start(aloft)
        try:
            self.assertIn("IVAO", h.app.status)
            self.assertIn("+ Open-Meteo", h.app.status)
            self.assertEqual(len(aloft.calls), 1)
            # Croisiere FL350 a 60 km : pas de nouvelle demande, vent Open-Meteo a ce niveau
            lat, lon, alt = 49.55, 2.55, 35000 * FT_TO_M
            fake.set_aircraft(lat, lon, alt, alt - 100.0, False)
            for _ in range(int(600 / DT)):
                h.tick()
            self.assertEqual(len(aloft.calls), 1)
            self.assertAlmostEqual(fake.layer("wind_altitude_msl_m")[2], alt, delta=1.0)  # palier detecte
            exp = aloft.last.profile_at(OM_T0).sample(lat, lon, alt)
            got = SimbriefFlightTest.wind_at(fake, alt)
            self.assertLess(math.hypot(got[0] - exp.u, got[1] - exp.v), 1.0)
            # Temperature exterieure a FL350 = celle d'Open-Meteo
            t_sl = fake.value("sim/weather/temperature_sealevel_c")
            self.assertAlmostEqual(t_sl - 0.0065 * min(alt, 11000.0), exp.oat, delta=0.5)
            # 150 km plus loin : nouvelle demande autour de la nouvelle position
            fake.set_aircraft(lat + 1.4, lon, alt, alt - 100.0, False)
            self.assertTrue(self.wait(h, lambda: len(aloft.calls) == 2))
            self.assertAlmostEqual(aloft.calls[1][0], lat + 1.4, places=3)
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertIn("Open-Meteo (best_match) : 5 points", log)
            self.assertIn("FL300 ", log)
        finally:
            h.close()

    def test_quota_atteint(self):
        aloft = FixtureAloft(error=FetchError("Open-Meteo : limite de requêtes atteinte", status=429))
        h, fake = self.start(aloft)
        try:
            self.assertIn("Open-Meteo : quota atteint", h.app.status)
            self.assertFalse(h.app.status_error)  # les METAR IVAO fonctionnent
            self.assertIsNone(h.app.engine.aloft)
            # Pas de nouvelle tentative avant une heure
            for _ in range(int(1800 / DT)):
                h.tick()
            self.assertEqual(len(aloft.calls), 1)
            for _ in range(int(1900 / DT)):
                h.tick()
            self.assertTrue(self.wait(h, lambda: len(aloft.calls) == 2))
        finally:
            h.close()

    def test_desactive(self):
        aloft = FixtureAloft()
        fake = FakeXP(airports=AIRPORTS)
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        h = Harness(u"[general]\nsource = ivao\n[openmeteo]\nactif = 0\n", fake, aloft=aloft)
        try:
            h.wait_ready()
            for _ in range(20):
                h.tick()
            self.assertEqual(aloft.calls, [])
            self.assertNotIn("Open-Meteo", h.app.status)
        finally:
            h.close()


class WriteThresholdTest(unittest.TestCase):
    def setUp(self):
        self.xp = FakeXP()
        self.b = XPBridge(self.xp)
        self.assertEqual(self.b.init_datarefs(), [])
        self.cfg = plugin_mod.Config(None)
        self.out = Output()
        self.out.wind_alt_m = [500.0, 3000.0, 4000.0]
        self.out.wind_dir = [270.0, 280.0, 290.0]
        self.out.wind_kt = [10.0, 30.0, 40.0]

    def writes(self):
        return len(self.xp.write_log)

    def test_seuils(self):
        b, out, cfg = self.b, self.out, self.cfg
        b.write(out, cfg, 0.0)
        n = self.writes()
        self.assertGreater(n, 0)
        b.write(out, cfg, 1.0)  # rien n'a change
        self.assertEqual(self.writes(), n)
        out.qnh_hpa += 0.05  # sous le seuil : attend
        b.write(out, cfg, 2.0)
        self.assertEqual(self.writes(), n)
        b.write(out, cfg, 2.0 + WRITE_SETTLE_S)  # stable depuis 15 s : valeur exacte ecrite
        self.assertEqual(self.writes(), n + 1)
        self.assertAlmostEqual(self.xp.value("sim/weather/barometer_sealevel_inhg") * 33.8639, out.qnh_hpa, places=3)
        out.wind_kt[1] += 1.0  # au-dessus du seuil : ecrit tout de suite, couches ensemble
        b.write(out, cfg, 20.0)
        self.assertEqual(self.writes(), n + 1 + 18)
        self.assertEqual(b.external_changes(), [])
        self.xp.refs["sim/weather/wind_speed_kt[2]"]["value"] = 70.0
        self.assertEqual([c[0] for c in b.external_changes()], ["layers"])
        b.forget_written()
        b.write(out, cfg, 21.0)
        self.assertEqual(self.xp.layer("wind_speed_kt")[2], 40.0)


class HoldVisualTest(WriteThresholdTest):
    """En vol, visibilite/pluie/orages attendent les nuages ; un ecart qui derive n'est pas reecrit."""

    def count(self, name):
        return sum(1 for n, _ in self.xp.write_log if n == name)

    def test_visuel_retenu_en_vol(self):
        b, out, cfg = self.b, self.out, self.cfg
        out.visibility_m, out.rain = 9000.0, 0.3
        b.write(out, cfg, 0.0, hold_visual=True)  # premiere ecriture : tout
        vis_ref = "sim/weather/visibility_reported_m"
        rain_ref = "sim/weather/rain_percent"
        n_vis, n_rain = self.count(vis_ref), self.count(rain_ref)
        # La visibilite monte peu a peu (brume qui se dissipe) : rien tant que < x2
        t = 0.0
        while out.visibility_m < 19000.0:
            t += 0.5
            out.visibility_m *= 1.01
            out.rain = max(0.0, out.rain - 0.002)
            b.write(out, cfg, t, hold_visual=True)
        self.assertEqual(self.count(vis_ref), n_vis + 1)  # une seule ecriture, au double
        self.assertEqual(self.count(rain_ref), n_rain)
        # Valeurs immobiles : la pluie (ecart 0.15) est ecrite au bout d'une minute
        for k in range(1, 61 * 2):
            b.write(out, cfg, t + k * 0.5, hold_visual=True)
        self.assertEqual(self.count(rain_ref), n_rain + 1)
        # Changement de nuages : tout ce qui reste est ecrit
        out.visibility_m *= 1.3
        b.write(out, cfg, t + 100.0, hold_visual=False)
        self.assertAlmostEqual(self.xp.value(vis_ref), out.visibility_m, delta=1.0)

    def test_couches_jugees_sur_le_vent_ressenti(self):
        b, out, cfg = self.b, self.out, self.cfg  # couches a 500, 3000 et 4000 m
        b.write(out, cfg, 0.0, alt_m=10000.0)
        n = self.writes()
        out.wind_kt[0] += 2.0  # vent de surface, avion en croisiere au-dessus : ignore
        b.write(out, cfg, 1.0, alt_m=10000.0)
        self.assertEqual(self.writes(), n)
        out.wind_kt[2] += 1.0  # couche de l'avion : ecrite tout de suite
        b.write(out, cfg, 2.0, alt_m=10000.0)
        self.assertGreater(self.writes(), n)
        n = self.writes()
        out.wind_kt[0] += 4.0  # ecart total 6 kt sur une couche eloignee : ecrit quand meme
        b.write(out, cfg, 3.0, alt_m=10000.0)
        self.assertGreater(self.writes(), n)

    def test_derive_lente_non_reecrite(self):
        b, out, cfg = self.b, self.out, self.cfg
        b.write(out, cfg, 0.0)
        n = self.writes()
        # La pression derive tres lentement (sous le seuil) pendant 10 minutes :
        # aucune reecriture tant qu'elle bouge
        for k in range(1, 1201):
            out.qnh_hpa += 0.0003
            b.write(out, cfg, k * 0.5)
        self.assertLessEqual(self.writes() - n, 2)


class DiagnosticMenuTest(unittest.TestCase):
    def test_reecriture_identique(self):
        fake = FakeXP()
        fake.set_aircraft(LFPG[0], LFPG[1], LFPG[2] + 2, 2.0, True)
        plugin_mod_orig = plugin_mod._load_simbrief
        plugin_mod._load_simbrief = lambda user: ofp_data()
        h = Harness(SIMBRIEF_INI, fake)
        try:
            h.wait_ready()
            for _ in range(int(60 / DT)):
                h.tick()
            before = dict((k, v["value"]) for k, v in fake.refs.items())
            n = len(fake.write_log)
            for ref, label, group in plugin_mod.DIAG_ITEMS:
                fake.click(label)
            after = dict((k, v["value"]) for k, v in fake.refs.items())
            self.assertEqual(before, after)  # memes valeurs...
            written = set(name for name, _ in fake.write_log[n:])
            for name in ("sim/weather/barometer_sealevel_inhg", "sim/weather/visibility_reported_m",
                         "sim/weather/wind_speed_kt[1]", "sim/weather/cloud_type[0]"):
                self.assertIn(name, written)  # ... mais bien reecrites
            self.assertIn("sim/operation/regen_weather", fake.commands_run)
            with io.open(os.path.join(h.dir, "XPWeather.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertEqual(log.count("Diagnostic : "), len(plugin_mod.DIAG_ITEMS))
            self.assertNotIn("introuvable", log)
            h.app.stop()
            self.assertEqual(fake.menu_texts(), [])  # menus et sous-menu retires
        finally:
            plugin_mod._load_simbrief = plugin_mod_orig
            h.close()
