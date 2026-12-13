# -*- coding: utf-8 -*-
"""Source Open-Meteo : vents et temperatures en altitude, mis a jour en vol.

Previsions des modeles meteo (GFS, ECMWF, ICON... ; `best_match` choisit le
meilleur pour la region) sur des niveaux de pression, du FL050 au FL450, en
quelques points autour de l'avion. Gratuit pour un usage non commercial, sans
cle ; le quota est compte par adresse IP.

GET https://api.open-meteo.com/v1/forecast?latitude=a,b&longitude=c,d
    &hourly=temperature_250hPa,wind_speed_250hPa,wind_direction_250hPa,
            geopotential_height_250hPa,...
    &wind_speed_unit=kn&timeformat=unixtime&forecast_hours=6&past_hours=1
Reponse : un objet JSON par point (une liste s'il y a plusieurs points), avec
`hourly.time` (secondes Unix UTC) et une liste de valeurs par variable.
"""
import json
import math

from urllib.parse import urlencode

from .. import geo
from ..model import ProfileSample
from .net import FetchError, http_get

from ..config import OPENMETEO_API_URL as API_URL
LEVELS_HPA = (850, 700, 500, 400, 300, 250, 200, 150)  # ~FL050 a ~FL450
VARIABLES = ("temperature", "wind_speed", "wind_direction", "geopotential_height")
RING_KM = 150.0  # points demandes : l'avion + 4 points a cette distance (N, E, S, O)


def grid_points(lat, lon, radius_km=RING_KM):
    """Points a demander : la position de l'avion et 4 points autour."""
    dlat = radius_km / 111.2
    dlon = radius_km / (111.2 * max(0.2, math.cos(math.radians(lat))))
    pts = [(lat, lon), (lat + dlat, lon), (lat, lon + dlon), (lat - dlat, lon), (lat, lon - dlon)]
    return [(geo.clamp(a, -89.9, 89.9), (b + 180.0) % 360.0 - 180.0) for a, b in pts]


def build_url(points, model="best_match", base=API_URL):
    hourly = ",".join("%s_%dhPa" % (var, lvl) for lvl in LEVELS_HPA for var in VARIABLES)
    params = [
        ("latitude", ",".join("%.3f" % p[0] for p in points)),
        ("longitude", ",".join("%.3f" % p[1] for p in points)),
        ("hourly", hourly),
        ("wind_speed_unit", "kn"),
        ("timeformat", "unixtime"),
        ("forecast_hours", "6"),
        ("past_hours", "1"),
    ]
    model = (model or "").strip()
    if model and model != "best_match":
        params.append(("models", model))
    return (base or API_URL) + "?" + urlencode(params, safe=",_")


def _reason(body):
    try:
        data = json.loads(body.decode("utf-8", "replace") if isinstance(body, bytes) else body)
    except (ValueError, TypeError, AttributeError):
        return ""
    if isinstance(data, dict) and data.get("error"):
        return str(data.get("reason") or "erreur")
    return ""


def _french(reason, status=None):
    low = (reason or "").lower()
    if status == 429 or "limit exceeded" in low:
        return "limite de requêtes atteinte (quota gratuit par adresse IP)"
    return reason or ("HTTP %s" % status if status else "erreur")


def fetch(url, timeout=25.0):
    """Telecharge la reponse brute (bytes). Leve FetchError avec un message clair."""
    try:
        return http_get(url, headers={"Accept": "application/json"}, timeout=timeout)
    except FetchError as e:
        if e.status is not None:
            raise FetchError("Open-Meteo : %s" % _french(_reason(e.body), e.status), status=e.status)
        raise


class AloftColumn(object):
    """Un point : pour chaque heure, liste de (altitude_m, u, v, oat_c) triee par altitude."""

    __slots__ = ("lat", "lon", "times", "levels")

    def __init__(self, lat, lon, times, levels):
        self.lat, self.lon, self.times, self.levels = lat, lon, times, levels

    def at_time(self, t):
        """Niveaux interpoles dans le temps (bornes aux heures disponibles)."""
        times = self.times
        if t <= times[0]:
            return self.levels[0]
        if t >= times[-1]:
            return self.levels[-1]
        for i in range(len(times) - 1):
            if times[i] <= t <= times[i + 1]:
                a, b = self.levels[i], self.levels[i + 1]
                f = (t - times[i]) / float(times[i + 1] - times[i])
                if len(a) != len(b):
                    return a if f < 0.5 else b
                return [tuple(geo.lerp(x, y, f) for x, y in zip(la, lb)) for la, lb in zip(a, b)]
        return self.levels[-1]


class AloftData(object):
    """Reponse Open-Meteo decodee."""

    def __init__(self, columns, center, model=""):
        self.columns = columns
        self.center = center  # (lat, lon) de l'avion au moment de la demande
        self.model = model or "best_match"

    def __len__(self):
        return len(self.columns)

    def profile_at(self, t):
        """Profil (vent, temperature, turbulence) valable a l'instant `t` (Unix UTC)."""
        cols = []
        for c in self.columns:
            lv = c.at_time(t)
            if lv:
                cols.append((c.lat, c.lon, lv))
        return GridProfile(cols)


