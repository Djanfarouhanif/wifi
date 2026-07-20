# -*- coding: utf-8 -*-
"""
mac_rotator.py — Testeur de rotation de MAC pour le portail MZONE.

But : sur UNE seule machine, enchaîner plusieurs adresses MAC (username) sur ton
propre portail captif pour tester le comportement "après limitation".
Quand un MAC est bloqué/limité, le script passe automatiquement au suivant.

Ceci teste la LOGIQUE de ton portail (login, quota, redirection).
Ça ne change pas ton vrai MAC réseau (couche 2 MikroTik) — voir --mode api.

Usage rapide :
    python mac_rotator.py --mode duration --seconds 30
    python mac_rotator.py --mode probe
    python mac_rotator.py --mode api --count 5

Dépendances :
    pip install requests
    (mode api uniquement) pip install routeros_api
     .\venv\Scripts\python.exe .\mac_rotator.py --kill-popup --real-mac --trial --mode status --count 1 --loops 0 --delay 0.5

"""

import argparse
import sys
import time
import random
from urllib.parse import quote

import os
import re
import subprocess
import ctypes
import requests

# Couleurs terminal (vert = connecté, rouge = pas connecté)
os.system("")  # active les codes ANSI sous Windows
RED, GREEN, YELLOW, RESET = "\033[91m", "\033[92m", "\033[93m", "\033[0m"

# ── LOG horodaté : console (avec couleurs) + fichier (ANSI retiré) ──
LOG_FILE = "mac_rotator.log"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_log_fh = None


def log(msg=""):
    """Affiche + écrit une ligne horodatée dans mac_rotator.log (sans ANSI)."""
    global _log_fh
    print(msg)
    try:
        if _log_fh is None:
            _log_fh = open(LOG_FILE, "a", encoding="utf-8")
        _log_fh.write(time.strftime("%Y-%m-%d %H:%M:%S ")
                      + _ANSI_RE.sub("", str(msg)) + "\n")
        _log_fh.flush()
    except Exception:
        pass

#  onclick="window.location='http://mzone.login/login?dst=http://www.msftconnecttest.com/redirect&username=T-28:92:00:E4:5A:16&password='"
# ─────────────────────────── CONFIGURATION ───────────────────────────
LOGIN_BASE = "http://mzone.login/login"          # endpoint de login du portail
DST        = "http://www.msftconnecttest.com/redirect"        # où le portail renvoie après login
PASSWORD   = ""                                       # mot de passe (vide pour l'essai)
# Essai gratuit MikroTik : le bouton "Gratuit" = login avec username = T-<MAC>.
# Le préfixe "T-" déclenche l'utilisateur d'essai (trial) sur ton vrai MAC.
TRIAL_PREFIX = "T-"

# Détection "internet toujours dispo ?" pour le mode probe.
# Mets ici une URL que ton portail LAISSE passer seulement si la session est active.
PROBE_URL  = "http://10.10.0.105:3000/alogin"
PROBE_OK_KEYWORDS  = []          # si la réponse contient un de ces mots -> encore actif
PROBE_BLOCKED_KEYWORDS = ["login", "connexion", "expir", "quota", "limit"]  # -> bloqué

# ── VÉRIFICATION RÉELLE DE CONNEXION ──────────────────────────────────
# On ne se fie PAS à ce que renvoie la page de login (faux positifs).
# On essaie de joindre Internet : msftconnecttest renvoie un texte fixe
# UNIQUEMENT si l'accès est réellement ouvert ; sinon le portail redirige.
CONNECT_TEST_URL      = "http://www.msftconnecttest.com/connecttest.txt"
CONNECT_TEST_EXPECTED = "microsoft connect test"
# Codes de redirection du portail captif (constante unique).
REDIRECT_CODES = (301, 302, 303, 307, 308)

# Page de statut du hotspot MikroTik (temps/quota restants de la session).
STATUS_URL = "http://10.10.0.1/status"

