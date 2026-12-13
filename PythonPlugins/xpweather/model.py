# -*- coding: utf-8 -*-
"""Donnees meteo : stations METAR et profil de vents en altitude."""
import math
import time

from . import geo
from .metar import is_freezing_or_snow, precipitation_ratio, thunderstorm_ratio


class Station(object):
    """Une station METAR positionnee (lat/lon/altitude)."""

    def __init__(self, icao, lat, lon, elev_m, metar):
        self.icao = icao
        self.lat = float(lat)
        self.lon = float(lon)
        self.elev_m = float(elev_m or 0.0)
        self.metar = metar

        m = metar
        self.qnh_hpa = m.qnh_hpa
        self.temp_c = m.temperature_c
        self.dew_c = m.dewpoint_c
        self.temp_sl_c = geo.sealevel_temp_from(m.temperature_c, self.elev_m) if m.temperature_c is not None else None
        if m.temperature_c is not None and m.dewpoint_c is not None:
            self.spread_c = max(0.0, m.temperature_c - m.dewpoint_c)
        else:
            self.spread_c = None
        self.wind_speed_kt = m.wind_speed_kt
        self.wind_dir = m.wind_dir  # None si VRB / inconnu
        self.gust_excess_kt = max(0.0, (m.gust_kt or 0.0) - (m.wind_speed_kt or 0.0)) if m.gust_kt else 0.0
        if m.wind_var_from is not None and m.wind_var_to is not None:
            self.wind_var_half = ((m.wind_var_to - m.wind_var_from) % 360.0) / 2.0
        else:
            self.wind_var_half = 0.0
        self.visibility_m = m.visibility_m  # None = non renseignee
        self.unlimited_visibility = m.unlimited_visibility or m.visibility_m is None
        self.rain = precipitation_ratio(m)
        self.thunder = thunderstorm_ratio(m)
        self.frozen = is_freezing_or_snow(m)

    def runway_friction(self):
        """0 = sec, 1 = mouille, 2 = contamine (neige, verglas, forte pluie)."""
        if self.frozen and self.rain > 0.05:
            return 2
        if self.rain >= 0.7:
            return 2
        if self.rain > 0.05:
            return 1
        return 0

    def __repr__(self):
        return "Station(%s %.3f %.3f %.0fm)" % (self.icao, self.lat, self.lon, self.elev_m)


class ProfileFix(object):
    """Un point de la route SimBrief avec ses niveaux de vent/temperature."""

    __slots__ = ("ident", "lat", "lon", "alts_m", "us", "vs", "oats", "turb")

    def __init__(self, ident, lat, lon, levels, turb=0.0):
        # levels : liste de (altitude_m, direction, vitesse_kt, oat_c ou None)
        levels = sorted(levels, key=lambda l: l[0])
        self.ident = ident
        self.lat = float(lat)
        self.lon = float(lon)
        self.alts_m = [l[0] for l in levels]
        self.us, self.vs, self.oats = [], [], []
        for alt, d, s, oat in levels:
            u, v = geo.wind_to_uv(d, s)
            self.us.append(u)
            self.vs.append(v)
            self.oats.append(oat)
        self.turb = turb

    def at(self, alt_m):
        """(u, v, oat) interpoles verticalement."""
        alts = self.alts_m
        if alt_m <= alts[0]:
            return self.us[0], self.vs[0], self.oats[0]
        if alt_m >= alts[-1]:
            return self.us[-1], self.vs[-1], self.oats[-1]
        lo, hi = 0, len(alts) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if alts[mid] <= alt_m:
                lo = mid
            else:
                hi = mid
        t = (alt_m - alts[lo]) / max(1e-6, alts[hi] - alts[lo])
        oat_lo, oat_hi = self.oats[lo], self.oats[hi]
        if oat_lo is None or oat_hi is None:
            oat = oat_lo if oat_hi is None else oat_hi
        else:
            oat = geo.lerp(oat_lo, oat_hi, t)
        return geo.lerp(self.us[lo], self.us[hi], t), geo.lerp(self.vs[lo], self.vs[hi], t), oat


