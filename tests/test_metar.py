# -*- coding: utf-8 -*-
import unittest

from xpweather.metar import is_freezing_or_snow, parse_metar, precipitation_ratio, thunderstorm_ratio


class MetarTest(unittest.TestCase):
    def test_icao_complet(self):
        m = parse_metar("LFPG 121030Z 22015G27KT 190V250 3000 -RA BR BKN008 OVC015 09/08 Q1008 TEMPO 1500 RA BKN005")
        self.assertEqual(m.station, "LFPG")
        self.assertEqual((m.day, m.hour, m.minute), (12, 10, 30))
        self.assertEqual((m.wind_dir, m.wind_speed_kt, m.gust_kt), (220.0, 15.0, 27.0))
        self.assertEqual((m.wind_var_from, m.wind_var_to), (190.0, 250.0))
        self.assertEqual(m.visibility_m, 3000.0)
        self.assertEqual(m.weather, ["-RA", "BR"])
        self.assertEqual([(c.cover, c.base_ft) for c in m.clouds], [("BKN", 800.0), ("OVC", 1500.0)])
        self.assertEqual((m.temperature_c, m.dewpoint_c, m.qnh_hpa), (9.0, 8.0, 1008.0))

    def test_tendance_ignoree(self):
        m = parse_metar("LFPG 121030Z 22015KT 9999 SCT030 09/08 Q1008 TEMPO 1500 +TSRA BKN005CB")
        self.assertEqual(m.weather, [])
        self.assertEqual(len(m.clouds), 1)

    def test_cavok(self):
        m = parse_metar("METAR LFMN 121030Z 06008KT CAVOK 16/05 Q1021 NOSIG=")
        self.assertTrue(m.cavok and m.no_clouds and m.unlimited_visibility)
        self.assertEqual(m.clouds, [])
        self.assertEqual(m.qnh_hpa, 1021.0)

    def test_format_us(self):
        m = parse_metar("KMIA 191053Z 19008KT 1 1/2SM BR OVC004 22/22 A2998 RMK AO2 SLP151\nT02220222 $")
        self.assertAlmostEqual(m.visibility_m, 1.5 * 1609.344)
        self.assertAlmostEqual(m.qnh_hpa, 29.98 * 33.8639, places=2)
        self.assertEqual(m.weather, ["BR"])
        m = parse_metar("KEYW 191053Z AUTO 19005KT 10SM CLR 23/23 A2999 RMK AO2")
        self.assertTrue(m.unlimited_visibility)
        self.assertTrue(m.no_clouds)
        m = parse_metar("KSFO 121056Z 00000KT M1/4SM FG VV001 12/12 A3001")
        self.assertAlmostEqual(m.visibility_m, 0.25 * 1609.344)
        self.assertEqual(m.clouds[0].cover, "VV")
        self.assertEqual(m.clouds[0].base_ft, 100.0)
        self.assertEqual(m.wind_speed_kt, 0.0)
        m = parse_metar("KDEN 121053Z 27012KT P6SM FEW100 M02/M10 A3012")
        self.assertTrue(m.unlimited_visibility)
        self.assertEqual((m.temperature_c, m.dewpoint_c), (-2.0, -10.0))

    def test_unites_vent(self):
        m = parse_metar("UUEE 121030Z 27005MPS 9999 SCT020 M05/M08 Q1015 NOSIG")
        self.assertAlmostEqual(m.wind_speed_kt, 5 * 1.943844, places=3)
        m = parse_metar("EGLL 121020Z VRB03KT 9999NDV FEW040 08/03 Q1019")
        self.assertTrue(m.wind_variable)
        self.assertIsNone(m.wind_dir)
        self.assertEqual(m.visibility_m, 9999.0)

    def test_auto_donnees_manquantes(self):
        m = parse_metar("LFXX 121030Z AUTO /////KT //// // ////// ///// Q////")
        self.assertIsNotNone(m)
        self.assertIsNone(m.wind_speed_kt)
        self.assertIsNone(m.qnh_hpa)
        self.assertEqual(m.clouds, [])
        m = parse_metar("LFYY 121030Z AUTO 24010KT 9999 BKN///TCU OVC030/// 10/// Q1012")
        self.assertEqual([(c.cover, c.base_ft) for c in m.clouds], [("OVC", 3000.0)])
        self.assertEqual(m.temperature_c, 10.0)
        self.assertIsNone(m.dewpoint_c)

    def test_rvr_et_cb(self):
        m = parse_metar("EDDF 121020Z 25018G32KT 1200 R25L/1100U +TSRA SCT008 BKN025CB 14/13 Q0998")
        self.assertEqual(m.visibility_m, 1200.0)
        self.assertEqual(m.weather, ["+TSRA"])
        self.assertEqual(m.clouds[1].kind, "CB")
        self.assertGreaterEqual(thunderstorm_ratio(m), 0.8)
        self.assertGreaterEqual(precipitation_ratio(m), 0.85)

    def test_phenomenes(self):
        self.assertEqual(precipitation_ratio(parse_metar("LFPO 121030Z 24010KT 9999 FEW030 10/05 Q1015")), 0.0)
        light = precipitation_ratio(parse_metar("LFPO 121030Z 24010KT 6000 -DZ OVC008 10/09 Q1015"))
        heavy = precipitation_ratio(parse_metar("LFPO 121030Z 24010KT 2000 +RA OVC008 10/09 Q1015"))
        self.assertLess(light, heavy)
        self.assertLess(precipitation_ratio(parse_metar("LFPO 121030Z 24010KT 9999 VCSH 10/05 Q1015")), 0.2)
        self.assertTrue(is_freezing_or_snow(parse_metar("ESSA 121020Z 01010KT 1500 -SN BKN006 M03/M04 Q1002")))
        self.assertTrue(is_freezing_or_snow(parse_metar("LFST 121030Z 00000KT 0800 FZFG VV002 M02/M02 Q1030")))
        self.assertFalse(is_freezing_or_snow(parse_metar("LFST 121030Z 00000KT 0800 FG VV002 02/02 Q1030")))
        self.assertEqual(thunderstorm_ratio(parse_metar("LFPO 121030Z 24010KT 9999 VCTS SCT040CB 20/15 Q1012")), 0.2)

    def test_illisible(self):
        self.assertIsNone(parse_metar(""))
        self.assertIsNone(parse_metar("2026/12/12 10:30"))
        self.assertIsNone(parse_metar("no metar here"))


if __name__ == "__main__":
    unittest.main()
