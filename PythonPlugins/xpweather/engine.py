# -*- coding: utf-8 -*-
"""Moteur meteo : calcule la meteo cible a la position de l'avion et la lisse.

Ce module ne depend pas de X-Plane : il est entierement testable hors simulateur.
"""
import math

from . import geo
from .clouds import CloudScheduler, station_layers
from .model import idw_weights
from .smoothing import LogSmoother, Smoother, VectorSmoother

DEFAULT_QNH = 1013.25
DEFAULT_TEMP_SL = 15.0
DEFAULT_SPREAD = 5.0
# Couches de vent fixes, comme dans la fenetre meteo de X-Plane : X-Plane
# interpole lui-meme le vent entre elles selon l'altitude de l'avion, le plugin
# n'a rien a reecrire pendant une montee ou une descente.
WIND_LAYER1_M = 3000.0  # ~FL100
WIND_LAYER2_M = 9500.0  # ~FL310, ou le niveau de croisiere de l'OFP


class AircraftState(object):
    __slots__ = ("lat", "lon", "alt_m", "agl_m", "on_ground", "paused")

    def __init__(self, lat, lon, alt_m, agl_m, on_ground=False, paused=False):
        self.lat = lat
        self.lon = lon
        self.alt_m = alt_m
        self.agl_m = agl_m
        self.on_ground = on_ground
        self.paused = paused

    @property
    def ground_elev_m(self):
        return self.alt_m - self.agl_m


class Output(object):
    """Valeurs a ecrire dans X-Plane pour cette mise a jour."""

    def __init__(self):
        self.qnh_hpa = DEFAULT_QNH
        self.temp_sl_c = DEFAULT_TEMP_SL
        self.dew_sl_c = DEFAULT_TEMP_SL - DEFAULT_SPREAD
        self.visibility_m = 10000.0
        self.rain = 0.0
        self.thunder = 0.0
        self.turbulence_pct = 0.0
        self.wind_alt_m = [0.0, 0.0, 0.0]
        self.wind_dir = [0.0, 0.0, 0.0]
        self.wind_kt = [0.0, 0.0, 0.0]
        self.shear_dir = [0.0, 0.0, 0.0]
        self.shear_kt = [0.0, 0.0, 0.0]
        self.turbulence = [0.0, 0.0, 0.0]
        self.runway_friction = None  # None = ne pas ecrire
        self.clouds = None  # liste de XPCloud a appliquer maintenant, sinon None
        self.info = {}

    @property
    def qnh_inhg(self):
        return geo.hpa_to_inhg(self.qnh_hpa)


def synthetic_wind_aloft(u_s, v_s, height_m):
    """Profil de vent "type" quand aucune donnee d'altitude n'est disponible.

    Le vent tourne a droite et forcit avec l'altitude.
    """
    d, s = geo.uv_to_wind(u_s, v_s)
    if s < 2.0:
        d = 270.0
    h = max(0.0, height_m)
    veer = min(30.0, h / 1000.0 * 25.0)
    spd = s * (1.0 + 0.5 * min(h, 1000.0) / 1000.0) + max(0.0, h - 1000.0) / 1000.0 * 3.0
    return geo.wind_to_uv((d + veer) % 360.0, min(spd, 80.0))


def profile_weight(dist_km):
    """Poids d'un profil d'altitude selon la distance : entier a moins de 150 km, nul au-dela de 300 km."""
    return geo.clamp(1.0 - (dist_km - 150.0) / 150.0, 0.0, 1.0)


def interp_layers(layers, alt_m):
    """Valeurs des couches de vent X-Plane a une altitude (interpolation lineaire).

    `layers` : liste de (altitude_m, direction, vitesse_kt, turbulence,
    rafale_kt, variation_deg). Retourne (u, v, turbulence, rafale, variation).
    """
    pts = sorted(layers, key=lambda l: l[0])
    vals = [(l[0],) + geo.wind_to_uv(l[1], l[2]) + tuple(l[3:6]) for l in pts]
    if alt_m <= vals[0][0]:
        return vals[0][1:]
    if alt_m >= vals[-1][0]:
        return vals[-1][1:]
    for a, b in zip(vals, vals[1:]):
        if a[0] <= alt_m <= b[0]:
            span = b[0] - a[0]
            t = (alt_m - a[0]) / span if span > 1e-6 else 0.0
            return tuple(x + (y - x) * t for x, y in zip(a[1:], b[1:]))
    return vals[-1][1:]