class ProfileSample(object):
    __slots__ = ("u", "v", "oat", "turb", "dist_km")

    def __init__(self, u, v, oat, turb, dist_km):
        self.u, self.v, self.oat, self.turb, self.dist_km = u, v, oat, turb, dist_km


class WindProfile(object):
    """Vents/temperatures en altitude le long d'une route (OFP SimBrief)."""

    def __init__(self, fixes, label="", cruise_m=None):
        self.fixes = [f for f in fixes if f.alts_m]
        self.label = label
        self.cruise_m = cruise_m  # niveau de croisiere de l'OFP (m), si connu

    def __len__(self):
        return len(self.fixes)

    def locate(self, lat, lon):
        """Segment de route le plus proche : (index, fraction, distance_km)."""
        fixes = self.fixes
        if not fixes:
            return None
        if len(fixes) == 1:
            return 0, 0.0, geo.distance_km(lat, lon, fixes[0].lat, fixes[0].lon)
        best = None
        prev = geo.local_xy_km(lat, lon, fixes[0].lat, fixes[0].lon)
        for i in range(len(fixes) - 1):
            cur = geo.local_xy_km(lat, lon, fixes[i + 1].lat, fixes[i + 1].lon)
            d, t = geo.point_segment(0.0, 0.0, prev[0], prev[1], cur[0], cur[1])
            if best is None or d < best[2]:
                best = (i, t, d)
            prev = cur
        return best

    def sample(self, lat, lon, alt_m):
        loc = self.locate(lat, lon)
        if loc is None:
            return None
        i, t, dist = loc
        a = self.fixes[i]
        ua, va, oa = a.at(alt_m)
        if i + 1 >= len(self.fixes) or t <= 0.0:
            return ProfileSample(ua, va, oa, a.turb, dist)
        b = self.fixes[i + 1]
        ub, vb, ob = b.at(alt_m)
        if oa is None or ob is None:
            oat = oa if ob is None else ob
        else:
            oat = geo.lerp(oa, ob, t)
        return ProfileSample(geo.lerp(ua, ub, t), geo.lerp(va, vb, t), oat, geo.lerp(a.turb, b.turb, t), dist)


class WeatherData(object):
    """Un jeu de donnees complet issu d'une source (SimBrief ou IVAO)."""

    def __init__(self, source, stations, profile=None, label="", route_icaos=None):
        self.source = source
        self.stations = list(stations)
        self.profile = profile
        self.label = label
        self.route_icaos = route_icaos or []
        self.loaded_at = time.time()

    def nearest(self, lat, lon, k=8, radius_km=None):
        """Les k stations les plus proches : liste de (distance_km, station).

        Si aucune station n'est dans le rayon, on garde quand meme les 3 plus
        proches (survol oceanique par exemple).
        """
        if not self.stations:
            return []
        lat_window = None if radius_km is None else radius_km / 111.0 + 0.5
        cand = []
        for st in self.stations:
            if lat_window is not None and abs(st.lat - lat) > lat_window:
                continue
            cand.append((geo.distance_km(lat, lon, st.lat, st.lon), st))
        cand.sort(key=lambda x: x[0])
        if radius_km is not None:
            inside = [c for c in cand if c[0] <= radius_km]
            if inside:
                return inside[:k]
            # Personne dans le rayon : on cherche sur toutes les stations.
            cand = sorted(((geo.distance_km(lat, lon, s.lat, s.lon), s) for s in self.stations),
                          key=lambda x: x[0])
            return cand[:3]
        return cand[:k]


def idw_weights(neighbours, radius_km=None, d0_km=3.0, power=2.0):
    """Poids d'interpolation (inverse de la distance), normalises.

    Les poids decroissent jusqu'a 0 au bord du rayon pour eviter les sauts
    quand une station entre ou sort de la selection.
    """
    raw = []
    for d, st in neighbours:
        w = 1.0 / math.pow(max(d, d0_km), power)
        if radius_km is not None and d > 0.6 * radius_km:
            w *= geo.clamp((radius_km - d) / (0.4 * radius_km), 0.0, 1.0) + 1e-9
        raw.append(w)
    total = sum(raw)
    if total <= 0:
        return [1.0 / len(raw)] * len(raw) if raw else []
    return [w / total for w in raw]
