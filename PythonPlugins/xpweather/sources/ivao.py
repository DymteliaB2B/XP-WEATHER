# -*- coding: utf-8 -*-
"""Source IVAO : METAR du reseau IVAO.

API v2 publique : GET https://api.ivao.aero/v2/airports/all/metar, sans cle,
JSON [{"airportIcao": ..., "metar": ..., "updatedAt": ...}] (environ 5000
stations, ~130 Ko compresse). Une cle API optionnelle est envoyee dans
l'en-tete `apiKey`. Le texte brut (un METAR par ligne) est aussi accepte,
pour une URL personnalisee.
"""
import json

from ..config import IVAO_API_URL
from ..metar import parse_metar
from ..model import Station, WeatherData
from .net import FetchError, http_get


def fetch_feed(url, api_key="", timeout=30.0):
    """Telecharge la liste brute des METAR (bytes)."""
    url = url or IVAO_API_URL
    headers = {"Accept": "application/json"}
    if api_key:
        try:
            return http_get(url, headers=dict(headers, apiKey=api_key), timeout=timeout)
        except FetchError as e:
            if e.status not in (401, 403):
                raise
            # Cle refusee : les METAR sont publics, on reessaie sans cle.
    return http_get(url, headers=headers, timeout=timeout)


def parse_feed(payload):
    """bytes/str -> {ICAO: Metar}. Accepte le texte brut ou le JSON de l'API v2."""
    if isinstance(payload, bytes):
        text = payload.decode("utf-8", "replace")
    else:
        text = payload or ""
    stripped = text.lstrip()
    lines = []
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for key in ("items", "data", "metars"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("metar"):
                    lines.append(str(item["metar"]))
                elif isinstance(item, str):
                    lines.append(item)
    if not lines:
        lines = text.splitlines()

    result = {}
    for line in lines:
        line = line.strip()
        if len(line) < 10:
            continue
        m = parse_metar(line)
        if m is None or m.day is None:
            continue
        prev = result.get(m.station)
        if prev is None or (m.day, m.hour, m.minute) >= (prev.day, prev.hour, prev.minute):
            result[m.station] = m
    return result


def build_data(metars, airports, label="IVAO"):
    """Associe chaque METAR a la position de son aeroport (base de navigation X-Plane)."""
    stations = []
    for icao, m in metars.items():
        pos = airports.get(icao)
        if pos is None:
            continue
        lat, lon, elev_m = pos
        stations.append(Station(icao, lat, lon, elev_m, m))
    return WeatherData("ivao", stations, label="%s : %d METAR" % (label, len(stations)))


def load(url, api_key, airports, timeout=30.0):
    """Telechargement + decodage complet (execute dans le thread d'arriere-plan)."""
    payload = fetch_feed(url, api_key=api_key, timeout=timeout)
    metars = parse_feed(payload)
    if not metars:
        raise FetchError("IVAO : aucun METAR lisible dans la reponse du serveur")
    data = build_data(metars, airports)
    if not data.stations:
        raise FetchError("IVAO : %d METAR recus mais aucun aeroport correspondant" % len(metars))
    return data
