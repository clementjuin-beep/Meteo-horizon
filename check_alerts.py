#!/usr/bin/env python3
"""Météo Horizon — alertes + récap de demain pour plusieurs villes, envoyés via ntfy.sh.
Sans dépendance externe. Dédoublonnage sans état : on relit l'historique du topic ntfy."""
import json, os, sys, time, datetime, urllib.request

TOPIC = os.environ["NTFY_TOPIC"]
NTFY = "https://ntfy.sh"
SUMMARY_HOUR = int(os.environ.get("SUMMARY_HOUR", "19"))  # heure de Paris du récap de demain
SITE = "https://clementjuin-beep.github.io/Meteo-horizon/"

# Villes surveillées : (slug, nom, latitude, longitude). Ajoutes-en ici si besoin.
CITIES = [
    ("labrede", "La Brède", 44.6814, -0.5278),
    ("paris", "Paris", 48.8566, 2.3522),
]

WMO = {0: "Ciel dégagé", 1: "Plutôt dégagé", 2: "Partiellement nuageux", 3: "Couvert",
       45: "Brouillard", 48: "Brouillard givrant", 51: "Bruine légère", 53: "Bruine", 55: "Bruine dense",
       61: "Pluie faible", 63: "Pluie", 65: "Pluie forte", 66: "Pluie verglaçante", 67: "Pluie verglaçante forte",
       71: "Neige faible", 73: "Neige", 75: "Neige forte", 77: "Grains de neige",
       80: "Averses faibles", 81: "Averses", 82: "Averses violentes", 85: "Averses de neige",
       86: "Averses de neige fortes", 95: "Orage", 96: "Orage et grêle", 99: "Orage et forte grêle"}


DIRS = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]


def dir_label(deg):
    return DIRS[round(deg / 45) % 8]


def http_text(url, data=None, tries=3):
    """Requête HTTP avec 3 tentatives (pauses de 3 s puis 8 s) pour absorber les pannes brèves."""
    last = None
    for n in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # noqa: BLE001
            last = e
            if n < tries - 1:
                time.sleep((3, 8)[n])
    raise last


def forecast(lat, lon):
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
           "&current=temperature_2m"
           "&hourly=temperature_2m,precipitation_probability,precipitation,weather_code,wind_speed_10m,wind_direction_10m,wind_gusts_10m"
           "&minutely_15=precipitation"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,uv_index_max,"
           "precipitation_sum,precipitation_probability_max,wind_gusts_10m_max,"
           "wind_speed_10m_max,wind_direction_10m_dominant,sunrise,sunset"
           "&timezone=Europe%2FParis&forecast_days=3")
    return json.loads(http_text(url))


def fmt_dur(minutes, open_end=False):
    txt = f"{minutes // 60} h{minutes % 60:02d}" if minutes >= 60 and minutes % 60 else (f"{minutes // 60} h" if minutes >= 60 else f"{minutes} min")
    return ("au moins " if open_end else "environ ") + txt


def rain_soon(m, now):
    """Pluie qui DÉMARRE dans l'heure (modèle AROME au quart d'heure). None si rien à signaler,
    ou s'il pleut déjà (inutile de prévenir). Retourne minutes, heure, durée, intensité."""
    times, vals = m.get("time") or [], m.get("precipitation") or []
    i0 = next((k for k, t in enumerate(times) if t >= now), None)
    if i0 is None:
        return None
    steps = []
    for v in vals[i0:i0 + 8]:                     # 2 h à venir
        if v is None:
            break
        steps.append(v)
    if len(steps) < 4:
        return None
    wet = [v >= 0.1 for v in steps]
    if wet[0] or not any(wet):
        return None
    start = wet.index(True)
    if start > 4:                                 # au-delà d'1 h : trop tôt pour alerter
        return None
    last = start
    while last + 1 < len(wet) and (wet[last + 1] or (last + 2 < len(wet) and wet[last + 2])):
        last += 1
    while not wet[last]:
        last -= 1
    if sum(steps[start:last + 1]) < 0.3:          # simple bruine négligeable
        return None
    mx = max(steps[start:last + 1])
    return {"minutes": start * 15, "at": times[i0 + start][11:16], "dur": (last - start + 1) * 15,
            "open_end": last == len(steps) - 1,
            "intensity": "forte" if mx >= 1.5 else "modérée" if mx >= 0.5 else "faible"}


