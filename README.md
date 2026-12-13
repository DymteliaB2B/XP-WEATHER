# XP-Weather : météo SimBrief / IVAO avec transitions douces pour X-Plane 11

La météo réelle de X-Plane 11 change d'un coup : à chaque téléchargement de METAR ou
changement de station, le vent tourne, le QNH saute et les nuages se redessinent.
**XP-Weather** prend la main sur la météo et :

- utilise **au choix** la météo de **ton OFP SimBrief** ou les **METAR du réseau IVAO** ;
- fait **glisser progressivement** chaque paramètre (QNH, vent, température, visibilité,
  pluie, turbulence) vers sa nouvelle valeur, sans jamais de saut ;
- **interpole dans l'espace** entre les stations : en approchant de la destination, la
  météo rejoint doucement celle de son METAR ;
- applique les **vents et températures en altitude** d'**Open-Meteo** (prévisions des modèles
  météo GFS, ECMWF, ICON), mis à jour en vol autour de l'avion, ou à défaut ceux de ton OFP
  SimBrief ;
- **limite au strict minimum les redessins de nuages** : changement d'un seul coup, au plus
  toutes les 10 minutes, et jamais en finale.

## Prérequis

- X-Plane 11.50 ou plus récent
- [XPPython3 **v3.1.5**](https://xppython3.readthedocs.io/en/3.1.5/usage/installation_plugin.html),
  la dernière version compatible X-Plane 11
- Python 3 **64 bits** (3.10 conseillé), comme l'indique la doc XPPython3.
  Sous Windows, coche **« Add Python to PATH »** pendant l'installation.

## Installation

1. Installe Python puis XPPython3 v3.1.5 en suivant
   [la doc XPPython3 pour X-Plane 11](https://xppython3.readthedocs.io/en/3.1.5/usage/installation_plugin.html).
   Au lancement de X-Plane, le menu *Plugins* doit contenir **XPPython3**.
2. Télécharge ce dépôt (bouton *Code > Download ZIP* sur GitHub).
3. Copie le **contenu** du dossier `PythonPlugins/` du dépôt dans
   `X-Plane 11/Resources/plugins/PythonPlugins/` :

   ```
   X-Plane 11/Resources/plugins/PythonPlugins/
   ├── PI_XPWeather.py
   └── xpweather/
   ```
4. Désactive les autres plugins météo (NOAA Weather, Active Sky XP, xEnviro…), sinon ils se
   battront avec XP-Weather.
5. Lance X-Plane. Le fichier `PythonPlugins/XPWeather.ini` est créé au premier lancement.

## Configuration

Ouvre `X-Plane 11/Resources/plugins/PythonPlugins/XPWeather.ini` avec un éditeur de texte :

```ini
[general]
source = simbrief        ; ou ivao

[simbrief]
utilisateur = TonPseudoSimBrief   ; ou ton Pilot ID (numérique)
```

Puis dans X-Plane : **Plugins > XP-Weather > Recharger la configuration**.

Tous les réglages sont commentés dans le fichier. Les plus utiles :

| Réglage | Défaut | Effet |
|---|---|---|
| `[transitions] douceur` | `1.0` | `2` = transitions deux fois plus lentes, `0.5` = plus vives |
| `qnh_hpa_par_minute` | `1.0` | variation maximale du QNH |
| `vent_kt_par_minute` | `12` | variation maximale du vent sur chaque couche |
| `nuages_intervalle_minutes` | `10` | délai minimum entre deux redessins de nuages |
| `nuages_gel_sous_ft_agl` | `1000` | aucun changement de nuages en vol sous cette hauteur |
| `[meteo] visibilite_max_m` | `40000` | visibilité appliquée pour 9999 / CAVOK |
| `turbulence_facteur` | `1.0` | `0` = pas de turbulence, `2` = forte |
| `[ivao] intervalle_minutes` | `10` | fréquence de mise à jour des METAR IVAO |
| `[openmeteo] actif` | `1` | vents et températures en altitude d'Open-Meteo |
| `modele` | `best_match` | modèle météo : `best_match` (le meilleur pour la région), `ecmwf_ifs025`, `gfs_seamless`, `icon_seamless`... |
| `intervalle_minutes` | `30` | mise à jour d'Open-Meteo (et dès que l'avion s'est éloigné de 100 km) |

## Utilisation

Menu **Plugins > XP-Weather** :

- **Piloter la météo (actif)** : coché, le plugin gère la météo. Décoché, X-Plane retrouve sa
  météo d'origine (la météo réelle est réactivée si elle l'était).
- **Source : SimBrief / IVAO** : bascule entre les deux sources, même en vol. QNH, vent,
  température et visibilité évoluent en douceur ; les nuages sont redessinés une fois.
- **Recharger la météo maintenant** : par exemple après avoir généré un nouvel OFP SimBrief.
- **Recharger la configuration** : relit `XPWeather.ini`.
- Les trois dernières lignes affichent l'état : source, station la plus proche, QNH,
  vent, visibilité, et le ciel appliqué (avec un éventuel changement de nuages en attente).

### Source SimBrief

Le plugin télécharge ton **dernier OFP** et utilise :
- les METAR du départ, de l'arrivée et du ou des dégagements ;
- les vents et températures de chaque point de la route, à tous les niveaux publiés dans l'OFP.

Les METAR sont ceux du moment où l'OFP a été généré. Pour une météo plus récente, régénère l'OFP
puis fais *Recharger la météo maintenant*.

### Source IVAO

Le plugin télécharge **tous les METAR du réseau IVAO** (environ 5000 stations) depuis l'API IVAO v2
(`https://api.ivao.aero/v2/airports/all/metar`), **sans clé API**, toutes les 10 minutes, et utilise les stations à moins de 250 km de l'avion. Les positions des
aéroports viennent de la base de navigation de X-Plane : au premier passage en mode IVAO, quelques
secondes de lecture sont nécessaires.

Aucune clé n'est nécessaire : la liste complète des METAR est publique (seul le METAR d'un aéroport
isolé, que le plugin n'utilise pas, demande une clé). Si tu en as une, tu peux la mettre dans
`[ivao] cle_api` ; si IVAO la refuse, le plugin réessaie sans.

### Vents et températures en altitude : Open-Meteo

Les METAR ne décrivent que la météo au sol. Pour l'altitude, le plugin interroge
[Open-Meteo](https://open-meteo.com/) (activé par défaut, gratuit pour un usage personnel, **sans
clé**) : vent et température prévus par les modèles météo (GFS, ECMWF, ICON...) sur 8 niveaux, du
FL050 au FL450, en 5 points autour de l'avion. Les données sont mises à jour en vol toutes les
30 minutes et dès que l'avion s'est éloigné de 100 km : elles suivent ton vol, même hors de la route
prévue ou en déroutement, et le passage d'une mise à jour à l'autre est progressif. Un fort
cisaillement du vent entre deux niveaux donne un peu de turbulence (turbulence en air clair).

Le statut du menu affiche `+ Open-Meteo` quand c'est actif. Le quota gratuit d'Open-Meteo est
compté par adresse IP et largement suffisant pour un usage personnel (le plugin fait une dizaine de
demandes par heure de vol). S'il est atteint (`Open-Meteo : quota atteint`), le plugin réessaie une
heure plus tard et utilise en attendant les vents de l'OFP SimBrief, ou des vents estimés à partir
du vent au sol.

Priorité pour l'altitude : Open-Meteo, puis l'OFP SimBrief, puis l'estimation depuis le vent au
sol. Désactivable avec `[openmeteo] actif = 0`.

### IVAO + SimBrief

Tu peux aussi garder les vents de ton OFP SimBrief en secours d'Open-Meteo (ou à sa place avec
`[openmeteo] actif = 0`). Renseigne ton identifiant SimBrief en restant en mode IVAO :