def shear_turbulence(levels):
    """Turbulence 0..10 par niveau, d'apres le cisaillement vertical du vent.

    Moins de 3 kt / 1000 ft : rien ; 6 kt / 1000 ft (turbulence en air clair
    moderee) : ~2."""
    turbs = [0.0] * len(levels)
    for i in range(len(levels) - 1):
        a, b = levels[i], levels[i + 1]
        dz_kft = (b[0] - a[0]) / 304.8
        if dz_kft <= 0.1:
            continue
        shear = math.hypot(b[1] - a[1], b[2] - a[2]) / dz_kft
        t = geo.clamp((shear - 3.0) * 0.6, 0.0, 4.0)
        turbs[i] = max(turbs[i], t)
        turbs[i + 1] = max(turbs[i + 1], t)
    return turbs


class GridProfile(object):
    """Vents et temperatures en altitude sur quelques points autour de l'avion.

    Meme interface que WindProfile (SimBrief) pour le moteur : sample()."""

    cruise_m = None

    def __init__(self, columns):
        # columns : [(lat, lon, [(alt_m, u, v, oat), ...])]
        self.columns = []
        for lat, lon, levels in columns:
            levels = sorted(levels, key=lambda l: l[0])
            if levels:
                self.columns.append((lat, lon, levels, shear_turbulence(levels)))

    def __len__(self):
        return len(self.columns)

    @staticmethod
    def _vertical(levels, turbs, alt_m):
        if alt_m <= levels[0][0]:
            return levels[0][1:] + (turbs[0],)
        if alt_m >= levels[-1][0]:
            return levels[-1][1:] + (turbs[-1],)
        for i in range(len(levels) - 1):
            a, b = levels[i], levels[i + 1]
            if a[0] <= alt_m <= b[0]:
                f = (alt_m - a[0]) / max(1e-6, b[0] - a[0])
                return (geo.lerp(a[1], b[1], f), geo.lerp(a[2], b[2], f), geo.lerp(a[3], b[3], f),
                        geo.lerp(turbs[i], turbs[i + 1], f))
        return levels[-1][1:] + (turbs[-1],)

    def sample(self, lat, lon, alt_m):
        """Valeurs a une position (inverse du carre de la distance entre les points)."""
        if not self.columns:
            return None
        acc = [0.0, 0.0, 0.0, 0.0]
        tot, dmin = 0.0, None
        for clat, clon, levels, turbs in self.columns:
            d = geo.distance_km(lat, lon, clat, clon)
            dmin = d if dmin is None else min(dmin, d)
            w = 1.0 / (max(d, 3.0) ** 2)
            vals = self._vertical(levels, turbs, alt_m)
            for k in range(4):
                acc[k] += w * vals[k]
            tot += w
        u, v, oat, turb = (x / tot for x in acc)
        return ProfileSample(u, v, oat, turb, dmin)


def parse(payload, center=None, model=""):
    """bytes/str JSON -> AloftData. Leve FetchError si la reponse est inutilisable."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", "replace")
    try:
        data = json.loads(payload)
    except ValueError:
        raise FetchError("Open-Meteo : réponse illisible")
    if isinstance(data, dict) and data.get("error"):
        raise FetchError("Open-Meteo : %s" % _french(str(data.get("reason") or "")))
    items = data if isinstance(data, list) else [data]
    columns = []
    for item in items:
        if not isinstance(item, dict):
            continue
        hourly = item.get("hourly") or {}
        times = hourly.get("time") or []
        lat, lon = item.get("latitude"), item.get("longitude")
        if lat is None or lon is None or not times:
            continue
        per_time = []
        for i in range(len(times)):
            levels = []
            for lvl in LEVELS_HPA:
                def val(var):
                    arr = hourly.get("%s_%dhPa" % (var, lvl))
                    if not isinstance(arr, list) or i >= len(arr):
                        return None
                    return arr[i]
                t, spd, d, z = val("temperature"), val("wind_speed"), val("wind_direction"), val("geopotential_height")
                if spd is None or d is None:
                    continue
                if z is None:
                    z = pressure_altitude_m(lvl)
                u, v = geo.wind_to_uv(float(d), float(spd))
                levels.append((float(z), u, v, None if t is None else float(t)))
            per_time.append(levels)
        # Temperature manquante a un niveau : on la deduit des voisins plus tard (None ignore)
        per_time = [[l if l[3] is not None else (l[0], l[1], l[2], _isa_temp(l[0])) for l in lv]
                    for lv in per_time]
        if any(per_time):
            columns.append(AloftColumn(float(lat), float(lon), [int(t) for t in times], per_time))
    if not columns:
        raise FetchError("Open-Meteo : aucune donnée en altitude dans la réponse")
    return AloftData(columns, center or (columns[0].lat, columns[0].lon), model)


def pressure_altitude_m(hpa):
    """Altitude-pression standard (atmosphere type) d'un niveau, en metres."""
    if hpa >= 226.32:
        return 44330.8 * (1.0 - (hpa / 1013.25) ** 0.190263)
    return 11000.0 + 6341.6 * math.log(226.32 / hpa)


def _isa_temp(alt_m):
    return 15.0 - geo.ISA_LAPSE_C_PER_M * min(max(alt_m, 0.0), geo.TROPOPAUSE_M)


def load(lat, lon, model="best_match", base=API_URL, timeout=25.0):
    """Telecharge et decode les vents en altitude autour d'une position."""
    url = build_url(grid_points(lat, lon), model, base)
    return parse(fetch(url, timeout=timeout), center=(lat, lon), model=model)
