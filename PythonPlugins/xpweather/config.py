# -*- coding: utf-8 -*-
"""Configuration : fichier XPWeather.ini (cree automatiquement au premier lancement)."""
import io
import os
import re

import configparser

INI_NAME = "XPWeather.ini"
IVAO_API_URL = "https://api.ivao.aero/v2/airports/all/metar"
OPENMETEO_API_URL = "https://api.open-meteo.com/v1/forecast"

DEFAULT_INI = u"""; =====================================================================
;  XP-Weather : météo SimBrief / IVAO avec transitions douces (X-Plane 11)
;  Fichier relu au démarrage ou via le menu
;  Plugins > XP-Weather > Recharger la configuration
; =====================================================================

[general]
; Source de la météo : simbrief ou ivao
source = simbrief
; 1 = le plugin pilote la météo, 0 = X-Plane garde sa météo
actif = 1

[simbrief]
; Ton identifiant SimBrief : nom d'utilisateur OU Pilot ID (numérique).
; Pilot ID visible sur simbrief.com > Account Settings.
utilisateur =
; En mode IVAO, utiliser quand même les vents et températures en altitude
; de ton dernier OFP SimBrief (si tu voles près de sa route) : 1 / 0
vents_altitude_en_mode_ivao = 1

[ivao]
; API IVAO v2 : tous les METAR du réseau, accessible sans clé
url = https://api.ivao.aero/v2/airports/all/metar
; Optionnel : clé API IVAO (envoyée dans l'en-tête apiKey). Pas nécessaire
; pour les METAR ; si IVAO la refuse, le plugin réessaie sans clé.
cle_api =
; Fréquence de mise à jour des METAR (minutes)
intervalle_minutes = 10
; Rayon de recherche des stations autour de l'avion (km)
rayon_km = 250

[openmeteo]
; 1 = vents et températures en altitude d'Open-Meteo (prévisions des modèles
; météo GFS, ECMWF, ICON...), mis à jour en vol autour de l'avion. Prioritaire
; sur l'OFP SimBrief. Gratuit pour un usage personnel, sans clé.
actif = 1
; best_match = meilleur modèle pour la région. Autres : gfs_seamless,
; ecmwf_ifs025, icon_seamless, meteofrance_seamless...
modele = best_match
; Mise à jour (minutes), et aussi dès que l'avion s'est éloigné de 100 km
intervalle_minutes = 30
url = https://api.open-meteo.com/v1/forecast

[transitions]
; Douceur globale : 1 = normal, 2 = deux fois plus progressif, 0.5 = plus vif
douceur = 1.0
; Vitesse maximale de variation de chaque paramètre
qnh_hpa_par_minute = 1.0
temperature_c_par_minute = 1.0
vent_kt_par_minute = 12
; Temps caractéristique (secondes) des transitions de visibilité et précipitations
visibilite_secondes = 90
precipitations_secondes = 60
; Nuages : dans X-Plane 11, tout changement de nuages provoque un "redessin".
; Le plugin les change donc rarement et d'un seul coup :
; délai minimum entre deux changements de nuages (minutes)
nuages_intervalle_minutes = 10
; Pas de changement de nuages en vol sous cette hauteur (pieds sol),
; pour ne pas avoir de saut visuel en finale
nuages_gel_sous_ft_agl = 1000

[meteo]
; Visibilité appliquée quand le METAR dit 9999 / CAVOK / P6SM (mètres)
visibilite_max_m = 40000
; 1 = la brume se dissipe progressivement en montant (au-dessus de 5000 ft sol)
visibilite_en_altitude = 1
; 1 = en croisière, température calée sur celle de l'OFP SimBrief (à son niveau de croisière)
temperature_altitude = 1
; Multiplicateur de turbulence (0 = aucune, 1 = normal, 2 = forte)
turbulence_facteur = 1.0
; 1 = piste mouillée / contaminée selon les précipitations du METAR
piste_mouillee = 1

[nuages_xp11]
; Réglages avancés : codes envoyés à sim/weather/cloud_type et
; sim/weather/cloud_coverage (0..6). À ne modifier que si les nuages
; ne ressemblent pas au METAR dans ta version de X-Plane 11.
type_cirrus = 1
type_few = 2
type_sct = 2
type_bkn = 3
type_ovc = 4
type_stratus = 5
couverture_cirrus = 1
couverture_few = 2
couverture_sct = 3
couverture_bkn = 4
couverture_ovc = 5
couverture_stratus = 6
; 0 = ne pas écrire cloud_coverage (seulement cloud_type)
ecrire_couverture = 1
; 1 = après chaque changement de nuages, lance aussi la commande X-Plane
; "Regenerate weather". Inutile en général (X-Plane redessine déjà les nuages
; quand le plugin les écrit) et elle peut remettre la météo à d'autres valeurs.
regenerer = 0
; 1 = en vol, visibilité, pluie et orages ne changent qu'en même temps que les
; nuages (ou si l'écart devient grand) : chaque changement de ces valeurs peut
; faire redessiner les nuages par X-Plane 11. 0 = transition continue.
visuel_avec_nuages = 1
"""


