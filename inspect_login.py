# -*- coding: utf-8 -*-
"""
inspect_login.py — Récupère la page de login MZONE et décortique le bouton "Gratuit".

But : voir EXACTEMENT ce que le bouton "Gratuit" envoie (formulaire POST/GET, URL,
paramètres) pour pouvoir l'automatiser dans mac_rotator.py.

Lance simplement :  python inspect_login.py
Ça écrit login_page.html (HTML complet) + affiche formulaires / boutons / liens.
"""

import re
import sys
import requests

LOGIN_URL = "http://mzone.login/login"     # adapte si besoin
OUT_HTML  = "login_page.html"


def main():
    s = requests.Session()
    try:
        r = s.get(LOGIN_URL, timeout=10, allow_redirects=True)
    except requests.RequestException as e:
        print(f"ERREUR: impossible de joindre {LOGIN_URL} : {e}")
        print("Es-tu bien associé au WiFi MZONE ?")
        return 1

    html = r.text or ""
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"URL finale : {r.url}")
    print(f"HTTP {r.status_code} — {len(html)} octets écrits dans {OUT_HTML}\n")

    # ── Formulaires ─────────────────────────────────────────────
    forms = re.findall(r"<form\b[^>]*>.*?</form>", html, re.I | re.S)
    print(f"=== {len(forms)} FORMULAIRE(S) ===")
    for i, form in enumerate(forms, 1):
        head = re.match(r"<form\b[^>]*>", form, re.I)
        action = re.search(r'action\s*=\s*["\']([^"\']*)["\']', head.group(0) if head else "", re.I)
        method = re.search(r'method\s*=\s*["\']([^"\']*)["\']', head.group(0) if head else "", re.I)
        print(f"\n  [Form {i}] action={action.group(1) if action else '(même page)'} "
              f"method={method.group(1).upper() if method else 'GET'}")
        for inp in re.findall(r"<(input|button|select)\b[^>]*>", form, re.I):
            name = re.search(r'name\s*=\s*["\']([^"\']*)["\']', inp, re.I)
            val  = re.search(r'value\s*=\s*["\']([^"\']*)["\']', inp, re.I)
            typ  = re.search(r'type\s*=\s*["\']([^"\']*)["\']', inp, re.I)
            print(f"      - {typ.group(1) if typ else '?':10} "
                  f"name={name.group(1) if name else '-':15} "
                  f"value={val.group(1) if val else '-'}")

    # ── Boutons / liens contenant 'gratuit' / 'free' / 'trial' ──
    print("\n=== ÉLÉMENTS 'GRATUIT / FREE / TRIAL' ===")
    for m in re.finditer(r"<(a|button)\b[^>]*>(.*?)</\1>", html, re.I | re.S):
        text = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        blob = m.group(0)
        if re.search(r"gratuit|free|trial|essai", blob, re.I):
            href = re.search(r'href\s*=\s*["\']([^"\']*)["\']', blob, re.I)
            onclick = re.search(r'onclick\s*=\s*["\']([^"\']*)["\']', blob, re.I)
            print(f"  <{m.group(1)}> texte='{text[:40]}'")
            if href:    print(f"       href   = {href.group(1)}")
            if onclick: print(f"       onclick= {onclick.group(1)}")

    # ── URLs candidates dans le JS/HTML (login, trial, gratuit) ──
    print("\n=== URLs / chemins suspects dans la page ===")
    for u in sorted(set(re.findall(
            r'["\'`](/?[\w\-./?=&%:]*(?:login|trial|gratuit|free|connect)[\w\-./?=&%:]*)["\'`]',
            html, re.I))):
        print(f"  {u}")

    print(f"\n→ Ouvre aussi {OUT_HTML} si besoin. Colle-moi cette sortie.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
