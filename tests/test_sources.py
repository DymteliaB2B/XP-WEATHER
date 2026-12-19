# -*- coding: utf-8 -*-
import copy
import json
import os
import unittest

from tests import FIXTURES
from xpweather.config import IVAO_API_URL, Config
from xpweather.geo import FT_TO_M, distance_km, uv_to_wind
from xpweather.sources import ivao, openmeteo, simbrief
from xpweather.sources.net import FetchError


def load_ofp():
    with open(os.path.join(FIXTURES, "simbrief_lfpg_lfmn.json")) as f:
        return json.load(f)


def to_json_v1(ofp):
    """Transforme un OFP json=v2 en ancien format json=1 (objets imbriques, {} pour les vides)."""
    v1 = copy.deepcopy(ofp)
    v1["navlog"] = {"fix": v1["navlog"]}
    for fx in v1["navlog"]["fix"]:
        fx["wind_data"] = {"level": fx["wind_data"]}
        fx["frequency"] = {}
    v1["alternate"] = v1["alternate"][0]
    v1["weather"]["altn_metar"] = v1["weather"]["altn_metar"][0]
    v1["weather"]["toaltn_metar"] = {}
    v1["origin"]["taf"] = {}
    return v1


class SimbriefTest(unittest.TestCase):
    def test_url(self):
        self.assertIn("userid=123456", simbrief.build_url("123456"))
        self.assertIn("username=pilote_fr", simbrief.build_url(" pilote_fr "))
        self.assertIn("json=v2", simbrief.build_url("x"))

    def test_identifiant_manquant(self):
        with self.assertRaises(FetchError) as ctx:
            simbrief.fetch_ofp("")
        self.assertIn("utilisateur", str(ctx.exception))

    def test_message_erreur(self):
        self.assertEqual(simbrief._error_message(b'{"fetch":{"status":"Error: Unknown UserID"}}'),
                         "Error: Unknown UserID")
        self.assertEqual(simbrief._error_message(b"<OFP><fetch><status>Error: No flight plan</status></fetch></OFP>"),
                         "Error: No flight plan")
        self.assertEqual(simbrief._error_message(b""), "")
        self.assertIn("identifiant inconnu", simbrief._french("Error: Unknown UserID"))
        self.assertIn("Error: Unknown UserID", simbrief._french("Error: Unknown UserID"))

    def _check(self, data):
        self.assertEqual([s.icao for s in data.stations], ["LFPG", "LFMN", "LFML"])
        lfpg = data.stations[0]
        self.assertAlmostEqual(lfpg.elev_m, 392 * FT_TO_M)
        self.assertEqual(lfpg.qnh_hpa, 1008.0)
        self.assertEqual(data.route_icaos, ["LFPG", "LFMN"])
        self.assertIn("LFPG-LFMN", data.label)
        self.assertIn("2026-12-12 10:42Z", data.label)
        self.assertEqual(len(data.profile), 10)
        # Echantillon exactement sur un point de route, a un niveau publie
        fx = data.profile.fixes[3]
        smp = data.profile.sample(fx.lat, fx.lon, 34000 * FT_TO_M)
        self.assertLess(smp.dist_km, 0.5)
        raw = load_ofp()["navlog"][3]["wind_data"]
        lvl = [l for l in raw if l["altitude"] == "34000"][0]
        d, s = uv_to_wind(smp.u, smp.v)
        self.assertAlmostEqual(d, float(lvl["wind_dir"]), delta=0.5)
        self.assertAlmostEqual(s, float(lvl["wind_spd"]), delta=0.5)
        self.assertAlmostEqual(smp.oat, float(lvl["oat"]), delta=0.01)

    def test_parse_v2(self):
        self._check(simbrief.parse_ofp(load_ofp()))

    def test_parse_ancien_format(self):
        self._check(simbrief.parse_ofp(to_json_v1(load_ofp())))

    def test_ofp_incomplet(self):
        ofp = load_ofp()
        ofp["destination"]["metar"] = ""
        ofp["weather"]["dest_metar"] = {}
        ofp["navlog"] = []
        data = simbrief.parse_ofp(ofp)
        self.assertEqual([s.icao for s in data.stations], ["LFPG", "LFML"])
        self.assertIsNone(data.profile)

    def test_niveaux_de_vol(self):
        ofp = load_ofp()
        for fx in ofp["navlog"]:
            for lv in fx["wind_data"]:
                lv["altitude"] = str(int(lv["altitude"]) // 100)
        data = simbrief.parse_ofp(ofp)
        self.assertAlmostEqual(data.profile.fixes[0].alts_m[-1], 45000 * FT_TO_M, places=3)


FEED = """2026/12/12 10:45
LFPG 121030Z 22015G27KT 3000 -RA BR BKN008 OVC015 09/08 Q1008
LFPO 121030Z 21012KT 9999 BKN012 10/08 Q1009
LFPO 121000Z 21010KT 9999 BKN010 10/08 Q1009
EGLL 121020Z VRB03KT 9999 FEW040 08/03 Q1019
ZZZZ 121030Z 00000KT 9999 NSC 10/05 Q1013

"""


class IvaoTest(unittest.TestCase):
    def test_texte(self):
        metars = ivao.parse_feed(FEED.encode("utf-8"))
        self.assertEqual(sorted(metars), ["EGLL", "LFPG", "LFPO", "ZZZZ"])
        self.assertEqual(metars["LFPO"].minute, 30)  # le plus recent est garde

    def test_json_api_v2(self):
        payload = json.dumps([
            {"airportIcao": "LFPG", "metar": "LFPG 121030Z 22015KT 9999 SCT030 09/08 Q1008", "updatedAt": "x"},
            {"airportIcao": "LFMN", "metar": "LFMN 121030Z 06008KT CAVOK 16/05 Q1021"},
        ])
        self.assertEqual(sorted(ivao.parse_feed(payload)), ["LFMN", "LFPG"])

    def test_positionnement(self):
        airports = {"LFPG": (49.0, 2.5, 119.0), "LFPO": (48.7, 2.4, 89.0), "EGLL": (51.5, -0.46, 25.0)}
        data = ivao.build_data(ivao.parse_feed(FEED), airports)
        self.assertEqual(sorted(s.icao for s in data.stations), ["EGLL", "LFPG", "LFPO"])
        self.assertEqual(data.source, "ivao")
        near = data.nearest(48.9, 2.45, k=8, radius_km=250)
        self.assertEqual(near[0][1].icao, "LFPG")
        self.assertNotIn("EGLL", [s.icao for _, s in near])

    def test_reponse_reelle_api_v2(self):
        """Extrait d'une vraie reponse de GET /v2/airports/all/metar (decembre 2026)."""
        with open(os.path.join(FIXTURES, "ivao_metar_v2.json"), "rb") as f:
            metars = ivao.parse_feed(f.read())
        self.assertEqual(sorted(metars), ["EGLL", "KJFK", "LFML", "LFMN", "LFPG"])
        self.assertEqual(metars["LFPG"].qnh_hpa, 1023)
        self.assertEqual((metars["LFPG"].wind_dir, metars["LFPG"].wind_speed_kt), (180, 8))
        self.assertTrue(metars["LFMN"].cavok)
        self.assertAlmostEqual(metars["KJFK"].qnh_hpa, 30.11 * 33.8639, delta=0.1)
        self.assertEqual(metars["KJFK"].gust_kt, 21)
        self.assertEqual(metars["EGLL"].clouds[0].cover, "SCT")  # TEMPO BKN014 ignore

    def test_url_par_defaut(self):
        cfg = Config(None)
        self.assertEqual(cfg.ivao_url, IVAO_API_URL)
        # l'ancien serveur wx.ivao.aero ne repond plus : remplace automatiquement
        cfg.parser.set("ivao", "url", "https://wx.ivao.aero/metar.php")
        self.assertEqual(cfg.ivao_url, IVAO_API_URL)

    def test_cle_refusee(self):
        calls = []

        def fake_get(url, headers=None, timeout=25.0):
            calls.append(dict(headers or {}))
            if "apiKey" in (headers or {}):
                raise FetchError("HTTP 401", status=401)
            return b"[]"

        orig = ivao.http_get
        ivao.http_get = fake_get
        try:
            self.assertEqual(ivao.fetch_feed("", api_key="mauvaise"), b"[]")
        finally:
            ivao.http_get = orig
        self.assertEqual([("apiKey" in c) for c in calls], [True, False])

    def test_rien_de_lisible(self):
        orig = ivao.fetch_feed
        ivao.fetch_feed = lambda *a, **k: b"<html>maintenance</html>"
        try:
            with self.assertRaises(FetchError):
                ivao.load("http://x", "", {"LFPG": (49.0, 2.5, 119.0)})
        finally:
            ivao.fetch_feed = orig


if __name__ == "__main__":
    unittest.main()


OM_FIXTURE = os.path.join(FIXTURES, "openmeteo_edlp.json")
OM_T0 = 1765620000  # premiere heure du fichier


class OpenMeteoTest(unittest.TestCase):
    """Reponse au format documente de l'API Open-Meteo (5 points autour de EDLP)."""

    def data(self):
        with open(OM_FIXTURE, "rb") as f:
            return openmeteo.parse(f.read(), center=(51.6, 8.6))

    def test_url(self):
        pts = openmeteo.grid_points(51.6, 8.6)
        self.assertEqual(len(pts), 5)
        self.assertAlmostEqual(distance_km(51.6, 8.6, *pts[1]), openmeteo.RING_KM, delta=2.0)
        self.assertAlmostEqual(distance_km(51.6, 8.6, *pts[2]), openmeteo.RING_KM, delta=2.0)
        url = openmeteo.build_url(pts)
        self.assertTrue(url.startswith("https://api.open-meteo.com/v1/forecast?latitude=51.600,52.949"))
        for part in ("wind_speed_250hPa", "geopotential_height_150hPa", "temperature_850hPa",
                     "wind_speed_unit=kn", "timeformat=unixtime", "forecast_hours=6", "past_hours=1"):
            self.assertIn(part, url)
        self.assertNotIn("models=", url)  # best_match : valeur par defaut de l'API
        self.assertIn("models=ecmwf_ifs025", openmeteo.build_url(pts, "ecmwf_ifs025"))
        # pres de l'antimeridien et du pole : coordonnees valides
        for lat, lon in openmeteo.grid_points(89.5, 179.5):
            self.assertTrue(-90 < lat < 90 and -180 <= lon < 180)

    def test_decodage(self):
        data = self.data()
        self.assertEqual(len(data), 5)
        prof = data.profile_at(OM_T0)
        # Au centre, niveau 250 hPa (10390 m) : 280/112, -54.3 C
        smp = prof.sample(51.6, 8.6, 10390.0)
        d, s = uv_to_wind(smp.u, smp.v)
        self.assertAlmostEqual(d, 280.0, delta=1.0)
        self.assertAlmostEqual(s, 112.0, delta=1.0)
        self.assertAlmostEqual(smp.oat, -54.3, delta=0.3)
        self.assertLess(smp.dist_km, 1.0)
        # Entre deux niveaux : interpolation verticale
        mid = prof.sample(51.6, 8.6, (10390.0 + 11820.0) / 2)
        self.assertAlmostEqual(uv_to_wind(mid.u, mid.v)[1], 104.0, delta=1.5)
        # Une demi-heure plus tard : interpolation dans le temps (+0.5 kt par heure)
        later = data.profile_at(OM_T0 + 1800).sample(51.6, 8.6, 10390.0)
        self.assertAlmostEqual(uv_to_wind(later.u, later.v)[1], 112.25, delta=0.3)
        # Hors des heures disponibles : premiere / derniere heure
        first = data.profile_at(0).sample(51.6, 8.6, 10390.0)
        last = data.profile_at(OM_T0 + 10 * 3600).sample(51.6, 8.6, 10390.0)
        self.assertAlmostEqual(uv_to_wind(first.u, first.v)[1], 112.0, delta=1.0)
        self.assertAlmostEqual(uv_to_wind(last.u, last.v)[1], 115.0, delta=1.0)

    def test_turbulence_de_cisaillement(self):
        calm = [(3000.0, 10.0, 0.0, -5.0), (6000.0, 20.0, 0.0, -25.0)]  # ~1 kt / 1000 ft
        self.assertEqual(openmeteo.shear_turbulence(calm), [0.0, 0.0])
        strong = [(9000.0, 40.0, 0.0, -45.0), (10000.0, 100.0, 0.0, -50.0)]  # ~18 kt / 1000 ft
        self.assertTrue(all(t > 2.0 for t in openmeteo.shear_turbulence(strong)))

    def test_altitude_pression(self):
        self.assertAlmostEqual(openmeteo.pressure_altitude_m(500), 5574.0, delta=15.0)
        self.assertAlmostEqual(openmeteo.pressure_altitude_m(250), 10363.0, delta=15.0)
        self.assertAlmostEqual(openmeteo.pressure_altitude_m(150), 13608.0, delta=20.0)

    def test_erreurs(self):
        orig = openmeteo.http_get
        try:
            def quota(url, headers=None, timeout=25.0):
                raise FetchError("HTTP 429", status=429,
                                 body=b'{"error":true,"reason":"Daily API request limit exceeded. Please try again tomorrow."}')
            openmeteo.http_get = quota
            with self.assertRaises(FetchError) as ctx:
                openmeteo.fetch("https://api.open-meteo.com/v1/forecast?x")
            self.assertEqual(ctx.exception.status, 429)
            self.assertIn("quota", str(ctx.exception))
        finally:
            openmeteo.http_get = orig
        with self.assertRaises(FetchError) as ctx:
            openmeteo.parse(b'{"error":true,"reason":"Cannot initialize WeatherVariable from invalid String value"}')
        self.assertIn("invalid String", str(ctx.exception))
        with self.assertRaises(FetchError):
            openmeteo.parse(b"<html>")
        with self.assertRaises(FetchError):
            openmeteo.parse(b'[{"latitude": 1, "longitude": 2, "hourly": {"time": []}}]')

    def test_un_seul_point_et_valeurs_manquantes(self):
        with open(OM_FIXTURE) as f:
            items = json.load(f)
        one = items[0]
        one["hourly"]["temperature_300hPa"] = [None] * 7
        one["hourly"]["wind_speed_150hPa"] = [None] * 7
        del one["hourly"]["geopotential_height_850hPa"]
        data = openmeteo.parse(json.dumps(one).encode("utf-8"))  # un objet seul, pas une liste
        self.assertEqual(len(data), 1)
        prof = data.profile_at(OM_T0)
        self.assertEqual(len(prof.columns[0][2]), 7)  # niveau 150 hPa sans vent : ignore
        smp = prof.sample(51.6, 8.6, 9170.0)
        self.assertAlmostEqual(smp.oat, 15.0 - 6.5 * 9.17, delta=0.5)  # temperature standard
        self.assertAlmostEqual(prof.columns[0][2][0][0], openmeteo.pressure_altitude_m(850), delta=1.0)


class OpenMeteoReponseReelleTest(unittest.TestCase):
    """Vraie reponse de l'API (5 points autour de EDLP, 19/12/2026 14h-20h UTC)."""

    def test_decodage(self):
        path = os.path.join(FIXTURES, "openmeteo_edlp_reel.json")
        with open(path, "rb") as f:
            raw = f.read()
        items = json.loads(raw.decode("utf-8"))
        data = openmeteo.parse(raw, center=(51.614, 8.616))
        self.assertEqual(len(data), 5)
        col = data.columns[0]
        self.assertEqual(len(col.times), 7)
        self.assertEqual(len(col.levels[1]), len(openmeteo.LEVELS_HPA))
        hourly = items[0]["hourly"]
        t = hourly["time"][1]
        z = hourly["geopotential_height_250hPa"][1]
        prof = openmeteo.GridProfile([(col.lat, col.lon, col.at_time(t))])
        smp = prof.sample(col.lat, col.lon, z)
        d, s = uv_to_wind(smp.u, smp.v)
        self.assertAlmostEqual(s, hourly["wind_speed_250hPa"][1], delta=0.05)
        self.assertAlmostEqual((d - hourly["wind_direction_250hPa"][1] + 180) % 360 - 180, 0.0, delta=0.1)
        self.assertAlmostEqual(smp.oat, hourly["temperature_250hPa"][1], delta=0.05)
