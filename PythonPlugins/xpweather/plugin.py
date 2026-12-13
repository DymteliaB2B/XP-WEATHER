# -*- coding: utf-8 -*-
"""Orchestration du plugin : menus, boucle de vol, telechargements, ecriture de la meteo."""
import logging
import os
import time
import traceback

from . import geo
from .airports import AirportDB
from .config import INI_NAME, Config
from .engine import WeatherEngine, interp_layers
from .sources import ivao, openmeteo, simbrief
from .worker import Worker
from .xpbridge import XPBridge

VERSION = "1.0.0"
LOG_NAME = "XPWeather.log"

MSG_PLANE_LOADED = 102
MSG_AIRPORT_LOADED = 103

# Identifiants des elements de menu
M_ACTIVE, M_SIMBRIEF, M_IVAO, M_RELOAD, M_CONFIG, M_STATUS, M_DETAIL, M_CLOUDS = range(1, 9)

# Sous-menu "Diagnostic nuages" : chaque element reecrit a l'identique une
# categorie de valeurs meteo, pour trouver celles qui font clignoter les nuages.
# Open-Meteo : nouvelle demande quand l'avion s'est eloigne de cette distance
# du point de la derniere demande ; profil recalcule a l'heure actuelle toutes
# les OM_SNAPSHOT_S secondes (previsions horaires).
OM_REFRESH_KM = 100.0
OM_SNAPSHOT_S = 300.0

# Noms des groupes d'ecriture dans la ligne "Etat" du journal
GROUP_NAMES = {"qnh": "qnh", "temp": "temp", "vis": "visi", "rain": "pluie",
               "thunder": "orages", "turbpct": "turb", "layers": "vent"}

DIAG_ITEMS = [
    (101, "Réécrire : pression (QNH)", "qnh"),
    (102, "Réécrire : température / rosée", "temp"),
    (103, "Réécrire : visibilité", "vis"),
    (104, "Réécrire : pluie", "rain"),
    (105, "Réécrire : orages", "thunder"),
    (106, "Réécrire : turbulence (globale)", "turbpct"),
    (107, "Réécrire : altitudes des couches de vent", "wind_alt"),
    (108, "Réécrire : vent (direction / vitesse)", "wind"),
    (109, "Réécrire : rafales", "shear"),
    (110, "Réécrire : turbulence (couches)", "turb"),
    (111, "Réécrire : nuages", "clouds"),
    (112, "Commande X-Plane : Regenerate weather", "regen"),
]
DIAG_BY_REF = dict((ref, (label, group)) for ref, label, group in DIAG_ITEMS)


def _load_simbrief(user):
    return simbrief.parse_ofp(simbrief.fetch_ofp(user))


def _make_logger(path):
    logger = logging.getLogger("xpweather")
    logger.setLevel(logging.INFO)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    try:
        handler = logging.FileHandler(path, mode="w", encoding="utf-8")
    except (IOError, OSError):
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