def compute_alerts(slug, name, d):
    now = d["current"]["time"]                      # ex. 2026-11-26T14:45
    h = d["hourly"]
    i = next((k for k, t in enumerate(h["time"]) if t >= now[:13]), 0)
    day, hour = now[:10], int(now[11:13])
    out = []

    ev = rain_soon(d["minutely_15"], now) if d.get("minutely_15") else None
    if d.get("minutely_15"):
        if ev:
            out.append((f"{slug}-rain-{day}-{int(ev['at'][:2]) // 3}", "🌧️ Pluie imminente",
                        f"Pluie {ev['intensity']} dans ~{ev['minutes']} min (vers {ev['at']}), "
                        f"{fmt_dur(ev['dur'], ev['open_end'])} à {name}.", 3))
    else:                                         # repli hors zone AROME : prévision horaire
        rain, pop = h["precipitation"][i] or 0, h["precipitation_probability"][i] or 0
        if rain >= 0.3 or pop >= 70:
            out.append((f"{slug}-rain1h-{day}-{hour // 3}", "🌧️ Pluie attendue dans l'heure",
                        f"{rain:.1f} mm, prob. {pop} % à {name}.", 3))

    tmin1 = d["daily"]["temperature_2m_min"][1]
    if tmin1 is not None and tmin1 <= 0:
        out.append((f"{slug}-frost-{day}", "❄️ Gel prévu demain matin",
                    f"Minimale de {round(tmin1)} °C demain à {name}.", 4))

    if any(c in (95, 96, 99) for c in h["weather_code"][i:i + 12]):
        out.append((f"{slug}-storm-{day}", "⛈️ Risque d'orage",
                    f"Épisode orageux prévu dans les 12 h à {name}.", 4))

    g12 = h["wind_gusts_10m"][i:i + 12]
    gust = max(g12)
    k = g12.index(gust)
    peak_h = h["time"][i + k][11:16]
    peak_dir = dir_label(h["wind_direction_10m"][i + k])
    w12 = h["wind_speed_10m"][i:i + 12]
    if gust >= 60:
        title = "🌪️ Tempête violente" if gust >= 100 else "🌪️ Tempête" if gust >= 80 else "💨 Fortes rafales"
        tip = " Mets le mobilier extérieur à l'abri." if gust >= 80 else ""
        out.append((f"{slug}-wind-{day}", title,
                    f"Rafales jusqu'à {round(gust)} km/h vers {peak_h} (vent de {peak_dir}) à {name}.{tip}", 4))
    elif sum(1 for v in w12 if v >= 40) >= 3:
        out.append((f"{slug}-windsust-{day}", "🌬️ Vent soutenu",
                    f"Vent moyen jusqu'à {round(max(w12))} km/h pendant plusieurs heures à {name}.", 3))

    tmax0, tmin0 = d["daily"]["temperature_2m_max"][0], d["daily"]["temperature_2m_min"][0]
    if tmax0 >= 33:
        out.append((f"{slug}-heat-{day}", "🌡️ Pic de chaleur", f"Max de {round(tmax0)} °C aujourd'hui à {name}.", 4))
    elif tmin0 <= -3:
        out.append((f"{slug}-cold-{day}", "🥶 Grand froid", f"Min de {round(tmin0)} °C aujourd'hui à {name}.", 4))

    uv = d["daily"]["uv_index_max"][0]
    if uv is not None and uv >= 6:
        out.append((f"{slug}-uv-{day}", f"☀️ Indice UV élevé ({uv:.1f})",
                    f"Protection solaire recommandée à {name}.", 3))
    return out