# Mode api (MikroTik) : détecte la fin de session directement sur le routeur.
ROUTER_HOST = "10.10.0.1"
ROUTER_USER = "admin"
ROUTER_PASS = "4556"
ROUTER_PORT = 8728

# Liste de MAC à tester. Laisse vide pour en générer aléatoirement (--count).
MAC_LIST = [
    "28:92:00:E4:5A:16",
]

POLL_EVERY = 3   # secondes entre deux vérifications d'état (détection rapide du redirect)

# ── Changement RÉEL du MAC de la carte WiFi (mode --real-mac, admin requis) ──
WIFI_ADAPTER = "Wi-Fi"          # nom Get-NetAdapter
WIFI_SSID    = "ZARMAN 6G"      # SSID à rejoindre après changement
# La sous-clé registre de la carte est résolue dynamiquement (voir resolve_reg_key)
# à partir de son InterfaceGuid — plus fiable qu'un index figé (\0011).
NET_CLASS = (r"HKLM:\SYSTEM\CurrentControlSet\Control\Class"
             r"\{4d36e972-e325-11ce-bfc1-08002be10318}")
LINK_TIMEOUT = 25               # s max pour retrouver le lien WiFi
# ──────────────────────────────────────────────────────────────────────


def rand_mac():
    """Génère un MAC aléatoire (bit local mis, unicast) au format MikroTik."""
    b = [0x02, random.randint(0, 255), random.randint(0, 255),
         random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)]
    return ":".join(f"{x:02X}" for x in b)


def _login_url(username):
    """Construit l'URL de login pour un username exact (source unique)."""
    return (f"{LOGIN_BASE}?dst={quote(DST, safe='')}"
            f"&username={quote(username)}&password={quote(PASSWORD)}")


def do_login(session, username, debug=False):
    """Envoie un login avec un username EXACT. Retourne un texte de statut."""
    url = _login_url(username)
    try:
        r = session.get(url, timeout=10, allow_redirects=True)
    except requests.RequestException as e:
        return f"ERREUR: {e}"
    if debug:
        chain = " -> ".join(str(h.status_code) for h in r.history) or "(aucune)"
        log(f"       ── login user={username} -> HTTP {r.status_code} "
            f"(redir {chain}) final={r.url}")
    return f"HTTP {r.status_code}"


def connect_with_variants(session, mac, use_trial, debug=False):
    """Essaie plusieurs formes de username jusqu'à avoir un VRAI accès Internet.

    Retourne (connecté, username_qui_marche, message).
    """
    variants = [TRIAL_PREFIX + mac, mac] if use_trial else [mac]
    last = ""
    for uv in variants:
        log(f"    → essai login username={uv}")
        do_login(session, uv, debug=debug)
        for _ in range(2):                 # laisse le portail réagir
            connected, cmsg = is_connected(session, debug=debug)
            last = cmsg
            if connected:
                return True, uv, cmsg
            time.sleep(2)
    return False, None, last


def is_connected(session, debug=False):
    """Teste un VRAI accès Internet. Retourne (connecté, texte)."""
    try:
        r = session.get(CONNECT_TEST_URL, timeout=8, allow_redirects=False)
    except requests.RequestException as e:
        return False, f"injoignable ({e.__class__.__name__})"
    body = (r.text or "").lower()
    if debug:
        log(f"    ── DEBUG test ── HTTP {r.status_code} "
            f"loc={r.headers.get('Location','-')} corps='{body[:40]}'")
    if r.status_code == 200 and CONNECT_TEST_EXPECTED in body:
        return True, "Internet OK"
    if r.status_code in REDIRECT_CODES:
        return False, f"redirigé vers le portail ({r.headers.get('Location','?')})"
    return False, f"HTTP {r.status_code} (pas d'accès)"


# ── Détecteurs de "session terminée / limitée" ──────────────────────────

