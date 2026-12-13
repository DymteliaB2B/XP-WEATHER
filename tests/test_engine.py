# -*- coding: utf-8 -*-
import json
import os
import unittest

from tests import FIXTURES
from xpweather.config import Config
from xpweather.engine import AircraftState, WeatherEngine, interp_layers
from xpweather.geo import FT_TO_M, ISA_LAPSE_C_PER_M, uv_to_wind, wind_to_uv
from xpweather.metar import parse_metar
from xpweather.model import Station, WeatherData
from xpweather.sources import simbrief
from xpweather.sources.openmeteo import GridProfile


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

    @staticmethod
    def xp_current(layers, qnh=1013.25):
        """Meteo "actuelle" de X-Plane, telle que XPBridge.read_weather la retourne."""
        return {"qnh_hpa": qnh, "temp_sl_c": 15.0, "dew_sl_c": 10.0, "visibility_m": 10000.0,
                "rain": 0.0, "thunder": 0.0, "turbulence_pct": 0.0,
                "wind_layers": [(alt, d, s, 0.0, 0.0, 0.0) for alt, d, s in layers]}

    def test_prise_de_controle_en_vol_sans_saut(self):
        data = ofp_data()
        self.eng.set_data(data)
        fx = data.profile.fixes[5]
        h = 37000 * FT_TO_M
        st = AircraftState(fx.lat, fx.lon, h, h - 100.0)
        xp_layers = [(500.0, 90.0, 10.0), (5000.0, 90.0, 20.0), (12000.0, 90.0, 30.0)]
        cur = self.xp_current(xp_layers, qnh=1000.0)
        u0, v0 = interp_layers(cur["wind_layers"], h)[:2]
        out = self.eng.update(st, 0.5, 0.0, current=cur)
        # Premiere ecriture : le vent ressenti par l'avion est celui que X-Plane appliquait
        d, s = xp_wind_at(out, h)
        u, v = wind_to_uv(d, s)
        rate = self.cfg.wind_rate_kt_s * 0.5
        self.assertLess(((u - u0) ** 2 + (v - v0) ** 2) ** 0.5, rate + 0.05)
        self.assertAlmostEqual(out.qnh_hpa, 1000.0, delta=self.cfg.qnh_rate_hpa_s * 0.5 + 1e-6)
        self.assertIsNotNone(out.clouds)  # nuages appliques une fois, a la prise de controle
        # Puis convergence progressive vers le vent de l'OFP, sans aucun saut
        t, prev = 0.0, (u, v)
        for _ in range(int(1200 / 0.5)):
            t += 0.5
            out = self.eng.update(st, 0.5, t)
            u, v = wind_to_uv(*xp_wind_at(out, h))
            self.assertLessEqual(((u - prev[0]) ** 2 + (v - prev[1]) ** 2) ** 0.5, rate + 0.05)
            prev = (u, v)
        smp = data.profile.sample(fx.lat, fx.lon, h)
        self.assertLess(((u - smp.u) ** 2 + (v - smp.v) ** 2) ** 0.5, 2.0)

    def test_prise_de_controle_au_sol_immediate(self):
        self.eng.set_data(data_with(("LFLY 121030Z 18010KT 9999 SCT030 10/05 Q1010", 45.7, 5.1, 660)))
        cur = self.xp_current([(500.0, 90.0, 30.0)] * 3, qnh=990.0)
        out = self.eng.update(ground(45.7, 5.1), 0.5, 0.0, current=cur)
        self.assertAlmostEqual(out.qnh_hpa, 1010.0)
        self.assertAlmostEqual(out.wind_kt[0], 10.0, delta=0.01)

    def test_interpolation_couches_xp(self):
        layers = [(1000.0, 360.0, 10.0, 0.0, 0.0, 0.0), (3000.0, 360.0, 30.0, 4.0, 0.0, 0.0),
                  (0.0, 360.0, 0.0, 0.0, 0.0, 0.0)]
        u, v, turb = interp_layers(layers, 2000.0)[:3]
        self.assertAlmostEqual(uv_to_wind(u, v)[1], 20.0, places=6)
        self.assertAlmostEqual(turb, 2.0, places=6)
        self.assertAlmostEqual(uv_to_wind(*interp_layers(layers, 9000.0)[:2])[1], 30.0, places=6)
        # couches toutes a la meme altitude (X-Plane non initialise) : pas de division par zero
        flat = [(0.0, 90.0, 5.0, 0.0, 0.0, 0.0)] * 3
        self.assertAlmostEqual(uv_to_wind(*interp_layers(flat, 500.0)[:2])[1], 5.0, places=6)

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
        # couches fixes : ~FL100 et niveau de croisiere de l'OFP (FL370)
        self.assertAlmostEqual(out.wind_alt_m[1], 3000.0, delta=1.0)
        self.assertAlmostEqual(out.wind_alt_m[2], data.profile.cruise_m, delta=1.0)
        self.assertAlmostEqual(data.profile.cruise_m, h, delta=1.0)
        # brume dissipee et pas de pluie au-dessus des nuages
        self.assertGreater(out.visibility_m, 39000.0)
        self.assertEqual(out.rain, 0.0)

    def test_montee_sans_reecriture(self):
        """Couches de vent et temperature ne dependent pas de l'altitude de l'avion :
        X-Plane interpole lui-meme, rien ne change pendant la montee."""
        data = ofp_data()
        self.eng.set_data(data)
        fx = data.profile.fixes[5]
        outs = []
        for i, ft in enumerate((12000, 20000, 30000)):
            h = ft * FT_TO_M
            out = self.eng.update(AircraftState(fx.lat, fx.lon, h, h - 100.0), 0.5, i * 0.5)
            outs.append((list(out.wind_alt_m), list(out.wind_kt), list(out.wind_dir), out.temp_sl_c))
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[1], outs[2])

    @staticmethod
    def aloft_around(lat, lon, direction, speed, oat_at_10km=-50.0):
        """Profil Open-Meteo uniforme (meme vent a tous les niveaux) autour d'une position."""
        cols = []
        for dlat, dlon in ((0, 0), (1.3, 0), (0, 2), (-1.3, 0), (0, -2)):
            u, v = wind_to_uv(direction, speed)
            levels = [(alt, u, v, oat_at_10km + (10000.0 - alt) * 0.0065)
                      for alt in (1500.0, 3000.0, 5500.0, 9000.0, 10500.0, 12000.0)]
            cols.append((lat + dlat, lon + dlon, levels))
        return GridProfile(cols)

    def test_open_meteo_prioritaire_sur_l_ofp(self):
        data = ofp_data()
        self.eng.set_data(data)
        fx = data.profile.fixes[5]
        h = 37000 * FT_TO_M
        self.eng.aloft = self.aloft_around(fx.lat, fx.lon, 90.0, 40.0)
        out = self.eng.update(AircraftState(fx.lat, fx.lon, h, h - 100.0), 0.5, 0.0)
        for i in (1, 2):
            self.assertAlmostEqual(out.wind_dir[i], 90.0, delta=0.5)
            self.assertAlmostEqual(out.wind_kt[i], 40.0, delta=0.5)
        # temperature exterieure a la croisiere = celle d'Open-Meteo
        ambient = out.temp_sl_c - ISA_LAPSE_C_PER_M * min(h, 11000.0)
        self.assertAlmostEqual(ambient, -50.0 + (10000.0 - h) * 0.0065, delta=0.3)

    def test_open_meteo_trop_loin_retour_a_l_ofp(self):
        data = ofp_data()
        self.eng.set_data(data)
        fx = data.profile.fixes[5]
        h = 37000 * FT_TO_M
        self.eng.aloft = self.aloft_around(fx.lat + 8.0, fx.lon, 90.0, 40.0)  # ~900 km
        out = self.eng.update(AircraftState(fx.lat, fx.lon, h, h - 100.0), 0.5, 0.0)
        smp = data.profile.sample(fx.lat, fx.lon, h)
        d0, s0 = uv_to_wind(smp.u, smp.v)
        self.assertAlmostEqual(out.wind_dir[2], d0, delta=2.0)
        self.assertAlmostEqual(out.wind_kt[2], s0, delta=2.0)

    def test_palier_de_croisiere_detecte(self):
        self.eng.set_data(data_with(("EDLP 121030Z 27010KT 9999 SCT030 05/01 Q1012", 51.61, 8.62, 699),
                                    source="ivao"))
        self.eng.aloft = self.aloft_around(51.61, 8.62, 280.0, 100.0)
        t = 0.0

        def fly(alt_ft, seconds):
            nonlocal t
            h = alt_ft * FT_TO_M
            out = None
            for _ in range(int(seconds / 0.5)):
                t += 0.5
                out = self.eng.update(AircraftState(51.61, 8.62, h, h - 213.0), 0.5, t)
            return out

        out = fly(15000, 120)  # palier intermediaire : ne baisse pas la couche haute
        self.assertAlmostEqual(out.wind_alt_m[2], 9500.0, delta=1.0)
        out = fly(37000, 30)  # pas encore stabilise
        self.assertAlmostEqual(out.wind_alt_m[2], 9500.0, delta=1.0)
        out = fly(37000, 60)  # stabilise depuis plus d'une minute : couche haute a FL370
        self.assertAlmostEqual(out.wind_alt_m[2], 37000 * FT_TO_M, delta=1.0)
        self.assertAlmostEqual(self.eng.cruise_detected_m, 37000 * FT_TO_M, delta=1.0)
        out = fly(33000, 120)  # descente : la couche reste au plus haut palier
        self.assertAlmostEqual(out.wind_alt_m[2], 37000 * FT_TO_M, delta=1.0)
        self.eng.update(AircraftState(51.61, 8.62, 215.0, 2.0, on_ground=True), 0.5, t + 0.5)
        self.assertIsNone(self.eng.cruise_detected_m)  # nouveau vol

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