def rain_windows(d, day_idx=1, h_from=6, h_to=23):
    """Plages horaires de pluie pour un jour donné, ex. ['8h-11h', '17h-18h']."""
    h = d["hourly"]
    base = day_idx * 24
    wet = []
    for hr in range(h_from, h_to):
        mm = h["precipitation"][base + hr] or 0
        if mm >= 0.2:
            wet.append(hr)
    if not wet:
        return []
    groups, start, prev = [], wet[0], wet[0]
    for hr in wet[1:]:
        if hr - prev <= 2:          # une heure sèche isolée ne coupe pas l'épisode
            prev = hr
            continue
        groups.append((start, prev))
        start = prev = hr
    groups.append((start, prev))
    return [f"{a}h-{b + 1}h" if b > a else f"vers {a}h" for a, b in groups[:3]]


def advice(d, day_idx=1):
    """Une phrase d'action, par ordre de priorité."""
    dl, h = d["daily"], d["hourly"]
    codes = h["weather_code"][day_idx * 24:(day_idx + 1) * 24]
    rain = dl["precipitation_sum"][day_idx] or 0
    gust = dl["wind_gusts_10m_max"][day_idx] or 0
    tmin, tmax = dl["temperature_2m_min"][day_idx], dl["temperature_2m_max"][day_idx]
    uv = dl["uv_index_max"][day_idx] or 0
    if any(c in (95, 96, 99) for c in codes):
        return "Orage possible : évite les sorties en extérieur et le vélo."
    if gust >= 80:
        return "Vent violent : rentre le mobilier extérieur, prudence sur la route."
    if tmin <= 0:
        return "Gel : prévois de quoi dégivrer, route glissante possible."
    if rain >= 5:
        return "Prends un parapluie (ou un imperméable)."
    if rain >= 0.5:
        return "Quelques averses : prévois une veste de pluie."
    if gust >= 60:
        return "Rafales fortes : prudence à vélo et sur la route."
    if tmax >= 30:
        return "Forte chaleur : hydrate-toi et évite les efforts aux heures chaudes."
    if tmax <= 5:
        return "Journée froide : couvre-toi bien."
    if uv >= 6:
        return "UV élevés : crème solaire recommandée."
    return "Rien de particulier, belle journée en vue."


STRICT = dict(precip=0.1, pop=30, wind=25, gust=40, tmin=5, tmax=28)
RELAXED = dict(precip=0.3, pop=50, wind=35, gust=55, tmin=0, tmax=33)


def best_slot(d, day_idx=1, from_hour=0):
    """Meilleure plage (≥ 2 h, de jour) pour sortir : sec, peu de vent, température correcte.
    Retourne (start, end, texte, parfait) ou None."""
    h, dl = d["hourly"], d["daily"]
    base = day_idx * 24
    sr_h, sr_m = int(dl["sunrise"][day_idx][11:13]), int(dl["sunrise"][day_idx][14:16])
    lo = max(7, sr_h + (1 if sr_m else 0), from_hour)   # on commence à l'heure pleine suivant le lever
    hi = min(21, int(dl["sunset"][day_idx][11:13]))
    for perfect, c in ((True, STRICT), (False, RELAXED)):
        runs, cur = [], []
        for hr in range(lo, hi):
            i = base + hr
            ok = ((h["precipitation"][i] or 0) <= c["precip"]
                  and (h["precipitation_probability"][i] or 0) <= c["pop"]
                  and (h["wind_speed_10m"][i] or 0) <= c["wind"]
                  and (h["wind_gusts_10m"][i] or 0) <= c["gust"]
                  and c["tmin"] <= h["temperature_2m"][i] <= c["tmax"])
            if ok:
                cur.append(hr)
            else:
                if cur:
                    runs.append(cur)
                cur = []
        if cur:
            runs.append(cur)
        runs = [r for r in runs if len(r) >= 2]
        if runs:
            def avg(key, r):
                return sum((h[key][base + x] or 0) for x in r) / len(r)
            r = max(runs, key=lambda r: (len(r), -avg("precipitation_probability", r)))
            rain = sum((h["precipitation"][base + x] or 0) for x in r)
            wind = avg("wind_speed_10m", r)
            txt = (("sec" if rain < 0.2 else "quelques gouttes possibles") + f", {round(avg('temperature_2m', r))}°, "
                   + ("vent faible" if wind < 15 else "vent modéré"))
            return r[0], r[-1] + 1, txt, perfect
    return None