```ini
[general]
source = ivao

[simbrief]
utilisateur = ton_nom_ou_pilot_id
```

Le plugin prend alors les **vents et températures en altitude de ton dernier OFP** quand tu voles
près de sa route ; nuages, pression, vent au sol et visibilité restent ceux des METAR IVAO. Le statut
du menu l'indique : `IVAO 5400 METAR (maj 15:57) + vents OFP LFPG-LFMN`. Si l'OFP est celui d'un
autre vol, il affiche `OFP LFPG-LFMN loin d'ici` : génère un OFP pour ce vol puis fais *Recharger la
météo maintenant*. Désactivable avec `vents_altitude_en_mode_ivao = 0`.

## Comment ça marche

- **Transitions** : chaque paramètre rejoint sa cible avec un temps de réponse progressif et une
  vitesse de variation plafonnée. Le vent est lissé sous forme vectorielle, donc un passage du 350°
  au 010° passe par le nord. Exemple mesuré pour un METAR qui passe brutalement de
  `22015KT 9999 Q1008` à `04030KT 1500 +RA Q1022` (temps pour faire 90 % du chemin) :

  | Paramètre | Transition |
  |---|---|
  | Pluie | ~2 min |
  | Vent 220/15 → 040/30 (demi-tour complet) | ~4 min (au plus 12 kt par minute) |
  | Visibilité 10 km → 1500 m | ~4 min |
  | QNH 1008 → 1022 | ~13 min (au plus 1 hPa par minute) |

  Tout est deux fois plus lent avec `douceur = 2`. Le plugin n'envoie une valeur à X-Plane que
  lorsqu'elle a assez changé pour compter (0,17 hPa, 0,25 °C, 0,5 kt de vent, 5 % de visibilité...), et le
  petit reste une fois la valeur stabilisée : avec une météo stable, il n'écrit plus rien, ce qui
  laisse X-Plane dessiner ses nuages tranquillement.