def wait_duration(session, mac, seconds):
    """Minuteur : reste sur ce MAC jusqu'à `seconds`, mais sort plus tôt si
    l'accès Internet tombe avant (durée réelle non faussée)."""
    log(f"    ⏳ session (max {seconds}s)...")
    waited = 0
    while waited < seconds:
        step = min(POLL_EVERY, seconds - waited)
        time.sleep(step)
        waited += step
        connected, cmsg = is_connected(session)
        if not connected:
            log(f"    🔴 accès coupé avant la fin ({cmsg}) -> rotation MAC")
            return True
    return True  # -> on tourne au MAC suivant


def wait_probe(session, mac, _):
    """Reste connecté jusqu'à coupure réelle. La vérité terrain (is_connected)
    décide ; PROBE_URL n'est qu'un complément best-effort."""
    while True:
        time.sleep(POLL_EVERY)
        # 1) vérité terrain : ai-je encore un vrai accès Internet ?
        connected, cmsg = is_connected(session)
        if not connected:
            log(f"    🔴 probe: accès coupé ({cmsg}) -> limité")
            return True
        # 2) complément best-effort sur PROBE_URL (URL interne, non décisive)
        try:
            r = session.get(PROBE_URL, timeout=8, allow_redirects=True)
            body = (r.text or "").lower()
        except requests.RequestException:
            log(f"    🟢 probe: Internet OK ({cmsg}), PROBE_URL injoignable")
            continue
        if PROBE_OK_KEYWORDS and any(k in body for k in PROBE_OK_KEYWORDS):
            log("    🟢 probe: session active (mot-clé OK)")
            continue
        if any(k in body for k in PROBE_BLOCKED_KEYWORDS):
            log("    🔴 probe: page de login détectée -> limité")
            return True
        log(f"    🟢 probe: session active ({cmsg})")


def wait_api(session, mac, _):
    """Interroge le MikroTik : rotation quand le MAC n'est plus actif dans le hotspot."""
    try:
        pool, api = _connect()
    except ImportError:
        print("    ⚠️  pip install routeros_api requis pour --mode api")
        return True
    active = api.get_resource('/ip/hotspot/active')
    try:
        while True:
            time.sleep(POLL_EVERY)
            me = _match(active.get(), mac)
            if not me:
                log("    🔴 api: MAC plus actif dans le hotspot -> limité")
                return True
            info = me[0]
            log(f"    🟢 api: actif — in={info.get('bytes-in')} "
                f"out={info.get('bytes-out')} uptime={info.get('uptime')}")
    finally:
        pool.disconnect()


def wait_status(session, mac, _):
    """Reste connecté jusqu'à ce que MikroTik coupe (limite temps/quota).

    Surveille http://10.10.0.1/status + un test Internet réel ; bascule dès que
    l'accès tombe ou que le temps restant atteint zéro.
    """
    while True:
        time.sleep(POLL_EVERY)
        # 1) info de session depuis la page status (best-effort)
        left = ""
        try:
            r = session.get(STATUS_URL, timeout=8, allow_redirects=False)
            if r.status_code in REDIRECT_CODES:
                log(f"    🔴 status -> redirigé vers login = session terminée")
                return True
            body = r.text or ""
            # temps restant type 00:12:34 (ou uptime si pas de limite)
            times = re.findall(r"\b\d{1,3}:\d{2}:\d{2}\b", body)
            if "00:00:00" in times:
                log(f"    🔴 status: temps restant 00:00:00 -> limite atteinte")
                return True
            if times:
                left = f" | status={times[0]}"
        except requests.RequestException:
            pass
        # 2) vérité terrain : ai-je encore Internet ?
        connected, cmsg = is_connected(session)
        if not connected:
            log(f"    🔴 accès coupé ({cmsg}){left} -> rotation MAC")
            return True
        log(f"    🟢 session active{left}")


DETECTORS = {"duration": wait_duration, "probe": wait_probe,
             "api": wait_api, "status": wait_status}


# ═══════════════ ACTIONS API MikroTik (/ip/hotspot/...) ═══════════════
# Manipulation RÉELLE au niveau routeur : c'est ce qui fait agir la bascule
# de MAC sur le réseau, et pas seulement dans la logique du portail.