class XPWeatherPlugin(object):
    def __init__(self, xp, base_dir):
        self.xp = xp
        self.base_dir = base_dir
        self.clock = time.time  # remplacable dans les tests
        self.logger = _make_logger(os.path.join(base_dir, LOG_NAME))
        self.log("XP-Weather %s : demarrage" % VERSION)
        self.cfg = Config(os.path.join(base_dir, INI_NAME))
        for err in self.cfg.errors:
            self.log("Configuration : %s" % err)
        self.bridge = XPBridge(xp, self.log)
        self.engine = WeatherEngine(self.cfg, self.log)
        self.worker = None
        self.menu = None
        self.items = {}
        self.plugin_enabled = False
        self.active = self.cfg.enabled
        self.status = "En attente"
        self.status_error = False
        self.airdb = AirportDB()
        self._nav_iter = None
        self._ivao_next = 0.0
        self._simbrief_data = None
        self._base_status = None  # "IVAO n METAR (maj hh:mm)" ou "SimBrief LFPG-LFMN..."
        self._route_note = ""  # avion loin de la route de l'OFP (mode SimBrief)
        self._winds_note = ""  # vents SimBrief en mode IVAO : etat a afficher
        self._om_note = ""  # Open-Meteo : etat a afficher
        self._om_data = None  # derniere reponse Open-Meteo (openmeteo.AloftData)
        self._om_next = 0.0  # prochaine mise a jour prevue
        self._om_retry_at = 0.0  # pas de nouvelle demande avant
        self._om_snap_at = 0.0  # prochain recalcul du profil a l'heure actuelle
        self.wallclock = time.time  # heure reelle (previsions Open-Meteo)
        self._force_clouds = False
        self.original_use_real = None
        self._owning = False
        self._last_time = None
        self._last_menu_update = 0.0
        self._menu_cache = {}
        self._verify_at = 0.0
        self._state_log_at = 0.0
        self._state_writes = 0
        self._state_group_writes = {}
        self._verify_wx_at = 0.0
        self._external_logged = -1e9
        self._external_lines = 0
        self._ext_count = {}
        self._ext_tolerated = set()
        self._observed_clouds = None
        self._last_rewrite = 0.0
        self._errors = 0
        self._loop_registered = False

    # ------------------------------------------------------------------
    # Journal
    # ------------------------------------------------------------------
    def log(self, msg):
        try:
            self.logger.info(msg)
        except Exception:
            pass

    def set_status(self, text, error=False):
        changed = text != self.status or error != self.status_error
        if changed:
            self.log(("ERREUR : " if error else "Statut : ") + text)
        self.status = text
        self.status_error = error
        if changed:
            self._refresh_menu()

    # ------------------------------------------------------------------
    # Cycle de vie XPPython3
    # ------------------------------------------------------------------
    def start(self):
        problems = self.bridge.init_datarefs()
        for p in problems:
            self.log("Dataref %s" % p)
        if problems:
            self.log("Attention : %d dataref(s) manquant(s) ou non modifiable(s)" % len(problems))
        self._build_menu()

    def stop(self):
        self.disable()
        self.bridge.destroy_menus()
        self.menu = None
        self.log("Arret")
        for h in list(self.logger.handlers):
            try:
                h.flush()
            except Exception:
                pass

    def enable(self):
        self.plugin_enabled = True
        if self.worker is None:
            self.worker = Worker(self.log)
        if not self._loop_registered:
            self.bridge.register_loop(self.flight_loop, 1.0)
            self._loop_registered = True
        if self.active:
            self._start_source(force_clouds=True)
        else:
            self.set_status("Désactivé (X-Plane garde sa météo)")
        self._refresh_menu(force=True)

    def disable(self):
        self.plugin_enabled = False
        self._release_weather()
        if self._loop_registered:
            self.bridge.unregister_loop(self.flight_loop)
            self._loop_registered = False
        if self.worker is not None:
            self.worker.stop()
            self.worker = None

    def on_message(self, msg, param=None):
        if msg == MSG_AIRPORT_LOADED or (msg == MSG_PLANE_LOADED and not param):
            self.log("Nouveau vol / nouvel aeroport : la meteo sera reappliquee immediatement")
            self.engine.request_snap()
            self.bridge.forget_written()

    # ------------------------------------------------------------------
    # Menus
    # ------------------------------------------------------------------
    def _build_menu(self):
        try:
            self._build_menu_items()
        except Exception:
            self.log("Creation du menu impossible :\n" + traceback.format_exc())
            self.menu = None

    def _build_menu_items(self):
        b = self.bridge
        m = b.create_menu("XP-Weather", self.menu_handler)
        self.items[M_ACTIVE] = b.add_item(m, "Piloter la météo (actif)", M_ACTIVE)
        b.add_separator(m)
        self.items[M_SIMBRIEF] = b.add_item(m, "Source : SimBrief (OFP)", M_SIMBRIEF)
        self.items[M_IVAO] = b.add_item(m, "Source : IVAO (METAR réseau)", M_IVAO)
        b.add_separator(m)
        self.items[M_RELOAD] = b.add_item(m, "Recharger la météo maintenant", M_RELOAD)
        self.items[M_CONFIG] = b.add_item(m, "Recharger la configuration (XPWeather.ini)", M_CONFIG)
        b.add_separator(m)
        self.items[M_STATUS] = b.add_item(m, "Statut : -", M_STATUS)
        self.items[M_DETAIL] = b.add_item(m, "-", M_DETAIL)
        self.items[M_CLOUDS] = b.add_item(m, "-", M_CLOUDS)
        b.add_separator(m)
        diag = b.create_submenu(m, "Diagnostic nuages", self.menu_handler)
        for ref, label, _ in DIAG_ITEMS:
            b.add_item(diag, label, ref)
        self.menu = m
        self._refresh_menu(force=True)

    def menu_handler(self, menu_ref, item_ref):
        try:
            item = int(item_ref)
        except (TypeError, ValueError):
            return
        try:
            if item == M_ACTIVE:
                self.set_active(not self.active)
            elif item == M_SIMBRIEF:
                self.set_source("simbrief")
            elif item == M_IVAO:
                self.set_source("ivao")
            elif item == M_RELOAD:
                self.log("Rechargement demande par l'utilisateur")
                self._start_source(force_clouds=True)
            elif item == M_CONFIG:
                self.reload_config()
            elif item in DIAG_BY_REF:
                self._diagnostic(*DIAG_BY_REF[item])
        except Exception:
            self.log("Erreur dans le menu :\n" + traceback.format_exc())
        self._refresh_menu(force=True)

    def _refresh_menu(self, force=False):
        if self.menu is None or len(self.items) < 8:
            return
        b, m, it = self.bridge, self.menu, self.items
        source = self.cfg.source
        b.check(m, it[M_ACTIVE], self.active)
        b.check(m, it[M_SIMBRIEF], source == "simbrief")
        b.check(m, it[M_IVAO], source == "ivao")
        lines = {
            M_STATUS: ("ERREUR : " if self.status_error else "Statut : ") + self.status,
            M_DETAIL: self._detail_line(),
            M_CLOUDS: self._cloud_line(),
        }
        for key, text in lines.items():
            text = text[:110]
            if force or self._menu_cache.get(key) != text:
                b.rename(m, it[key], text)
                b.enable_item(m, it[key], False)
                self._menu_cache[key] = text

    def _detail_line(self):
        out = self.engine.last_output
        if out is None or not self._owning:
            return "-"
        info = out.info
        return "%s à %.0f km | QNH %.0f | vent %03.0f/%.0f kt | visi %s" % (
            info.get("nearest", "?"), info.get("nearest_km", 0.0), out.qnh_hpa,
            out.wind_dir[0], out.wind_kt[0],
            ("%.0f km" % (out.visibility_m / 1000.0)) if out.visibility_m >= 5000 else ("%.0f m" % out.visibility_m))

    def _cloud_line(self):
        sched = self.engine.scheduler
        st = self.engine.cloud_station
        if sched.applied is None or st is None or not self._owning:
            return "-"
        sky = " ".join(c.describe(st.elev_m) for c in sched.applied) or "ciel clair"
        txt = "Nuages %s : %s" % (st.icao, sky)
        out = self.engine.last_output
        if out is not None and out.info.get("clouds_waiting"):
            txt += " (changement en attente : %s)" % out.info["clouds_waiting"]
        return txt

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def set_active(self, active):
        self.active = bool(active)
        self.cfg.set_value("general", "actif", 1 if self.active else 0)
        if self.active:
            self.log("Activation par l'utilisateur")
            self.engine.request_takeover()
            self._start_source(force_clouds=True)
        else:
            self.log("Desactivation par l'utilisateur : X-Plane reprend sa meteo")
            self._release_weather()
            self.set_status("Désactivé (X-Plane garde sa météo)")

    def set_source(self, source):
        if source == self.cfg.source and self.engine.data is not None and self.engine.data.source == source:
            self._start_source(force_clouds=True)
            return
        self.cfg.set_value("general", "source", source)
        self.log("Source choisie : %s" % source)
        self._start_source(force_clouds=True)

    def reload_config(self):
        old_source, old_user = self.cfg.source, self.cfg.simbrief_user
        self.cfg.load()
        for err in self.cfg.errors:
            self.log("Configuration : %s" % err)
        self.cfg.errors = []
        self.engine.reconfigure(self.cfg)
        self.active = self.cfg.enabled
        self.log("Configuration rechargee")
        if not self.active:
            self._release_weather()
            self.set_status("Désactivé (X-Plane garde sa météo)")
        elif self.cfg.source != old_source or self.cfg.simbrief_user != old_user or self.engine.data is None:
            self._start_source(force_clouds=True)

    def _start_source(self, force_clouds=False):
        if self.worker is None or not self.active:
            return
        self._force_clouds = self._force_clouds or force_clouds
        cfg = self.cfg
        self._base_status, self._route_note = None, ""
        self._om_next = self._om_retry_at = 0.0  # Open-Meteo : mise a jour au prochain passage
        if cfg.source == "simbrief":
            self._request_simbrief()
        else:
            if self.airdb.done:
                self._request_ivao()
            else:
                self.set_status("Lecture des aéroports X-Plane...")
            if cfg.simbrief_winds_in_ivao and cfg.simbrief_user:
                self._request_simbrief()
            else:
                self.engine.extra_profile = None
                self._winds_note = ""

    def _request_simbrief(self):
        user = self.cfg.simbrief_user
        if not user:
            self.set_status("Identifiant SimBrief manquant (XPWeather.ini, [simbrief] utilisateur)", error=True)
            return
        if self.worker.submit("simbrief", _load_simbrief, user):
            if self.cfg.source == "simbrief":
                self.set_status("Téléchargement de l'OFP SimBrief...")

    def _request_ivao(self):
        cfg = self.cfg
        if self.worker.submit("ivao", ivao.load, cfg.ivao_url, cfg.ivao_api_key, self.airdb.airports):
            if self.engine.data is None or self.engine.data.source != "ivao":
                self.set_status("Téléchargement des METAR IVAO...")
        self._ivao_next = self.clock() + cfg.ivao_interval_s

    # ------------------------------------------------------------------
    # Resultats des telechargements
    # ------------------------------------------------------------------
    def _handle_results(self, now):
        if self.worker is None:
            return
        for name, ok, res in self.worker.poll():
            if not self.active:
                continue
            if name == "simbrief":
                self._on_simbrief(ok, res)
            elif name == "ivao":
                self._on_ivao(ok, res, now)
            elif name == "openmeteo":
                self._on_openmeteo(ok, res, now)

    def _on_simbrief(self, ok, res):
        in_charge = self.cfg.source == "simbrief"
        if not ok:
            if in_charge:
                self.set_status(str(res), error=True)
            else:
                self.log("Vents SimBrief indisponibles en mode IVAO : %s" % res)
                self._winds_note = " | vents SimBrief indisponibles (voir journal)"
                self._refresh_status()
            return
        self._simbrief_data = res
        nfix = len(res.profile) if res.profile is not None else 0
        self.log("OFP SimBrief : %s, %d station(s) METAR, %d point(s) de vent" % (
            res.label, len(res.stations), nfix))
        for st in res.stations:
            self.log("  %s : %s" % (st.icao, st.metar.raw))
        if in_charge:
            if not res.stations:
                self.set_status("OFP SimBrief sans METAR exploitable", error=True)
                return
            self.engine.set_data(res, force_clouds=self._force_clouds)
            self._force_clouds = False
            self._base_status = "SimBrief %s" % res.label
            self._check_route(res)
            self._refresh_status()
        else:
            self._use_ofp_winds(res)

    def _use_ofp_winds(self, res):
        """Mode IVAO : vents et temperatures en altitude de l'OFP SimBrief."""
        self.engine.extra_profile = res.profile
        route = "-".join(res.route_icaos) or "OFP"
        if res.profile is None or not len(res.profile):
            self.log("OFP SimBrief %s sans vents en altitude : vents estimes" % route)
            self._winds_note = " | OFP sans vents"
        else:
            st = self.bridge.read_state()
            loc = res.profile.locate(st.lat, st.lon) if st is not None else None
            if loc is not None and loc[2] > 300.0:
                self.log("Attention : l'avion est a %.0f km de la route de l'OFP SimBrief %s : vents en "
                         "altitude estimes tant que tu n'es pas pres de sa route (genere un OFP pour ce vol)"
                         % (loc[2], route))
                self._winds_note = " | OFP %s loin d'ici" % route
            else:
                self.log("Mode IVAO : vents et temperatures en altitude de l'OFP SimBrief %s" % route)
                self._winds_note = " + vents OFP %s" % route
        self._refresh_status()

    def _refresh_status(self):
        """Statut : source principale + etat des vents en altitude (OFP, Open-Meteo)."""
        if not self._base_status:
            return
        winds = self._winds_note if self.cfg.source == "ivao" else ""
        self.set_status(self._base_status + self._route_note + winds + self._om_note)

    def _check_route(self, data):
        st = self.bridge.read_state()
        if st is None or not data.stations:
            return
        dmin = min(geo.distance_km(st.lat, st.lon, s.lat, s.lon) for s in data.stations)
        if data.profile is not None:
            loc = data.profile.locate(st.lat, st.lon)
            if loc is not None:
                dmin = min(dmin, loc[2])
        if dmin > 300.0:
            self.log("Attention : l'avion est a %.0f km de la route de l'OFP SimBrief" % dmin)
            self._route_note = " | avion à %.0f km de la route !" % dmin
        else:
            self._route_note = ""

    # ------------------------------------------------------------------
    # Open-Meteo : vents et temperatures en altitude autour de l'avion
    # ------------------------------------------------------------------
    def _update_aloft(self, st, now):
        cfg = self.cfg
        if not cfg.openmeteo_enabled:
            if self._om_data is not None or self.engine.aloft is not None or self._om_note:
                self._om_data, self.engine.aloft, self._om_note = None, None, ""
                self._refresh_status()
            return
        data = self._om_data
        moved = data is not None and geo.distance_km(data.center[0], data.center[1],
                                                     st.lat, st.lon) > OM_REFRESH_KM
        if ((data is None or now >= self._om_next or moved) and now >= self._om_retry_at
                and self.worker is not None and not self.worker.busy("openmeteo")):
            if self.worker.submit("openmeteo", openmeteo.load, st.lat, st.lon,
                                  cfg.openmeteo_model, cfg.openmeteo_url):
                self._om_retry_at = now + 60.0  # au plus une demande par minute
        if data is not None and now >= self._om_snap_at:
            # Previsions horaires : profil recalcule pour l'heure actuelle
            self.engine.aloft = data.profile_at(self.wallclock())
            self._om_snap_at = now + OM_SNAPSHOT_S

    def _on_openmeteo(self, ok, res, now):
        if not ok:
            status = getattr(res, "status", None)
            self._om_retry_at = now + (3600.0 if status == 429 else 300.0)
            self.log("%s%s" % (res, "" if str(res).startswith("Open-Meteo") else " (Open-Meteo)"))
            if self._om_data is None:
                self._om_note = " | Open-Meteo : quota atteint" if status == 429 else " | Open-Meteo indisponible"
                self._refresh_status()
            return
        self._om_data = res
        self._om_next = now + self.cfg.openmeteo_interval_s
        self.engine.aloft = res.profile_at(self.wallclock())
        self._om_snap_at = now + OM_SNAPSHOT_S
        lat, lon = res.center
        parts = []
        for fl in (100, 200, 300, 380):
            smp = self.engine.aloft.sample(lat, lon, fl * 100 * geo.FT_TO_M)
            if smp is not None:
                d, spd = geo.uv_to_wind(smp.u, smp.v)
                parts.append("FL%03d %03.0f/%.0f %+.0fC" % (fl, d % 360.0, spd, smp.oat))
        self.log("Open-Meteo (%s) : %d points autour de %.2f %.2f | %s" % (
            res.model, len(res), lat, lon, " | ".join(parts)))
        if not self._om_note.startswith(" + "):
            self._om_note = " + Open-Meteo"
            self._refresh_status()

    def _on_ivao(self, ok, res, now):
        if not ok:
            self.set_status(str(res), error=True)
            self._ivao_next = now + 60.0
            return
        if self.cfg.source != "ivao":
            return
        self.engine.set_data(res, force_clouds=self._force_clouds)
        self._force_clouds = False
        self._base_status = "IVAO %d METAR (maj %s)" % (len(res.stations), time.strftime("%H:%M"))
        self._refresh_status()
        self.log("METAR IVAO : %d stations positionnees" % len(res.stations))

    # ------------------------------------------------------------------
    # Base d'aeroports (mode IVAO)
    # ------------------------------------------------------------------
    def _build_airports(self, budget_s):
        if self._nav_iter is None:
            self._nav_iter = self.bridge.iter_airports()
            self._nav_t0 = time.time()
        t_end = time.time() + budget_s
        try:
            while True:
                for _ in range(64):
                    ident, lat, lon, height = next(self._nav_iter)
                    self.airdb.add(ident, lat, lon, height)
                if time.time() >= t_end:
                    return
        except StopIteration:
            pass
        except Exception:
            self.log("Lecture de la base de navigation impossible :\n" + traceback.format_exc())
        unit, nref = self.airdb.calibrate()
        n = self.airdb.finish()
        self._nav_iter = None
        self.log("Base aeroports : %d codes OACI lus parmi %d aeroports en %.1f s (altitudes en %s, %d references)"
                 % (n, self.airdb.scanned, time.time() - self._nav_t0, unit, nref))
        if n == 0:
            self.set_status("Base de navigation X-Plane illisible : mode IVAO impossible", error=True)
            return
        if self.active and self.cfg.source == "ivao":
            self._request_ivao()

    # ------------------------------------------------------------------
    # Prise / restitution du controle de la meteo
    # ------------------------------------------------------------------
    def _take_weather(self):
        cur = self.bridge.get_use_real()
        if self.original_use_real is None:
            self.original_use_real = cur
            self.log("Meteo reelle X-Plane au depart : %s" % ("activee" if cur else "desactivee"))
        if cur:
            self.bridge.set_use_real(0)
            self.bridge.forget_written()
            if self._owning:
                self.log("La meteo reelle X-Plane a ete reactivee : le plugin reprend la main")
                self.engine.request_takeover()
        if not self._owning:
            self.log("Le plugin prend le controle de la meteo")
            self.engine.request_takeover()
        self._owning = True

    def _release_weather(self):
        if self._owning and self.original_use_real is not None:
            try:
                self.bridge.set_use_real(self.original_use_real)
                self.log("Meteo X-Plane restituee (meteo reelle = %d)" % self.original_use_real)
            except Exception:
                pass
        self._owning = False
        self.engine.scheduler.reset()
        self.engine.request_takeover()
        self.bridge.forget_written()

    # ------------------------------------------------------------------
    # Boucle de vol
    # ------------------------------------------------------------------
    def flight_loop(self, since_last, elapsed, counter, refcon):
        try:
            interval = self._tick()
            self._errors = 0
            return interval
        except Exception:
            self._errors += 1
            self.log("Erreur dans la boucle de vol :\n" + traceback.format_exc())
            if self._errors >= 10:
                self.set_status("Erreur interne répétée, voir XPWeather.log", error=True)
                return 10.0
            return 1.0

    def _tick(self):
        now = self.clock()
        dt = 0.0 if self._last_time is None else min(max(now - self._last_time, 0.0), 5.0)
        self._last_time = now
        self._handle_results(now)
        if not self.active:
            self._refresh_menu_periodic(now)
            return 1.0

        building = False
        if self.cfg.source == "ivao":
            if not self.airdb.done:
                self._build_airports(0.006)
                building = not self.airdb.done
            elif now >= self._ivao_next and self.worker is not None and not self.worker.busy("ivao"):
                self._request_ivao()

        st = self.bridge.read_state()
        if st is not None:
            self._update_aloft(st, now)
        if st is not None and not st.paused and self.engine.ready:
            # Prise de controle en vol : on lit d'abord la meteo que X-Plane
            # applique, pour partir de la et eviter tout saut.
            current = None
            if not st.on_ground and (self.engine.takeover_pending or not self._owning
                                     or self.bridge.get_use_real()):
                current = self.bridge.read_weather()
            self._take_weather()
            out = self.engine.update(st, dt, now, current=current)
            if out is not None:
                # En vol, visibilite/pluie/orages attendent le prochain changement de nuages
                hold = (not st.on_ground) and out.clouds is None and self.cfg.hold_visual_in_flight
                self.bridge.write(out, self.cfg, now, hold_visual=hold, alt_m=st.alt_m)
                if out.clouds is not None:
                    arr = self.bridge.write_clouds(out.clouds, self.cfg)
                    regen = self._regen()
                    sky = " ".join(c.describe(self.engine.cloud_station.elev_m) for c in out.clouds) or "ciel clair"
                    cs = self.engine.cloud_station
                    self.log("Nuages appliques (%s) : %s | type=%s couverture=%s base=%s%s | METAR %s" % (
                        cs.icao, sky, arr["type"], ["%.1f" % c for c in arr["coverage"]],
                        ["%.0f" % b for b in arr["base"]], regen, getattr(cs.metar, "raw", "?")))
                    self._observed_clouds = None
                    self._verify_at = now + 3.0
                else:
                    self._verify_clouds(now)
                self._verify_weather(now)
                self._log_state(st, out, now)

        self._refresh_menu_periodic(now)
        if building:
            return -1.0
        if self.worker is not None and self.worker.has_pending():
            # Laisse un peu de temps au thread de telechargement (au cas ou
            # XPPython3 ne relacherait pas le GIL entre deux rappels).
            time.sleep(0.003)
            return 0.1
        return 0.5

    def _log_state(self, st, out, now, period=60.0):
        """Une ligne par minute : valeurs appliquees -> cibles (pour suivre les transitions)."""
        if now < self._state_log_at:
            return
        self._state_log_at = now + period
        try:
            alts = out.wind_alt_m
            cur = [(a, d, s, t, 0.0, 0.0) for a, d, s, t in zip(alts, out.wind_dir, out.wind_kt, out.turbulence)]
            u, v, turb = interp_layers(cur, st.alt_m)[:3]
            tg = out.info.get("targets", {})
            winds, turbs = tg.get("winds"), tg.get("turbs")
            if winds and turbs:
                tgt = [(a,) + geo.uv_to_wind(w[0], w[1]) + (t, 0.0, 0.0) for a, w, t in zip(alts, winds, turbs)]
                tu, tv, tturb = interp_layers(tgt, st.alt_m)[:3]
            else:
                tu, tv, tturb = u, v, turb

            def wind(a, b):
                d, s = geo.uv_to_wind(a, b)
                return "%03.0f/%.0f" % (d % 360.0, s)

            def vis(m):
                return ("%.0f km" % (m / 1000.0)) if m >= 5000 else ("%.0f m" % m)

            info = out.info
            writes = self.bridge.writes - self._state_writes
            self._state_writes = self.bridge.writes
            counts = dict(self.bridge.group_writes)
            detail = ", ".join("%s %d" % (GROUP_NAMES.get(g, g), n - self._state_group_writes.get(g, 0))
                               for g, n in sorted(counts.items())
                               if n > self._state_group_writes.get(g, 0))
            self._state_group_writes = counts
            sky = info.get("clouds_waiting") or ""
            self.log("Etat : %5.0f ft (%s, %.0f ft sol) | %s a %.0f km | QNH %.1f -> %.1f | vent avion %s -> %s"
                     " | visi %s -> %s | pluie %.2f -> %.2f | turb %.1f -> %.1f | ecritures %d%s%s" % (
                         st.alt_m / geo.FT_TO_M, "sol" if st.on_ground else "vol", st.agl_m / geo.FT_TO_M,
                         info.get("nearest", "?"), info.get("nearest_km", 0.0),
                         out.qnh_hpa, tg.get("qnh", out.qnh_hpa), wind(u, v), wind(tu, tv),
                         vis(out.visibility_m), vis(tg.get("vis", out.visibility_m)),
                         out.rain, tg.get("rain", out.rain), turb, tturb, writes,
                         (" (%s)" % detail) if detail else "",
                         (" | nuages en attente : %s" % sky) if sky else ""))
        except Exception as e:
            self.log("Etat : indisponible (%s)" % e)

    def _refresh_menu_periodic(self, now):
        if now - self._last_menu_update >= 2.0:
            self._last_menu_update = now
            self._refresh_menu()

    def _diagnostic(self, label, group):
        if group == "regen":
            ok = self.bridge.regen_weather()
            self.log("Diagnostic : %s (%s)" % (label, "envoyee" if ok else "impossible"))
            return
        done = self.bridge.rewrite_same(group)
        self.log("Diagnostic : %s -> reecriture identique de %s" % (label, done or "rien (dataref introuvable)"))

    def _verify_weather(self, now):
        """Si X-Plane (ou l'utilisateur) a change une valeur, on la reecrit."""
        if now < self._verify_wx_at:
            return
        self._verify_wx_at = now + 20.0
        changes = self.bridge.external_changes(now)
        seen = set()
        for group, detail, cur in changes:
            seen.add(group)
            n = self._ext_count.get(group, 0) + 1
            self._ext_count[group] = n
            if group in self._ext_tolerated or n >= 3:
                # X-Plane change cette valeur a chaque fois : on ne se bat pas avec lui
                # (chaque reecriture peut faire reconstruire ses nuages).
                if group not in self._ext_tolerated:
                    self._ext_tolerated.add(group)
                    self.log("X-Plane ajuste lui-meme '%s' (%s) : le plugin arrete de le reecrire en boucle"
                             % (group, detail))
                self.bridge.accept_external(group, cur)
                continue
            if self._external_lines < 20 or now - self._external_logged >= 300.0:
                self._external_lines += 1
                self._external_logged = now
                self.log("Meteo modifiee hors du plugin : %s %s : reecriture" % (group, detail))
            self.bridge.forget_group(group)
        for group in list(self._ext_count):
            if group not in seen:
                self._ext_count[group] = 0

    def _regen(self):
        """Redessin des nuages par X-Plane apres une ecriture. Retourne un texte pour le journal."""
        if not self.cfg.regen_weather:
            return ""
        return " | regeneration X-Plane" if self.bridge.regen_weather() else " | regeneration impossible"

    def _verify_clouds(self, now):
        """Detecte si X-Plane (ou un autre plugin) a modifie nos nuages."""
        if now < self._verify_at or self.engine.scheduler.applied is None:
            return
        self._verify_at = now + 20.0
        cur = self.bridge.read_clouds()
        if cur is None:
            return
        if self._observed_clouds is None:
            self._observed_clouds = cur
            return
        if not _clouds_differ(cur, self._observed_clouds):
            return
        if now - self._last_rewrite < 120.0:
            return
        self._last_rewrite = now
        self.log("Nuages modifies par X-Plane ou un autre plugin (type=%s couverture=%s base=%s) : reapplication" % (
            [int(round(x)) for x in cur["cloud_type"]], ["%.1f" % x for x in cur["cloud_cov"]],
            ["%.0f" % x for x in cur["cloud_base"]]))
        self.bridge.write_clouds(self.engine.scheduler.applied, self.cfg)
        self._regen()
        self._observed_clouds = None
        self._verify_at = now + 3.0


def _clouds_differ(a, b):
    for i in range(3):
        if abs(a["cloud_type"][i] - b["cloud_type"][i]) > 0.01:
            return True
        if abs(a["cloud_cov"][i] - b["cloud_cov"][i]) > 0.1:
            return True
        if abs(a["cloud_base"][i] - b["cloud_base"][i]) > 30.0:
            return True
        if abs(a["cloud_tops"][i] - b["cloud_tops"][i]) > 30.0:
            return True
    return False

