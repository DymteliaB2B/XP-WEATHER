# -*- coding: utf-8 -*-
import json
import os
import unittest

from tests import FIXTURES
from xpweather.config import Config
from xpweather.engine import AircraftState, WeatherEngine
from xpweather.geo import FT_TO_M, ISA_LAPSE_C_PER_M, uv_to_wind, wind_to_uv
from xpweather.metar import parse_metar
from xpweather.model import Station, WeatherData
from xpweather.sources import simbrief


def ofp_data():
    with open(os.path.join(FIXTURES, "simbrief_lfpg_lfmn.json")) as f:
        return simbrief.parse_ofp(json.load(f))


def data_with(*metars, **kw):
    stations = []
    for txt, lat, lon, elev_ft in metars:
        m = parse_metar(txt)
        stations.append(Station(m.station, lat, lon, elev_ft * FT_TO_M, m))
    return WeatherData(kw.get("source", "simbrief"), stations, profile=kw.get("profile"))


def ground(lat, lon, elev_m=0.0):
    return AircraftState(lat, lon, elev_m + 2.0, 2.0, on_ground=True)


def xp_wind_at(out, alt_m):
    """Vent que X-Plane calcule a une altitude (interpolation lineaire entre couches)."""
    alts = out.wind_alt_m
    uv = [wind_to_uv(d, s) for d, s in zip(out.wind_dir, out.wind_kt)]
    if alt_m <= alts[0]:
        u, v = uv[0]
    elif alt_m >= alts[2]:
        u, v = uv[2]
    else:
        i = 0 if alt_m < alts[1] else 1
        t = (alt_m - alts[i]) / (alts[i + 1] - alts[i])
        u = uv[i][0] + (uv[i + 1][0] - uv[i][0]) * t
        v = uv[i][1] + (uv[i + 1][1] - uv[i][1]) * t
    return uv_to_wind(u, v)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(None)
        self.eng = WeatherEngine(self.cfg)

    def test_pas_de_donnees(self):
        self.assertIsNone(self.eng.update(ground(45, 5), 0.5, 0.0))
        self.eng.set_data(WeatherData("ivao", []))
        self.assertIsNone(self.eng.update(ground(45, 5), 0.5, 0.0))

    def test_nouveau_metar_sans_saut(self):
        self.eng.set_data(data_with(("LFLY 121030Z 18010KT 9999 SCT030 10/05 Q1010", 45.7, 5.1, 660)))
        out = self.eng.update(ground(45.7, 5.1), 0.5, 0.0)
        self.assertAlmostEqual(out.qnh_hpa, 1010.0)
        # Nouveau METAR tres different : la valeur doit glisser, pas sauter
        self.eng.set_data(data_with(("LFLY 121100Z 36025KT 0800 +RA OVC003 02/01 Q0995", 45.7, 5.1, 660)))
        out = self.eng.update(ground(45.7, 5.1), 0.5, 0.5)
        self.assertGreater(out.qnh_hpa, 1009.9)
        self.assertGreater(out.visibility_m, 9000.0)
        self.assertIsNone(out.clouds)  # nuages : attente de stabilisation
        t = 0.5
        for _ in range(int(1800 / 0.5)):
            t += 0.5
            out = self.eng.update(ground(45.7, 5.1), 0.5, t)
        self.assertAlmostEqual(out.qnh_hpa, 995.0, delta=0.05)
        self.assertAlmostEqual(out.visibility_m, 800.0, delta=5.0)
        self.assertAlmostEqual(out.wind_kt[0], 25.0, delta=0.1)
        self.assertEqual(self.eng.scheduler.applied[0].kind, "stratus")  # OVC003
        self.assertEqual(self.eng.scheduler.commits, 2)

    def test_teleportation(self):
        self.eng.set_data(data_with(
            ("LFLY 121030Z 18010KT 9999 SCT030 10/05 Q1010", 45.7, 5.1, 660),
            ("EGLL 121020Z 24005KT 2000 BR OVC004 08/08 Q1025", 51.47, -0.46, 83)))
        self.eng.update(ground(45.7, 5.1), 0.5, 0.0)
        out = self.eng.update(ground(51.47, -0.46), 0.5, 0.5)
        self.assertAlmostEqual(out.qnh_hpa, 1025.0, delta=0.01)
        self.assertEqual(out.clouds[0].kind, "stratus")

    def test_croisiere_selon_ofp(self):
        data = ofp_data()
        self.eng.set_data(data)
        fx = data.profile.fixes[5]
        h = 37000 * FT_TO_M
        st = AircraftState(fx.lat, fx.lon, h, h - 100.0)
        out = self.eng.update(st, 0.5, 0.0)
        smp = data.profile.sample(fx.lat, fx.lon, h)
        # temperature exterieure vue par X-Plane = temperature OFP
        ambient = out.temp_sl_c - ISA_LAPSE_C_PER_M * min(h, 11000.0)
        self.assertAlmostEqual(ambient, smp.oat, delta=0.2)
        # vent a l'altitude de l'avion = vent OFP (a l'interpolation lineaire pres)
        d, s = xp_wind_at(out, h)
        d0, s0 = uv_to_wind(smp.u, smp.v)
        self.assertAlmostEqual(d, d0, delta=2.0)
        self.assertAlmostEqual(s, s0, delta=2.0)
        # couches 1 et 2 encadrent l'avion
        self.assertLess(out.wind_alt_m[1], h)
        self.assertGreater(out.wind_alt_m[2], h)
        # brume dissipee et pas de pluie au-dessus des nuages
        self.assertGreater(out.visibility_m, 39000.0)
        self.assertEqual(out.rain, 0.0)

    def test_pluie_sous_les_nuages(self):
        self.eng.set_data(data_with(("LFPG 121030Z 22015KT 3000 RA BKN008 OVC015 09/08 Q1008", 49.0, 2.55, 392)))
        out = self.eng.update(AircraftState(49.0, 2.55, 300.0, 180.0), 0.5, 0.0)
        self.assertGreater(out.rain, 0.5)

    def test_vent_variable(self):
        self.eng.set_data(data_with(("EGLL 121020Z VRB03KT 9999 FEW040 08/03 Q1019", 51.47, -0.46, 83)))
        out = self.eng.update(ground(51.47, -0.46), 0.5, 0.0)
        self.assertAlmostEqual(out.wind_kt[0], 3.0, delta=0.01)

    def test_loin_de_la_route(self):
        data = ofp_data()
        self.eng.set_data(data)
        # a ~600 km de la route : profil synthetique, pas de vent de jet
        out = self.eng.update(AircraftState(41.0, -4.0, 11000.0, 10000.0), 0.5, 0.0)
        self.assertLess(max(out.wind_kt), 70.0)

    def test_reconfiguration_conserve_les_valeurs(self):
        self.eng.set_data(data_with(("LFLY 121030Z 18010KT 9999 SCT030 10/05 Q1010", 45.7, 5.1, 660)))
        self.eng.update(ground(45.7, 5.1), 0.5, 0.0)
        cfg = Config(None)
        cfg.parser.set("transitions", "douceur", "3")
        self.eng.reconfigure(cfg)
        self.assertAlmostEqual(self.eng.s_qnh.value, 1010.0)
        self.assertAlmostEqual(self.eng.s_qnh.tau, 360.0)


if __name__ == "__main__":
    unittest.main()