class WeatherEngine(object):
    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda msg: None)
        self.data = None
        self.extra_profile = None  # vents SimBrief utilises en mode IVAO
        self.aloft = None  # vents/temperatures en altitude Open-Meteo (prioritaires)
        self.cruise_detected_m = None  # palier le plus haut tenu pendant ce vol
        self._level = None  # (altitude, instant) debut du palier en cours
        self.scheduler = CloudScheduler()
        # Application immediate (nouveau vol, teleportation)
        self._snap_pending = False
        # Prise de controle : immediate au sol, progressive en vol
        self._takeover_pending = True
        self._last_pos = None
        self._cand = None
        self._cand_key = None
        self._cloud_station = None
        self._layers_cache = None
        self.cloud_station = None
        self.last_output = None
        self._make_smoothers()

    # ------------------------------------------------------------------
    # Configuration / donnees
    # ------------------------------------------------------------------
    def _make_smoothers(self):
        cfg = self.cfg
        k = cfg.smoothness
        self.s_qnh = Smoother(120.0 * k, cfg.qnh_rate_hpa_s / k)
        self.s_temp = Smoother(120.0 * k, cfg.temp_rate_c_s / k)
        self.s_spread = Smoother(120.0 * k, cfg.temp_rate_c_s / k)
        self.s_vis = LogSmoother(cfg.visibility_tau_s * k, 0.02 / k)
        self.s_rain = Smoother(cfg.precip_tau_s * k, 0.02 / k)
        self.s_thunder = Smoother(cfg.precip_tau_s * 1.5 * k, 0.01 / k)
        self.s_turbpct = Smoother(30.0 * k, 0.05 / k)
        self.s_wind = [VectorSmoother(30.0 * k, cfg.wind_rate_kt_s / k) for _ in range(3)]
        self.s_gust = Smoother(30.0 * k, 0.5 / k)
        self.s_var = Smoother(30.0 * k, 2.0 / k)
        self.s_turb = [Smoother(20.0 * k, 0.3 / k) for _ in range(3)]
        self.s_l0 = Smoother(60.0 * k, 5.0)

    def reconfigure(self, cfg):
        """Nouvelle configuration : on garde les valeurs courantes, on change les reglages."""
        old = self._state_values()
        self.cfg = cfg
        self._make_smoothers()
        self._restore_values(old)

    def _state_values(self):
        return {
            "qnh": self.s_qnh.value, "temp": self.s_temp.value, "spread": self.s_spread.value,
            "vis": self.s_vis.value, "rain": self.s_rain.value, "thunder": self.s_thunder.value,
            "turbpct": self.s_turbpct.value, "gust": self.s_gust.value, "var": self.s_var.value,
            "l0": self.s_l0.value,
            "wind": [(s.u, s.v) for s in self.s_wind], "turb": [s.value for s in self.s_turb],
        }

    def _restore_values(self, v):
        self.s_qnh.value, self.s_temp.value, self.s_spread.value = v["qnh"], v["temp"], v["spread"]
        self.s_vis.value, self.s_rain.value, self.s_thunder.value = v["vis"], v["rain"], v["thunder"]
        self.s_turbpct.value, self.s_gust.value, self.s_var.value = v["turbpct"], v["gust"], v["var"]
        self.s_l0.value = v["l0"]
        for s, (u, vv) in zip(self.s_wind, v["wind"]):
            s.u, s.v = u, vv
        for s, val in zip(self.s_turb, v["turb"]):
            s.value = val

    def set_data(self, data, force_clouds=False):
        """Nouveau jeu de donnees. Les valeurs courantes rejoignent les nouvelles cibles en douceur."""
        first = self.data is None
        self.data = data
        self._cand = None
        self._cand_key = None
        if force_clouds:
            self.scheduler.force_next = True
        if first:
            self._takeover_pending = True

    def request_snap(self):
        """Application immediate (nouveau vol, teleportation...)."""
        self._snap_pending = True

    def request_takeover(self):
        """Le plugin (re)prend la main sur la meteo.

        Au sol, la meteo est appliquee immediatement. En vol, on part de la
        meteo que X-Plane applique a cet instant (passee a update() via
        `current`) et on rejoint la cible en douceur : aucun saut de vent ou
        de pression ne vient destabiliser l'avion.
        """
        self._takeover_pending = True

    @property
    def takeover_pending(self):
        return self._takeover_pending and not self._snap_pending

    @property
    def ready(self):
        return self.data is not None and bool(self.data.stations)

    # ------------------------------------------------------------------
    # Mise a jour
    # ------------------------------------------------------------------
    def update(self, st, dt, now, current=None):
        """`current` : meteo lue dans X-Plane (voir XPBridge.read_weather), utile
        seulement pour une prise de controle en vol."""
        if not self.ready:
            return None
        snap = self._snap_pending
        seed = None
        takeover = self._takeover_pending and not snap
        if takeover:
            if st.on_ground or not current:
                snap = True
            else:
                seed = current
                self.log("Prise de controle en vol : depart de la meteo actuelle de X-Plane, transition douce")
        if self._last_pos is not None and not snap and not takeover:
            moved = geo.distance_km(self._last_pos[0], self._last_pos[1], st.lat, st.lon)
            if moved > 20.0 + 1.0 * max(dt, 0.0):
                self.log("Deplacement de %.0f km detecte : application immediate de la meteo" % moved)
                snap = True
        self._last_pos = (st.lat, st.lon)
        self._track_cruise(st, now)

        out = Output()
        neigh, radius = self._neighbours(st, now)
        station = self._pick_cloud_station(st)
        layers = self._layers_for(station)
        self._compute(st, dt, snap, out, neigh, radius, station, layers, seed)
        out.clouds = self._clouds(st, now, snap or takeover, out, station, layers)
        self._snap_pending = False
        self._takeover_pending = False
        self.last_output = out
        return out

    def _track_cruise(self, st, now, hold_s=60.0, tol_m=60.0):
        """Palier de croisiere : plus haute altitude tenue (a +-60 m) pendant une minute."""
        if st.on_ground:
            self.cruise_detected_m, self._level = None, None
            return
        lv = self._level
        if lv is None or abs(st.alt_m - lv[0]) > tol_m:
            self._level = (st.alt_m, now)
            return
        if now - lv[1] >= hold_s and lv[0] > WIND_LAYER1_M + 900.0:
            if self.cruise_detected_m is None or lv[0] > self.cruise_detected_m + 150.0:
                self.cruise_detected_m = lv[0]
                self.log("Palier de croisiere detecte : %.0f ft" % (lv[0] / geo.FT_TO_M))

    def _neighbours(self, st, now):
        data = self.data
        radius = self.cfg.ivao_radius_km if data.source == "ivao" else None
        if len(data.stations) <= 12:
            return data.nearest(st.lat, st.lon, k=8, radius_km=radius), radius
        key = self._cand_key
        if (self._cand is None or key is None or now - key[2] > 30.0
                or geo.distance_km(key[0], key[1], st.lat, st.lon) > 10.0):
            cand_radius = None if radius is None else radius * 1.3 + 20.0
            self._cand = [s for _, s in data.nearest(st.lat, st.lon, k=24, radius_km=cand_radius)]
            self._cand_key = (st.lat, st.lon, now)
        res = sorted(((geo.distance_km(st.lat, st.lon, s.lat, s.lon), s) for s in self._cand),
                     key=lambda x: x[0])
        if radius is not None:
            inside = [r for r in res if r[0] <= radius]
            res = inside[:8] if inside else res[:3]
        else:
            res = res[:8]
        return res, radius

    def _layers_for(self, station):
        if station is None:
            return []
        cached = self._layers_cache
        if cached is not None and cached[0] is station:
            return cached[1]
        layers = station_layers(station)
        self._layers_cache = (station, layers)
        return layers

    def _compute(self, st, dt, snap, out, neigh, radius, cloud_station, layers, seed=None):
        cfg = self.cfg
        weights = idw_weights(neigh, radius)
        pairs = list(zip(weights, [s for _, s in neigh]))

        def blend(attr, default):
            tot, acc = 0.0, 0.0
            for w, s in pairs:
                val = getattr(s, attr)
                if val is not None:
                    tot += w
                    acc += w * val
            return acc / tot if tot > 0 else default

        qnh_t = blend("qnh_hpa", DEFAULT_QNH)
        t_sl_surface = blend("temp_sl_c", DEFAULT_TEMP_SL)
        spread_t = blend("spread_c", DEFAULT_SPREAD)
        rain_t = blend("rain", 0.0)
        # Pas de pluie au-dessus des nuages
        if layers:
            top_msl = max(l.tops_m for l in layers)
        elif cloud_station is not None:
            top_msl = cloud_station.elev_m + 3000.0
        else:
            top_msl = st.ground_elev_m + 3000.0
        rain_t *= geo.clamp(1.0 - (st.alt_m - top_msl) / 1000.0, 0.0, 1.0)
        thunder_t = blend("thunder", 0.0)
        gust_t = blend("gust_excess_kt", 0.0)
        var_t = blend("wind_var_half", 0.0)
        elev_t = blend("elev_m", st.ground_elev_m)

        max_vis = cfg.max_visibility_m
        ln_vis, tot = 0.0, 0.0
        for w, s in pairs:
            vis = max_vis if s.unlimited_visibility else max(50.0, min(max_vis, s.visibility_m))
            ln_vis += w * math.log(vis)
            tot += w
        ln_vis = ln_vis / tot if tot > 0 else math.log(max_vis)

        # Vent de surface (vectoriel)
        cur0 = self.s_wind[0]
        fallback_dir = geo.uv_to_wind(cur0.u, cur0.v)[0] if cur0.u is not None else 270.0
        su, sv, tot, turb_surf = 0.0, 0.0, 0.0, 0.0
        for w, s in pairs:
            if s.wind_speed_kt is None:
                continue
            d = s.wind_dir if s.wind_dir is not None else fallback_dir
            u, v = geo.wind_to_uv(d, s.wind_speed_kt)
            su += w * u
            sv += w * v
            tot += w
            turb_surf += w * (s.gust_excess_kt / 3.0 + max(0.0, s.wind_speed_kt - 15.0) / 8.0)
        if tot > 0:
            su, sv, turb_surf = su / tot, sv / tot, turb_surf / tot
        tfac = cfg.turbulence_factor
        turb_surf = geo.clamp((turb_surf + thunder_t * 3.0) * tfac, 0.0, 10.0)

        # Profils d'altitude, du moins au plus prioritaire : OFP SimBrief, Open-Meteo
        ofp = self.data.profile
        if ofp is None and self.data.source == "ivao" and cfg.simbrief_winds_in_ivao:
            ofp = self.extra_profile
        profs = [p for p in (ofp, self.aloft) if p is not None and len(p)]

        # Couches de vent fixes : 0 = surface, 1 = ~FL100, 2 = croisiere (OFP, ou
        # FL310 par defaut ; releve si l'avion se stabilise plus haut)
        l0 = self.s_l0.snap(elev_t + 150.0) if (snap or self.s_l0.value is None) else self.s_l0.update(elev_t + 150.0, dt)
        h = st.alt_m
        cruise_m = getattr(ofp, "cruise_m", None) if ofp is not None else None
        ref_alt = max(cruise_m or WIND_LAYER2_M, self.cruise_detected_m or 0.0)
        l1 = max(l0 + 600.0, WIND_LAYER1_M)
        l2 = max(l1 + 900.0, ref_alt)
        alts = [l0, l1, l2]

        winds = [(su, sv)]
        turbs = [turb_surf]
        for alt in (l1, l2):
            u, v = synthetic_wind_aloft(su, sv, alt - elev_t)
            turb = 0.0
            for prof in profs:
                smp = prof.sample(st.lat, st.lon, alt)
                if smp is not None:
                    wp = profile_weight(smp.dist_km)
                    u, v = geo.lerp(u, smp.u, wp), geo.lerp(v, smp.v, wp)
                    turb = geo.lerp(turb, smp.turb, wp)
            if alt < 8000.0:
                turb += thunder_t * 2.0
            winds.append((u, v))
            turbs.append(geo.clamp(turb * tfac, 0.0, 10.0))

        # Temperature en altitude : celle du profil au niveau de croisiere. X-Plane
        # en deduit lui-meme les temperatures intermediaires (gradient standard),
        # donc rien a reecrire pendant la montee une fois au-dessus de la couche
        # de transition.
        prof_weight, oat_here = 0.0, None
        if cfg.temperature_aloft:
            for prof in profs:
                smp = prof.sample(st.lat, st.lon, l2)
                if smp is None or smp.oat is None:
                    continue
                wp = profile_weight(smp.dist_km)
                if wp <= 0.0:
                    continue
                oat_here = smp.oat if oat_here is None else geo.lerp(oat_here, smp.oat, wp)
                prof_weight += (1.0 - prof_weight) * wp
        ref_alt = l2

        # Temperature : METAR pres du sol, OFP en altitude
        t_sl_t = t_sl_surface
        if oat_here is not None and prof_weight > 0:
            t_sl_aloft = oat_here + geo.ISA_LAPSE_C_PER_M * min(max(ref_alt, 0.0), geo.TROPOPAUSE_M)
            a = geo.clamp((st.agl_m - 900.0) / 1800.0, 0.0, 1.0) * prof_weight
            t_sl_t = geo.lerp(t_sl_surface, t_sl_aloft, a)

        # La brume se dissipe en altitude
        if cfg.visibility_aloft:
            a = geo.clamp((st.agl_m - 1500.0) / 3000.0, 0.0, 1.0)
            ln_vis = geo.lerp(ln_vis, math.log(max_vis), a)
        vis_t = math.exp(ln_vis)
        turbpct_t = geo.clamp(turb_surf / 10.0, 0.0, 1.0)

        # --- lissage ---
        if seed is not None:
            self._seed(seed, alts, h)
        if snap:
            out.qnh_hpa = self.s_qnh.snap(qnh_t)
            out.temp_sl_c = self.s_temp.snap(t_sl_t)
            spread = self.s_spread.snap(spread_t)
            out.visibility_m = self.s_vis.snap(vis_t)
            out.rain = self.s_rain.snap(rain_t)
            out.thunder = self.s_thunder.snap(thunder_t)
            out.turbulence_pct = self.s_turbpct.snap(turbpct_t)
            gust = self.s_gust.snap(gust_t)
            var = self.s_var.snap(var_t)
            sm_winds = [self.s_wind[i].snap(*winds[i]) for i in range(3)]
            sm_turbs = [self.s_turb[i].snap(turbs[i]) for i in range(3)]
        else:
            out.qnh_hpa = self.s_qnh.update(qnh_t, dt)
            out.temp_sl_c = self.s_temp.update(t_sl_t, dt)
            spread = self.s_spread.update(spread_t, dt)
            out.visibility_m = self.s_vis.update(vis_t, dt)
            out.rain = self.s_rain.update(rain_t, dt)
            out.thunder = self.s_thunder.update(thunder_t, dt)
            out.turbulence_pct = self.s_turbpct.update(turbpct_t, dt)
            gust = self.s_gust.update(gust_t, dt)
            var = self.s_var.update(var_t, dt)
            sm_winds = [self.s_wind[i].update(winds[i][0], winds[i][1], dt) for i in range(3)]
            sm_turbs = [self.s_turb[i].update(turbs[i], dt) for i in range(3)]

        out.dew_sl_c = out.temp_sl_c - max(0.0, spread)
        out.wind_alt_m = alts
        for i in range(3):
            d, s = geo.uv_to_wind(sm_winds[i][0], sm_winds[i][1])
            out.wind_dir[i] = d
            out.wind_kt[i] = s
            out.turbulence[i] = geo.clamp(sm_turbs[i], 0.0, 10.0)
        out.shear_kt[0] = max(0.0, gust)
        out.shear_dir[0] = geo.clamp(var, 0.0, 180.0)

        # Etat de piste
        if cfg.runway_wetness:
            near = neigh[0] if neigh else None
            if near is not None and near[0] <= 20.0:
                out.runway_friction = near[1].runway_friction()
            else:
                out.runway_friction = 2 if rain_t >= 0.7 else (1 if rain_t > 0.05 else 0)

        out.info = {
            "nearest": neigh[0][1].icao if neigh else "",
            "nearest_km": neigh[0][0] if neigh else 0.0,
            "profile_weight": prof_weight,
            "targets": {"qnh": qnh_t, "temp_sl": t_sl_t, "vis": vis_t, "rain": rain_t,
                        "thunder": thunder_t, "wind_surface": geo.uv_to_wind(su, sv),
                        "winds": winds, "turbs": turbs},
        }

    def _seed(self, cur, alts, alt_m):
        """Part de la meteo actuelle de X-Plane (prise de controle en vol).

        Le vent et la turbulence de X-Plane sont interpoles aux altitudes de
        nos couches, puis les deux couches qui encadrent l'avion sont
        corrigees pour que le vent a son altitude exacte soit inchange.
        """
        def put(sm, key):
            val = cur.get(key)
            if val is not None:
                sm.value = float(val)

        put(self.s_qnh, "qnh_hpa")
        put(self.s_temp, "temp_sl_c")
        if cur.get("temp_sl_c") is not None and cur.get("dew_sl_c") is not None:
            self.s_spread.value = max(0.0, cur["temp_sl_c"] - cur["dew_sl_c"])
        if cur.get("visibility_m"):
            self.s_vis.value = math.log(max(1.0, cur["visibility_m"]))
        put(self.s_rain, "rain")
        put(self.s_thunder, "thunder")
        put(self.s_turbpct, "turbulence_pct")
        xl = cur.get("wind_layers")
        if xl:
            for i, alt in enumerate(alts):
                u, v, turb, gust, var = interp_layers(xl, alt)
                self.s_wind[i].u, self.s_wind[i].v = u, v
                self.s_turb[i].value = turb
                if i == 0:
                    self.s_gust.value, self.s_var.value = gust, var
            # Correction : vent a l'altitude de l'avion identique a celui de X-Plane
            mine = [(a, ) + geo.uv_to_wind(sm.u, sm.v) + (0.0, 0.0, 0.0) for a, sm in zip(alts, self.s_wind)]
            mu, mv = interp_layers(mine, alt_m)[:2]
            xu, xv = interp_layers(xl, alt_m)[:2]
            du, dv = xu - mu, xv - mv
            if alt_m <= alts[0]:
                idx = [0]
            elif alt_m >= alts[-1]:
                idx = [len(alts) - 1]
            else:
                k = 0 if alt_m < alts[1] else 1
                idx = [k, k + 1]
            for i in idx:
                self.s_wind[i].u += du
                self.s_wind[i].v += dv

    # ------------------------------------------------------------------
    # Nuages
    # ------------------------------------------------------------------
    def _pick_cloud_station(self, st):
        data = self.data
        best_d, best = None, None
        cur_d, cur = None, None
        cur_icao = self._cloud_station
        cand = data.stations if len(data.stations) <= 12 else (self._cand or data.stations)
        for s in cand:
            d = geo.distance_km(st.lat, st.lon, s.lat, s.lon)
            if best_d is None or d < best_d:
                best_d, best = d, s
            if s.icao == cur_icao:
                cur_d, cur = d, s
        if best is None:
            return None
        if cur is not None and cur_d <= best_d * 1.15 + 2.0:
            return cur
        return best

    def _clouds(self, st, now, snap, out, station, target):
        if station is None:
            return None
        if station.icao != self._cloud_station:
            if self._cloud_station is not None:
                self.log("Nuages : station de reference %s -> %s" % (self._cloud_station, station.icao))
            self._cloud_station = station.icao
        self.cloud_station = station
        if snap:
            self.scheduler.applied = None
        cfg = self.cfg
        if self.scheduler.decide(target, now, st.on_ground, st.agl_m,
                                 cfg.cloud_interval_s, cfg.cloud_freeze_agl_m):
            self.scheduler.committed(target, now)
            out.info["clouds_committed"] = True
            return target
        out.info["clouds_waiting"] = self.scheduler.waiting_reason
        return None