def _connect():
    """Ouvre une connexion API MikroTik. Retourne (pool, api) ou lève."""
    import routeros_api
    pool = routeros_api.RouterOsApiPool(
        ROUTER_HOST, username=ROUTER_USER, password=ROUTER_PASS,
        port=ROUTER_PORT, plaintext_login=True)
    return pool, pool.get_api()


def _rid(row):
    """Récupère l'.id d'une ligne quelle que soit la version de la lib."""
    return row.get("id") or row.get(".id")


def _match(rows, mac):
    m = mac.upper()
    return [r for r in rows if (r.get("mac-address", "") or "").upper() == m]


def api_list(api, mac=None):
    """Affiche les hosts et sessions actives (optionnellement filtrés)."""
    hosts = api.get_resource("/ip/hotspot/host").get()
    active = api.get_resource("/ip/hotspot/active").get()
    if mac:
        hosts, active = _match(hosts, mac), _match(active, mac)
    print("── /ip/hotspot/host ──")
    for h in hosts:
        print(f"  {h.get('mac-address'):18} {h.get('address',''):15} "
              f"authorized={h.get('authorized')} bypassed={h.get('bypassed')}")
    print("── /ip/hotspot/active ──")
    for a in active:
        print(f"  {a.get('mac-address'):18} user={a.get('user',''):18} "
              f"uptime={a.get('uptime')} out={a.get('bytes-out')}")
    if not hosts and not active:
        print("  (rien)")


def api_logout(api, mac):
    """Ferme la session active du MAC (simule 'limite atteinte' / kick)."""
    res = api.get_resource("/ip/hotspot/active")
    rows = _match(res.get(), mac)
    for r in rows:
        res.remove(id=_rid(r))
    print(f"  logout {mac}: {len(rows)} session(s) fermée(s)")
    return len(rows)


def api_reset(api, mac):
    """Supprime host + session active du MAC → repart à zéro."""
    n = api_logout(api, mac)
    res = api.get_resource("/ip/hotspot/host")
    rows = _match(res.get(), mac)
    for r in rows:
        res.remove(id=_rid(r))
    print(f"  reset {mac}: {len(rows)} host(s) supprimé(s)")
    return n + len(rows)


def api_bind(api, mac, btype):
    """Ajoute/replace une entrée /ip/hotspot/ip-binding (bypassed|blocked|regular)."""
    res = api.get_resource("/ip/hotspot/ip-binding")
    for r in _match(res.get(), mac):          # retire l'ancien binding du MAC
        res.remove(id=_rid(r))
    res.add(**{"mac-address": mac.upper(), "type": btype})
    print(f"  binding {mac} -> type={btype} ajouté")


def api_unbind(api, mac):
    res = api.get_resource("/ip/hotspot/ip-binding")
    rows = _match(res.get(), mac)
    for r in rows:
        res.remove(id=_rid(r))
    print(f"  unbind {mac}: {len(rows)} binding(s) retiré(s)")


API_ACTIONS = {
    "list":   lambda api, mac: api_list(api, mac),
    "logout": lambda api, mac: api_logout(api, mac),
    "reset":  lambda api, mac: api_reset(api, mac),
    "bypass": lambda api, mac: api_bind(api, mac, "bypassed"),
    "block":  lambda api, mac: api_bind(api, mac, "blocked"),
    "unbind": lambda api, mac: api_unbind(api, mac),
}


# ═══════════ CHANGEMENT RÉEL DU MAC (carte WiFi Windows) ═══════════
# Nécessite un PowerShell lancé en ADMINISTRATEUR.

def _ps(cmd, timeout=40):
    """Exécute une commande PowerShell, retourne (rc, stdout, stderr)."""
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def current_hw_mac():
    _, out, _ = _ps(f"(Get-NetAdapter -Name '{WIFI_ADAPTER}').MacAddress")
    return out.replace("-", ":").upper()


_reg_key_cache = None