- **Prise de main en vol** : si le plugin est activé en vol, ou si la météo SimBrief/IVAO arrive
  après le décollage, il part de la météo que X-Plane applique à ce moment-là (même vent à l'altitude
  de l'avion, même pression) et rejoint la nouvelle météo progressivement. Au sol, la météo est
  appliquée immédiatement.
- **Interpolation** : les METAR proches sont pondérés par l'inverse du carré de la distance.
  Sur la station où tu te trouves, c'est son METAR qui s'applique exactement.
- **La météo de X-Plane est coupée** : le plugin désactive la météo réelle de X-Plane (elle est
  rétablie quand tu le désactives). X-Plane ne fait plus que dessiner et simuler la météo que le
  plugin lui donne : nuages, vent, pression, température...
- **Vent** : X-Plane 11 n'a que 3 couches de vent. Comme dans sa fenêtre météo, elles sont à
  des altitudes fixes : surface (vent du METAR), environ FL100, et le niveau de croisière (celui de
  l'OFP, FL310 par défaut, relevé quand l'avion se stabilise plus haut pendant une minute), avec les
  vents d'Open-Meteo ou de l'OFP. Entre deux couches, c'est X-Plane qui
  calcule le vent selon ton altitude : en montée et en descente, le plugin n'a rien à écrire. Il ne
  réécrit les couches que si le vent ressenti par l'avion change ; une couche loin de l'avion
  (le vent de surface vu de la croisière) n'est mise à jour que pour un écart nettement plus grand.
- **Température** : près du sol, celle des METAR. En croisière, X-Plane 11 ne connaissant que la
  température au niveau de la mer, le plugin la règle pour que la température extérieure au niveau
  de croisière soit celle d'Open-Meteo ou de l'OFP (écart ISA réaliste) ; X-Plane en déduit
  lui-même les températures intermédiaires.
- **Nuages** : X-Plane 11 reconstruit ses nuages chaque fois qu'un plugin lui écrit certaines valeurs
  météo, même identiques ; les réécrire en permanence les fait clignoter. Le plugin n'écrit donc que
  ce qui change vraiment, et si X-Plane ajuste lui-même une valeur, il ne la réécrit pas en boucle.
  En vol, la visibilité, la pluie et les orages (purement visuels) ne changent qu'en même temps que
  les nuages, ou par grands pas (visibilité doublée, pluie ±0,3), ou une fois stabilisés depuis une
  minute (`[nuages_xp11] visuel_avec_nuages = 0` pour une transition continue).
  Il prend les nuages d'**une seule station de référence** (la plus proche), et ne les change que si
  la différence est significative, au plus toutes les 10 minutes, et jamais sous 1000 ft sol en vol.
  Pas de pluie au-dessus des nuages, et la brume se dissipe en montant.
- **Nouveau vol ou téléportation** (déplacement de plus de 20 km d'un coup) : la météo du nouvel
  endroit est appliquée immédiatement.
- **Piste** : mouillée ou contaminée selon les précipitations du METAR.

## Dépannage

- **Journal du plugin** : `PythonPlugins/XPWeather.log`, réécrit à chaque lancement de X-Plane.
  On y trouve les METAR utilisés, les nuages appliqués (avec le METAR d'origine), les erreurs, et
  une ligne « Etat » par minute qui montre chaque valeur appliquée et la valeur visée
  (`QNH 1002.0 -> 1017.0`, `vent avion 182/20 -> 271/51`...), et ce qui a été écrit dans X-Plane
  pendant la minute (`ecritures 5 (qnh 1, vent 4)`). Erreurs Python :
  `X-Plane 11/XPPython3Log.txt`.
- **« Identifiant SimBrief manquant »** : renseigne `[simbrief] utilisateur` puis *Recharger la
  configuration*.
- **Erreur de certificat SSL sur Mac** : lance `Install Certificates.command` dans le dossier
  Applications/Python 3.x (voir la doc XPPython3).
- **Ciel bleu alors que le METAR annonce des nuages** : ouvre la fenêtre météo de X-Plane pour voir
  si les couches du plugin y sont. Tu peux aussi essayer `[nuages_xp11] regenerer = 1`, qui lance la
  commande X-Plane « Regenerate weather » après chaque changement de nuages.
- **Les nuages clignotent** (apparaissent puis disparaissent) : X-Plane 11 reconstruit ses nuages
  quand on lui écrit certaines valeurs météo, même identiques. Pour savoir lesquelles : au sol, sur
  un aéroport nuageux, attends une minute que les nuages soient stables, puis clique une à une les
  entrées de *Plugins > XP-Weather > Diagnostic nuages*. Chacune réécrit à l'identique une seule
  catégorie (pression, visibilité, vent...) ; note celles qui font clignoter les nuages. Chaque
  clic est noté dans le journal.
- **Les nuages ne ressemblent pas au METAR** : la correspondance entre types METAR et codes
  `cloud_type` / `cloud_coverage` de X-Plane 11 est réglable dans la section `[nuages_xp11]`.
  Le journal indique à chaque changement les codes envoyés.
- **Un autre plugin modifie la météo** : XP-Weather réapplique ses nuages et l'écrit dans le journal
  (« Nuages modifies par X-Plane ou un autre plugin », avec les valeurs trouvées) ; désactive
  l'autre plugin. Modifier les nuages dans la fenêtre météo de X-Plane produit le même message.

## Développement

Le cœur du plugin (`engine.py`, `metar.py`, `clouds.py`, `smoothing.py`, `sources/`) ne dépend pas
de X-Plane. Tout ce qui touche au SDK est dans `xpbridge.py`. Les tests simulent un vol complet
Paris CDG → Nice avec un faux module `xp` :

```bash
python3 -m unittest discover -s tests -t .
```

```
PythonPlugins/
├── PI_XPWeather.py          point d'entrée XPPython3
└── xpweather/
    ├── plugin.py            menus, boucle de vol, téléchargements
    ├── engine.py            météo cible + lissage (sans X-Plane)
    ├── clouds.py            METAR -> 3 couches XP11, planification des redessins
    ├── smoothing.py         lisseurs (scalaire, logarithmique, vectoriel)
    ├── metar.py             parseur METAR (OACI et US)
    ├── model.py             stations, profil de vents, interpolation
    ├── airports.py          positions des aéroports (base de navigation X-Plane)
    ├── xpbridge.py          accès aux datarefs, menus, base de navigation
    ├── config.py            XPWeather.ini
    ├── worker.py            thread de téléchargement
    └── sources/             SimBrief, IVAO, HTTP
```
