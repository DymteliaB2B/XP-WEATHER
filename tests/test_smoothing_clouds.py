# -*- coding: utf-8 -*-
import unittest

from xpweather.clouds import CloudScheduler, XPCloud, significant_change, station_layers, xp_arrays
from xpweather.config import Config
from xpweather.geo import FT_TO_M, uv_to_wind, wind_to_uv
from xpweather.metar import parse_metar
from xpweather.model import Station
from xpweather.smoothing import LogSmoother, Smoother, VectorSmoother


def station(metar, elev_ft=0.0, lat=45.0, lon=5.0):
    m = parse_metar(metar)
    return Station(m.station, lat, lon, elev_ft * FT_TO_M, m)


class SmoothingTest(unittest.TestCase):
    def test_vitesse_plafonnee(self):
        s = Smoother(tau_s=1.0, max_rate=0.5)
        s.snap(1000.0)
        prev = 1000.0
        for _ in range(200):
            v = s.update(1020.0, 0.5)
            self.assertLessEqual(abs(v - prev), 0.25 + 1e-9)
            prev = v
        self.assertAlmostEqual(prev, 1020.0, places=3)

    def test_convergence_exponentielle(self):
        s = Smoother(tau_s=10.0)
        s.snap(0.0)
        for _ in range(20):
            s.update(1.0, 0.5)  # 10 s = 1 tau
        self.assertAlmostEqual(s.value, 1 - 2.718281828 ** -1, places=3)

    def test_visibilite_log(self):
        s = LogSmoother(tau_s=5.0, max_rate=0.1)
        s.snap(800.0)
        v = s.update(40000.0, 1.0)
        self.assertLess(v, 800.0 * 1.106)  # au plus e^0.1 par seconde
        self.assertGreater(v, 800.0)

    def test_vent_passe_par_le_nord(self):
        s = VectorSmoother(tau_s=5.0, max_rate=None)
        s.snap(*wind_to_uv(350.0, 20.0))
        target = wind_to_uv(10.0, 20.0)
        for _ in range(10):
            u, v = s.update(target[0], target[1], 0.5)
            d, spd = uv_to_wind(u, v)
            self.assertTrue(d >= 349.9 or d <= 10.1, d)
            self.assertGreater(spd, 18.0)


class CloudLayersTest(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(None)

    def test_conversion_msl(self):
        st = station("LFLS 121030Z 36005KT 9999 FEW030 SCT045 BKN080 03/M01 Q1022", elev_ft=1302)
        layers = station_layers(st)
        self.assertEqual([l.kind for l in layers], ["few", "sct", "bkn"])
        self.assertAlmostEqual(layers[0].base_m, (1302 + 3000) * FT_TO_M, places=3)
        for lo, hi in zip(layers, layers[1:]):
            self.assertLess(lo.tops_m, hi.base_m)

    def test_stratus_et_vv(self):
        self.assertEqual(station_layers(station("EGLL 121020Z 24005KT 0300 FG VV001 08/08 Q1019"))[0].kind, "stratus")
        self.assertEqual(station_layers(station("EGLL 121020Z 24005KT 2000 BR OVC004 08/08 Q1019"))[0].kind, "stratus")
        self.assertEqual(station_layers(station("EGLL 121020Z 24005KT 9999 OVC020 08/04 Q1019"))[0].kind, "ovc")

    def test_reduction_a_trois(self):
        st = station("EDDF 121020Z 25018KT 9999 FEW010 SCT020 BKN025CB BKN060 OVC100 14/10 Q0998")
        layers = station_layers(st)
        # FEW010 et SCT020 sacrifiees au profit du CB et des couches couvrantes
        self.assertEqual([(l.kind, l.cb) for l in layers], [("bkn", True), ("bkn", False), ("ovc", False)])
        # une couche basse significative est conservee
        st = station("EGLL 121020Z 24012KT 6000 SCT008 BKN020 BKN050 OVC100 10/09 Q1004")
        layers = station_layers(st)
        self.assertEqual([l.kind for l in layers], ["sct", "bkn", "ovc"])
        self.assertAlmostEqual(layers[0].base_m, 800 * FT_TO_M, places=3)

    def test_cirrus(self):
        layers = station_layers(station("LFMN 121030Z 06008KT 9999 FEW250 16/05 Q1021"))
        self.assertEqual(layers[0].kind, "cirrus")

    def test_ciel_clair(self):
        self.assertEqual(station_layers(station("LFMN 121030Z 06008KT CAVOK 16/05 Q1021")), [])
        arr = xp_arrays([], self.cfg)
        self.assertEqual(arr["type"], [0, 0, 0])
        self.assertEqual(arr["coverage"], [0.0, 0.0, 0.0])
        self.assertTrue(arr["base"][0] < arr["base"][1] < arr["base"][2])

    def test_codes_configurables(self):
        st = station("LFPG 121030Z 22015KT 9999 SCT030 BKN050 OVC080 09/08 Q1008")
        arr = xp_arrays(station_layers(st), self.cfg)
        self.assertEqual(arr["type"], [2, 3, 4])
        self.assertEqual(arr["coverage"], [3.0, 4.0, 5.0])


class SchedulerTest(unittest.TestCase):
    A = [XPCloud("sct", 1000, 1800)]
    B = [XPCloud("bkn", 1000, 1800)]

    def test_changements_significatifs(self):
        self.assertFalse(significant_change(self.A, [XPCloud("sct", 1150, 1900)]))
        self.assertTrue(significant_change(self.A, [XPCloud("sct", 1500, 2300)]))
        self.assertTrue(significant_change(self.A, self.B))
        self.assertFalse(significant_change(self.A, self.A + [XPCloud("cirrus", 8000, 8400)]))
        self.assertTrue(significant_change(self.A, self.A + [XPCloud("ovc", 3000, 4000)]))
        self.assertTrue(significant_change(self.A, []))

    def test_intervalle_et_gel(self):
        s = CloudScheduler()
        self.assertTrue(s.decide(self.A, 0.0, True, 0.0, 600.0, 300.0))
        s.committed(self.A, 0.0)
        # changement : il doit d'abord rester stable 20 s
        self.assertFalse(s.decide(self.B, 100.0, False, 3000.0, 600.0, 300.0))
        self.assertEqual(s.waiting_reason, "stabilisation")
        # puis respecter l'intervalle minimum
        self.assertFalse(s.decide(self.B, 130.0, False, 3000.0, 600.0, 300.0))
        self.assertTrue(s.waiting_reason.startswith("dans"))
        # jamais en finale
        self.assertFalse(s.decide(self.B, 700.0, False, 200.0, 600.0, 300.0))
        self.assertEqual(s.waiting_reason, "gel en finale")
        self.assertTrue(s.decide(self.B, 700.0, False, 3000.0, 600.0, 300.0))

    def test_forcage(self):
        s = CloudScheduler()
        s.committed(self.A, 0.0)
        s.force_next = True
        s.decide(self.B, 10.0, False, 3000.0, 600.0, 300.0)
        self.assertTrue(s.decide(self.B, 31.0, False, 3000.0, 600.0, 300.0))


if __name__ == "__main__":
    unittest.main()