class Config(object):
    """Acces type a la configuration, avec valeurs par defaut."""

    def __init__(self, path=None):
        self.path = path
        self.parser = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
        self.parser.read_string(DEFAULT_INI)
        self.errors = []
        if path:
            self.load()

    # -- fichier ----------------------------------------------------------
    def load(self):
        if not self.path:
            return
        if not os.path.exists(self.path):
            try:
                with io.open(self.path, "w", encoding="utf-8") as f:
                    f.write(DEFAULT_INI)
            except (IOError, OSError) as e:
                self.errors.append("Impossible de creer %s : %s" % (self.path, e))
                return
        fresh = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
        fresh.read_string(DEFAULT_INI)
        try:
            with io.open(self.path, "r", encoding="utf-8-sig") as f:
                fresh.read_file(f)
            self.parser = fresh
        except (configparser.Error, IOError, OSError, UnicodeDecodeError) as e:
            self.errors.append("Erreur de lecture de %s : %s" % (self.path, e))

    def set_value(self, section, key, value):
        """Modifie une valeur en memoire et dans le fichier (en gardant les commentaires)."""
        value = str(value)
        if not self.parser.has_section(section):
            self.parser.add_section(section)
        self.parser.set(section, key, value)
        if not self.path:
            return
        try:
            with io.open(self.path, "r", encoding="utf-8-sig") as f:
                lines = f.read().splitlines()
        except (IOError, OSError):
            lines = DEFAULT_INI.splitlines()
        out, in_section, done = [], False, False
        key_re = re.compile(r"^\s*%s\s*[=:]" % re.escape(key), re.IGNORECASE)
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                if in_section and not done:
                    out.append("%s = %s" % (key, value))
                    done = True
                in_section = stripped[1:-1].strip().lower() == section.lower()
            elif in_section and not done and key_re.match(line):
                out.append("%s = %s" % (key, value))
                done = True
                continue
            out.append(line)
        if not done:
            if not in_section:
                out.append("")
                out.append("[%s]" % section)
            out.append("%s = %s" % (key, value))
        try:
            with io.open(self.path, "w", encoding="utf-8") as f:
                f.write(u"\n".join(out) + u"\n")
        except (IOError, OSError) as e:
            self.errors.append("Impossible d'ecrire %s : %s" % (self.path, e))

    # -- acces type ---------------------------------------------------------
    def get_str(self, section, key, default=""):
        try:
            return self.parser.get(section, key).strip()
        except (configparser.Error, ValueError):
            return default

    def get_float(self, section, key, default=0.0, lo=None, hi=None):
        raw = self.get_str(section, key, "")
        try:
            val = float(raw.replace(",", "."))
        except ValueError:
            if raw:
                self.errors.append("[%s] %s = %r : nombre attendu" % (section, key, raw))
            val = default
        if lo is not None:
            val = max(lo, val)
        if hi is not None:
            val = min(hi, val)
        return val

    def get_bool(self, section, key, default=False):
        raw = self.get_str(section, key, "").lower()
        if raw in ("1", "oui", "yes", "true", "on", "vrai"):
            return True
        if raw in ("0", "non", "no", "false", "off", "faux"):
            return False
        return default

    # -- raccourcis -----------------------------------------------------------
    @property
    def source(self):
        s = self.get_str("general", "source", "simbrief").lower()
        return "ivao" if s == "ivao" else "simbrief"

    @property
    def enabled(self):
        return self.get_bool("general", "actif", True)

    @property
    def simbrief_user(self):
        return self.get_str("simbrief", "utilisateur", "")

    @property
    def simbrief_winds_in_ivao(self):
        return self.get_bool("simbrief", "vents_altitude_en_mode_ivao", True)

    @property
    def ivao_url(self):
        url = self.get_str("ivao", "url", IVAO_API_URL)
        # L'ancien serveur wx.ivao.aero ne repond plus : on passe a l'API v2
        if not url or "wx.ivao.aero" in url:
            return IVAO_API_URL
        return url

    @property
    def ivao_api_key(self):
        return self.get_str("ivao", "cle_api", "")

    @property
    def ivao_interval_s(self):
        return 60.0 * self.get_float("ivao", "intervalle_minutes", 10.0, lo=2.0, hi=120.0)

    @property
    def openmeteo_enabled(self):
        return self.get_bool("openmeteo", "actif", True)

    @property
    def openmeteo_model(self):
        return self.get_str("openmeteo", "modele", "best_match") or "best_match"

    @property
    def openmeteo_interval_s(self):
        return 60.0 * self.get_float("openmeteo", "intervalle_minutes", 30.0, lo=10.0, hi=360.0)

    @property
    def openmeteo_url(self):
        return self.get_str("openmeteo", "url", "") or OPENMETEO_API_URL

    @property
    def ivao_radius_km(self):
        return self.get_float("ivao", "rayon_km", 250.0, lo=30.0, hi=2000.0)

    @property
    def smoothness(self):
        return self.get_float("transitions", "douceur", 1.0, lo=0.1, hi=10.0)

    @property
    def qnh_rate_hpa_s(self):
        return self.get_float("transitions", "qnh_hpa_par_minute", 1.0, lo=0.01, hi=100.0) / 60.0

    @property
    def temp_rate_c_s(self):
        return self.get_float("transitions", "temperature_c_par_minute", 1.0, lo=0.01, hi=100.0) / 60.0

    @property
    def wind_rate_kt_s(self):
        return self.get_float("transitions", "vent_kt_par_minute", 12.0, lo=0.1, hi=600.0) / 60.0

    @property
    def visibility_tau_s(self):
        return self.get_float("transitions", "visibilite_secondes", 90.0, lo=1.0, hi=3600.0)

    @property
    def precip_tau_s(self):
        return self.get_float("transitions", "precipitations_secondes", 60.0, lo=1.0, hi=3600.0)

    @property
    def cloud_interval_s(self):
        return 60.0 * self.get_float("transitions", "nuages_intervalle_minutes", 10.0, lo=0.0, hi=240.0)

    @property
    def cloud_freeze_agl_m(self):
        return 0.3048 * self.get_float("transitions", "nuages_gel_sous_ft_agl", 1000.0, lo=0.0, hi=20000.0)

    @property
    def max_visibility_m(self):
        return self.get_float("meteo", "visibilite_max_m", 40000.0, lo=5000.0, hi=200000.0)

    @property
    def visibility_aloft(self):
        return self.get_bool("meteo", "visibilite_en_altitude", True)

    @property
    def temperature_aloft(self):
        return self.get_bool("meteo", "temperature_altitude", True)

    @property
    def turbulence_factor(self):
        return self.get_float("meteo", "turbulence_facteur", 1.0, lo=0.0, hi=5.0)

    @property
    def runway_wetness(self):
        return self.get_bool("meteo", "piste_mouillee", True)

    def cloud_code(self, kind):
        """kind : cirrus, few, sct, bkn, ovc, stratus -> (type, couverture)."""
        defaults = {
            "cirrus": (1, 1), "few": (2, 2), "sct": (2, 3),
            "bkn": (3, 4), "ovc": (4, 5), "stratus": (5, 6),
        }
        dt, dc = defaults[kind]
        t = int(round(self.get_float("nuages_xp11", "type_" + kind, dt, lo=0, hi=10)))
        c = self.get_float("nuages_xp11", "couverture_" + kind, dc, lo=0.0, hi=6.0)
        return t, c

    @property
    def write_cloud_coverage(self):
        return self.get_bool("nuages_xp11", "ecrire_couverture", True)

    @property
    def regen_weather(self):
        return self.get_bool("nuages_xp11", "regenerer", False)

    @property
    def hold_visual_in_flight(self):
        return self.get_bool("nuages_xp11", "visuel_avec_nuages", True)