def resolve_reg_key():
    """Trouve la sous-clé registre de WIFI_ADAPTER via son InterfaceGuid.

    Plus fiable qu'un index figé : garantit qu'on écrit sur la carte
    réellement redémarrée, quelle que soit la machine.
    """
    global _reg_key_cache
    if _reg_key_cache:
        return _reg_key_cache
    _, guid, err = _ps(f"(Get-NetAdapter -Name '{WIFI_ADAPTER}').InterfaceGuid")
    guid = guid.strip()
    if not guid:
        raise RuntimeError(f"InterfaceGuid introuvable pour '{WIFI_ADAPTER}': {err}")
    # On ne filtre QUE les sous-clés numériques (0000..) et on ignore l'accès
    # refusé sur la sous-clé protégée 'Properties' (normal, même en admin).
    cmd = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-ChildItem '" + NET_CLASS + "' -ErrorAction SilentlyContinue | "
        "Where-Object { $_.PSChildName -match '^\\d{4}$' } | "
        "Where-Object { (Get-ItemProperty $_.PSPath -Name NetCfgInstanceId "
        "-ErrorAction SilentlyContinue).NetCfgInstanceId -eq '" + guid + "' } | "
        "Select-Object -ExpandProperty PSChildName")
    # On se fie au RÉSULTAT, pas au code retour (l'erreur d'ACL met rc=1).
    _, sub, err = _ps(cmd)
    sub = sub.strip().splitlines()[0].strip() if sub.strip() else ""
    if not re.fullmatch(r"\d{4}", sub):
        raise RuntimeError(f"Sous-clé registre introuvable pour {guid}: {err}")
    _reg_key_cache = f"{NET_CLASS}\\{sub}"
    return _reg_key_cache


def registry_mac_override():
    """Retourne le MAC actuellement forcé dans le registre, ou '' si aucun."""
    rc, out, _ = _ps(f"(Get-ItemProperty -Path '{resolve_reg_key()}' "
                     f"-Name NetworkAddress -ErrorAction SilentlyContinue)."
                     f"NetworkAddress")
    return out.strip()


def set_mac_registry(mac):
    """Écrit le MAC (12 hex, sans séparateur) dans NetworkAddress."""
    val = mac.replace(":", "").replace("-", "").upper()
    return _ps(f"Set-ItemProperty -Path '{resolve_reg_key()}' "
               f"-Name NetworkAddress -Value '{val}'")


def clear_mac_registry():
    """Retire l'override -> retour au MAC matériel d'origine."""
    return _ps(f"Remove-ItemProperty -Path '{resolve_reg_key()}' "
               f"-Name NetworkAddress -ErrorAction SilentlyContinue")


def restart_adapter():
    """Désactive puis réactive la carte pour appliquer le nouveau MAC."""
    return _ps(f"Disable-NetAdapter -Name '{WIFI_ADAPTER}' -Confirm:$false; "
               f"Start-Sleep -Seconds 3; "
               f"Enable-NetAdapter -Name '{WIFI_ADAPTER}' -Confirm:$false", timeout=60)


def connect_wifi():
    return _ps(f'netsh wlan connect name="{WIFI_SSID}" ssid="{WIFI_SSID}" '
               f'interface="{WIFI_ADAPTER}"')


def poll_until(check, timeout=LINK_TIMEOUT, interval=2):
    """Appelle check() toutes `interval` s jusqu'à un retour truthy ou timeout.
    Retourne la valeur de check(), ou None au timeout."""
    waited = 0
    while waited < timeout:
        result = check()
        if result:
            return result
        time.sleep(interval)
        waited += interval
    return None


def wait_link():
    """Attend que le WiFi soit associé au bon SSID (max LINK_TIMEOUT s)."""
    def associated():
        _, out, _ = _ps('netsh wlan show interfaces')
        low = out.lower()
        ok = ("connect" in low and "déconnect" not in low
              and "disconnect" not in low)
        return bool(ok and WIFI_SSID.lower() in low)
    return bool(poll_until(associated))


