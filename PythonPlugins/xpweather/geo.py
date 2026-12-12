# -*- coding: utf-8 -*-
"""Petits outils geographiques et vectoriels."""
import math

EARTH_RADIUS_KM = 6371.0
FT_TO_M = 0.3048
HPA_PER_INHG = 33.8639
ISA_LAPSE_C_PER_M = 0.0065
TROPOPAUSE_M = 11000.0


def clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def lerp(a, b, t):
    return a + (b - a) * t


def distance_km(lat1, lon1, lat2, lon2):
    """Distance orthodromique (haversine) en km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def local_xy_km(lat0, lon0, lat, lon):
    """Projection equirectangulaire locale (km) centree sur (lat0, lon0)."""
    dlon = (lon - lon0 + 540.0) % 360.0 - 180.0
    x = math.radians(dlon) * EARTH_RADIUS_KM * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * EARTH_RADIUS_KM
    return x, y


def point_segment(px, py, ax, ay, bx, by):
    """Distance d'un point a un segment, et position t (0..1) du projete."""
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - ax, py - ay), 0.0
    t = clamp(((px - ax) * dx + (py - ay) * dy) / l2, 0.0, 1.0)
    qx, qy = ax + t * dx, ay + t * dy
    return math.hypot(px - qx, py - qy), t


def wind_to_uv(direction_deg, speed_kt):
    """Vent meteo (d'ou il vient) -> composantes (u vers l'est, v vers le nord)."""
    r = math.radians(direction_deg)
    return -speed_kt * math.sin(r), -speed_kt * math.cos(r)


def uv_to_wind(u, v):
    """Composantes -> (direction d'ou vient le vent en degres, vitesse kt)."""
    speed = math.hypot(u, v)
    if speed < 1e-6:
        return 0.0, 0.0
    direction = math.degrees(math.atan2(-u, -v)) % 360.0
    return direction, speed


def sealevel_temp_from(temp_c, elevation_m):
    """Ramene une temperature mesuree a une altitude vers le niveau de la mer (gradient ISA)."""
    return temp_c + ISA_LAPSE_C_PER_M * min(max(elevation_m, 0.0), TROPOPAUSE_M)


def hpa_to_inhg(hpa):
    return hpa / HPA_PER_INHG
