# -*- coding: utf-8 -*-
"""Positions des aeroports (pour placer les METAR IVAO), lues dans la base de navigation X-Plane.

La lecture se fait par petits morceaux dans la boucle de vol pour ne pas
provoquer de saccade. L'unite de l'altitude renvoyee par le SDK n'etant pas
documentee, elle est calibree sur quelques aeroports d'altitude connue.
"""
import re

FT_TO_M = 0.3048
_ICAO_RE = re.compile(r"^[A-Z][A-Z0-9]{3}$")

# Aeroports d'altitude connue (pieds)
REFERENCE_FT = {
    "KDEN": 5434.0, "MMMX": 7316.0, "FAOR": 5558.0, "HAAB": 7625.0, "SLLP": 13325.0,
    "SEQM": 7874.0, "SKBO": 8361.0, "KSLC": 4227.0, "LFLS": 1302.0, "LSZH": 1416.0,
    "LEMD": 2001.0, "OIII": 3962.0, "VNKT": 4390.0, "KABQ": 5355.0, "SPZO": 10860.0,
}


class AirportDB(object):
    def __init__(self):
        self._raw = {}
        self.airports = {}  # ICAO -> (lat, lon, altitude_m)
        self.done = False
        self.height_unit = None  # "ft" ou "m"
        self.scanned = 0

    def add(self, ident, lat, lon, height):
        self.scanned += 1
        ident = (ident or "").strip().upper()
        if not _ICAO_RE.match(ident):
            return
        try:
            self._raw[ident] = (float(lat), float(lon), float(height))
        except (TypeError, ValueError):
            pass

    def calibrate(self):
        """Determine si les altitudes du SDK sont en pieds ou en metres."""
        ratios = []
        for icao, ref_ft in REFERENCE_FT.items():
            rec = self._raw.get(icao)
            if rec is not None and rec[2] > 1.0:
                ratios.append(rec[2] / ref_ft)
        if not ratios:
            return "m", 0
        ratios.sort()
        med = ratios[len(ratios) // 2]
        if 0.85 <= med <= 1.15:
            return "ft", len(ratios)
        return "m", len(ratios)

    def finish(self):
        unit, _ = self.calibrate()
        self.height_unit = unit
        factor = FT_TO_M if unit == "ft" else 1.0
        self.airports = dict((k, (v[0], v[1], v[2] * factor)) for k, v in self._raw.items())
        self._raw = {}
        self.done = True
        return len(self.airports)