def wait_for_ip():
    """Attend une IPv4 routable (pas APIPA) + une passerelle (max LINK_TIMEOUT s)."""
    def has_ip():
        _, ip, _ = _ps(
            f"(Get-NetIPAddress -InterfaceAlias '{WIFI_ADAPTER}' "
            f"-AddressFamily IPv4 -ErrorAction SilentlyContinue)."
            f"IPAddress -join ','")
        _, gw, _ = _ps(
            f"(Get-NetIPConfiguration -InterfaceAlias '{WIFI_ADAPTER}')."
            f"IPv4DefaultGateway.NextHop -join ','")
        ips = [x for x in ip.split(",") if x and not x.startswith("169.254")]
        return f"IP={ips[0]} GW={gw}" if ips and gw else None
    msg = poll_until(has_ip)
    return (True, msg) if msg else (False, "pas d'IP/passerelle")


def change_real_mac(mac):
    """Applique un nouveau MAC RÉEL et se reconnecte. Retourne (ok, actual, msg)."""
    log(f"    {YELLOW}↻ MAC carte -> {mac} ...{RESET}")
    try:
        resolve_reg_key()          # échoue proprement au lieu de crasher tout le run
    except Exception as e:
        return False, "", f"clé registre non résolue: {e}"
    rc, _, err = set_mac_registry(mac)
    if rc != 0:
        return False, "", f"registre KO: {err}"
    restart_adapter()
    actual = current_hw_mac()
    if actual.replace(":", "") != mac.replace(":", "").upper():
        # Le driver a ignoré l'override (typique Intel).
        return False, actual, f"driver a refusé (MAC réel = {actual})"
    connect_wifi()
    if not wait_link():
        return False, actual, "pas de lien WiFi après reconnexion"
    ok_ip, ipmsg = wait_for_ip()
    if not ok_ip:
        return False, actual, f"lien OK mais {ipmsg}"
    # petit délai pour laisser le hotspot enregistrer le nouveau host
    time.sleep(3)
    return True, actual, f"MAC={actual} | {ipmsg}"


# ═══ Anti-popup navigateur : sonde de portail captif Windows (NCSI) ═══
PROBING_KEY = r"HKLM:\SYSTEM\CurrentControlSet\Services\NlaSvc\Parameters\Internet"


def get_active_probing():
    """Lit la valeur actuelle d'EnableActiveProbing (défaut Windows = 1)."""
    rc, out, _ = _ps(f"(Get-ItemProperty -Path '{PROBING_KEY}' "
                     f"-Name EnableActiveProbing -ErrorAction SilentlyContinue)."
                     f"EnableActiveProbing")
    out = out.strip()
    return out if (rc == 0 and out) else "1"


def set_active_probing(value):
    """0 = Windows n'ouvre plus la page de login tout seul ; 1 = comportement normal."""
    return _ps(f"Set-ItemProperty -Path '{PROBING_KEY}' -Name EnableActiveProbing "
               f"-Value {value} -Type DWord")


def kill_portal_popup():
    if not is_admin():
        print(f"{RED}✋ --kill-popup exige un PowerShell EN ADMINISTRATEUR.{RESET}")
        return False
    rc, _, err = set_active_probing(0)
    if rc == 0:
        print(f"{GREEN}✓ Windows n'ouvrira plus la page de login (restauré en fin de run).{RESET}")
        return True
    print(f"{RED}✗ échec: {err}{RESET}")
    return False


def run_api_action(action, mac):
    if action != "list" and not mac:
        print("Cette action nécessite --mac AA:BB:CC:DD:EE:FF", file=sys.stderr)
        return 1
    pool, api = _connect()
    try:
        API_ACTIONS[action](api, mac)
    finally:
        pool.disconnect()
    return 0