def slot_line(d, day_idx=1, from_hour=0):
    b = best_slot(d, day_idx, from_hour)
    if not b:
        return "🕑 Pas de créneau vraiment agréable"
    a, e, txt, perfect = b
    return f"{'⭐ Meilleur créneau' if perfect else '🕑 Créneau le moins mauvais'} : {a}h-{e}h ({txt})"


def tomorrow_block(name, d):
    dl = d["daily"]
    desc = WMO.get(dl["weather_code"][1], "Temps variable")
    tmin, tmax = round(dl["temperature_2m_min"][1]), round(dl["temperature_2m_max"][1])
    rain = dl["precipitation_sum"][1] or 0
    gust, uv = round(dl["wind_gusts_10m_max"][1] or 0), dl["uv_index_max"][1] or 0
    wind, wdir = round(dl["wind_speed_10m_max"][1] or 0), dir_label(dl["wind_direction_10m_dominant"][1] or 0)
    wins = rain_windows(d)
    rain_line = f"🌧️ Pluie {' puis '.join(wins)} ({rain:.1f} mm)" if wins and rain >= 0.2 else "☂️ Pas de pluie"
    flag = " ⚠️" if gust >= 60 else ""
    return (f"📍 {name} : {desc}, {tmin}° / {tmax}°\n"
            f"   {rain_line}\n"
            f"   💨 {wdir} {wind} km/h, rafales {gust} km/h{flag} · UV {uv:.0f}\n"
            f"   {slot_line(d)}\n"
            f"   👉 {advice(d)}")


def already_sent():
    """Clés déjà envoyées sur les 24 dernières heures (lues dans l'historique ntfy)."""
    try:
        raw = http_text(f"{NTFY}/{TOPIC}/json?poll=1&since=24h")
    except Exception as e:
        print("Lecture historique impossible:", e)
        return set()
    keys = set()
    for line in raw.splitlines():
        try:
            keys.update(json.loads(line).get("tags", []))
        except ValueError:
            continue
    return keys


def publish(title, message, key, priority):
    payload = {"topic": TOPIC, "title": title, "message": message,
               "tags": [key], "priority": priority, "click": SITE}
    http_text(NTFY, json.dumps(payload).encode("utf-8"))
    print("envoyée:", key)


def notify_failure(msg):
    """Prévient sur ntfy (au plus une fois toutes les 6 h) quand le robot est en erreur."""
    now = datetime.datetime.now(datetime.timezone.utc)
    key = f"robot-error-{now:%Y-%m-%d}-{now.hour // 6}"
    try:
        if key in already_sent():
            return
        publish("⚠️ Robot météo en erreur", f"{msg[:300]}\nVérifie l'onglet Actions du dépôt GitHub.", key, 3)
    except Exception as e:  # noqa: BLE001
        print("Notification d'erreur impossible:", e)


def main():
    sent = already_sent()
    data, errors = {}, []
    for slug, name, lat, lon in CITIES:
        try:
            data[slug] = forecast(lat, lon)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name} : {e}")
            continue
        alerts = compute_alerts(slug, name, data[slug])
        if not alerts:
            print(f"{name} : aucune alerte active.")
        for key, title, body, prio in alerts:
            if key in sent:
                print("déjà envoyée:", key)
            else:
                publish(f"{title} ({name})", body, key, prio)

    # Récap de demain (toutes les villes disponibles dans une seule notification), une fois par soir
    if data:
        first = next(iter(data.values()))
        if SUMMARY_HOUR <= int(first["current"]["time"][11:13]) < 23:
            key = f"tomorrow-{first['daily']['time'][1]}"
            if key in sent:
                print("récap déjà envoyé:", key)
            else:
                body = "\n\n".join(tomorrow_block(name, data[slug]) for slug, name, _, _ in CITIES if slug in data)
                publish("📅 Météo de demain", body, key, 3)

    if errors:
        raise RuntimeError(" | ".join(errors))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("ERREUR:", e)
        notify_failure(str(e))
        sys.exit(1)