def main():
    ap = argparse.ArgumentParser(description="Rotation de MAC pour tester le portail MZONE.")
    ap.add_argument("--mode", choices=DETECTORS, default="duration",
                    help="comment détecter la fin/limite d'une session")
    ap.add_argument("--seconds", type=int, default=30, help="durée par MAC (mode duration)")
    ap.add_argument("--count", type=int, default=0,
                    help="générer N MAC aléatoires au lieu de MAC_LIST")
    ap.add_argument("--loops", type=int, default=1, help="nb de tours sur la liste (0 = infini)")
    ap.add_argument("--delay", type=float, default=2.0, help="pause entre deux MAC (s)")
    ap.add_argument("--debug", action="store_true",
                    help="affiche l'URL finale + le corps renvoyé par le portail")
    ap.add_argument("--api-action", choices=API_ACTIONS,
                    help="action API MikroTik ponctuelle puis sortie")
    ap.add_argument("--mac", help="MAC cible pour --api-action")
    ap.add_argument("--reset-after", action="store_true",
                    help="pendant la rotation : reset host+session du MAC sur le "
                         "routeur après chaque session (bascule réseau réelle)")
    ap.add_argument("--real-mac", action="store_true",
                    help="change VRAIMENT le MAC de la carte WiFi à chaque tour "
                         "(admin requis, déconnecte/reconnecte)")
    ap.add_argument("--trial", action="store_true",
                    help="clique 'Gratuit' automatiquement : login avec username=T-<MAC> "
                         "(essai gratuit MikroTik)")
    ap.add_argument("--kill-popup", action="store_true",
                    help="empêche Windows d'ouvrir la page de login pendant le run "
                         "(sonde NCSI désactivée puis restaurée à la fin, admin requis)")
    ap.add_argument("--restore-popup", action="store_true",
                    help="filet de secours : réactive la sonde Windows "
                         "(EnableActiveProbing=1) puis sort")
    args = ap.parse_args()

    # Réactivation de la sonde Windows puis sortie.
    if args.restore_popup:
        if not is_admin():
            print(f"{RED}✋ admin requis.{RESET}"); return 1
        rc, _, err = set_active_probing(1)
        print(f"{GREEN}✓ sonde Windows réactivée.{RESET}" if rc == 0
              else f"{RED}✗ {err}{RESET}")
        return 0

    # Anti-popup navigateur : mémorise l'état d'origine pour le restaurer à la fin.
    prev_probing = None
    if args.kill_popup:
        if not is_admin():
            print(f"{RED}✋ --kill-popup exige un PowerShell EN ADMINISTRATEUR.{RESET}")
            return 1
        prev_probing = get_active_probing()   # vraie valeur d'origine
        kill_portal_popup()

    # Mode action API ponctuelle : on exécute et on sort.
    if args.api_action:
        return run_api_action(args.api_action, args.mac)

    macs = [rand_mac() for _ in range(args.count)] if args.count > 0 else list(MAC_LIST)
    if not macs:
        print("Aucun MAC : remplis MAC_LIST ou utilise --count N", file=sys.stderr)
        return 1

    detector = DETECTORS[args.mode]
    session = requests.Session()

    # Mode --real-mac : garde admin + auto-réparation d'un override résiduel.
    orig_mac = None
    if args.real_mac:
        if not is_admin():
            print(f"{RED}✋ --real-mac exige un PowerShell EN ADMINISTRATEUR.{RESET}")
            return 1
        # Auto-réparation : un run précédent tué brutalement a pu laisser un MAC
        # forcé dans le registre. On le retire AVANT de lire le vrai MAC matériel,
        # sinon on sauvegarderait un MAC usurpé comme "origine".
        try:
            residual = registry_mac_override()
        except Exception as e:
            residual = ""
            log(f"{YELLOW}⚠️  clé registre non résolue ({e}){RESET}")
        if residual:
            log(f"{YELLOW}⚠️  override MAC résiduel ({residual}) d'un run "
                f"précédent -> nettoyage avant de lire le vrai MAC{RESET}")
            clear_mac_registry()
            restart_adapter()
            connect_wifi()
            wait_link()
        orig_mac = current_hw_mac()
        log(f"MAC d'origine sauvegardé : {orig_mac}")

    # Connexion API réutilisée si on doit reset sur le routeur à chaque tour.
    pool = api = None
    if args.reset_after:
        try:
            pool, api = _connect()
        except Exception as e:
            log(f"⚠️  API MikroTik injoignable ({e}) — --reset-after ignoré")

    # Statistiques agrégées.
    stats = {"tried": 0, "connected": 0, "failed": 0}
    used_macs = set()
    durations = []

    log(f"▶ Mode={args.mode}  MACs={len(macs)}  loops={args.loops or '∞'}"
        f"{'  +reset routeur' if api else ''}")
    loop = 0
    try:
        while args.loops == 0 or loop < args.loops:
            loop += 1
            # MAC frais à chaque tour (évite de réutiliser un MAC déjà limité)
            if args.count > 0:
                macs = [rand_mac() for _ in range(args.count)]
            log(f"\n═══ Tour {loop} ═══")
            for i, mac in enumerate(macs, 1):
                log(f"[{i}/{len(macs)}] MAC {mac}")
                stats["tried"] += 1
                used_macs.add(mac)
                if args.real_mac:
                    ok_mac, actual, mmsg = change_real_mac(mac)
                    if not ok_mac:
                        stats["failed"] += 1
                        log(f"    {RED}❌ changement MAC échoué — {mmsg}{RESET}")
                        time.sleep(args.delay)
                        continue
                    log(f"    {GREEN}✓ {mmsg}{RESET}")
                connected, good_user, cmsg = connect_with_variants(
                    session, mac, use_trial=args.trial, debug=args.debug)
                if not connected:
                    # PAS connecté -> rouge, on passe au MAC suivant.
                    stats["failed"] += 1
                    log(f"    {RED}❌ PAS connecté avec {mac} — {cmsg}{RESET}")
                    time.sleep(args.delay)
                    continue
                # Connecté -> vert.
                stats["connected"] += 1
                log(f"    {GREEN}✅ CONNECTÉ (username={good_user}) — {cmsg}{RESET}")
                t0 = time.monotonic()
                detector(session, mac, args.seconds)   # on "consomme" la session
                dur = time.monotonic() - t0
                if args.mode != "duration":            # en duration la durée = args.seconds
                    durations.append(dur)
                    log(f"    ⏱ session tenue {dur:.0f}s")
                if api:                                 # bascule réseau réelle
                    try:
                        api_reset(api, mac)
                    except Exception as e:
                        log(f"    {YELLOW}⚠️  reset API échoué: {e}{RESET}")
                log(f"    ↪ on change de MAC")
                time.sleep(args.delay)
    except KeyboardInterrupt:
        log("\n⏹ arrêt demandé.")
    finally:
        if pool:
            pool.disconnect()
        # Restauration du MAC d'origine (vérifiée, sans jamais crasher le finally).
        if orig_mac is not None:
            log(f"\n↩ Restauration du MAC d'origine ({orig_mac})...")
            try:
                clear_mac_registry()
                restart_adapter()
                connect_wifi()
                wait_link()
                now = current_hw_mac()
                if now.replace(":", "") == orig_mac.replace(":", ""):
                    log(f"  {GREEN}✓ MAC restauré : {now}{RESET}")
                else:
                    log(f"  {RED}✗ MAC actuel {now} ≠ origine {orig_mac} "
                        f"— à vérifier manuellement !{RESET}")
            except Exception as e:
                log(f"  {RED}✗ restauration MAC échouée : {e}{RESET}")
        # Restauration de la sonde Windows (comme le MAC : on nettoie derrière soi).
        if prev_probing is not None:
            log(f"↩ Sonde Windows restaurée (EnableActiveProbing={prev_probing}).")
            set_active_probing(prev_probing)
        # Bilan.
        avg = sum(durations) / len(durations) if durations else 0
        bilan = (f"essais={stats['tried']} connectés={stats['connected']} "
                 f"échecs={stats['failed']} MAC uniques={len(used_macs)}")
        if durations:
            bilan += (f" | durée avant coupure: moy={avg:.0f}s "
                      f"min={min(durations):.0f}s max={max(durations):.0f}s "
                      f"(n={len(durations)})")
        log(f"\n📊 Bilan : {bilan}")
    log("\n✔ Terminé.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n⏹ arrêt.")
