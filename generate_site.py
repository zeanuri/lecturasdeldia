#!/usr/bin/env python3
"""
Static site generator for lecturasdeldia.org (ES + EU bilingual).

Spanish version is rendered into site/, Basque into site/eu/. Both
share the same domain (lecturasdeldia.org via CNAME) and live under
the same GitHub Pages deployment.

Usage: python generate_site.py [YYYY-MM-DD]
"""

import email.utils
import json
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from xml.sax.saxutils import escape as xml_escape

from jinja2 import Environment, FileSystemLoader

import liturgia
from i18n import COLOR_CSS, get as get_i18n, localize_day_name
from book_abbr_eu import localize_cita, localize_cita_full
from book_codex import (
    CANONICAL_BOOKS_ES,
    DISPLAY_NAMES_ES,
    DISPLAY_NAMES_EU,
    SLUGS,
    SLUGS_EU,
    clean_cita,
    parse_book,
    slug_for,
    walk_citas,
)
from context_labels import (
    CATEGORY_LABELS, calendar_key_label, formulario_label, ritual_title,
)
from liturgical_names_eu import (
    localize_name as localize_liturgical_name,
    localize_memorial,
    localize_season,
    localize_rank,
    localize_sunday_cycle,
    localize_weekday_cycle,
)

# ── Paths ──────────────────────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
TEMPLATES_DIR = ROOT / "templates"
ASSETS_DIR = ROOT / "assets"
DEFAULT_OUTDIR = ROOT / "site"

# Per-language sub-path under the site root.
LANG_ROOT = {"es": "/", "eu": "/eu/"}

# Static (non-date) routes: ES path -> EU path.
STATIC_ROUTE_MAP = {
    "/": "/eu/",
    "/buscar/": "/eu/bilatu/",
}

# El sitio es de la Conferencia Episcopal Espanola: "hoy" es hoy en Madrid. Los
# runners de GitHub van en UTC, asi que `date.today()` daba el dia ANTERIOR en
# cualquier build lanzado entre la medianoche de Madrid y la de UTC — y la
# portada es HTML estatico, de modo que el error se queda publicado.
TZ_SITIO = ZoneInfo("Europe/Madrid")


def hoy_local() -> date:
    return datetime.now(TZ_SITIO).date()


# Day pages kept behind today. The cumulative archive from 2026-03-10 (commit
# 4763e73) was dropped on 2026-10-24 by decision of the owner: each build
# regenerates only today-30..today+365; older dates fall to the 404 page.
DAYS_BACK = 30

# Dated pages listed in the sitemap: a short window around today. Pages outside
# it still exist and stay linked — they just don't ask Google for crawl budget.
SITEMAP_DAYS_BACK = 7
SITEMAP_DAYS_FORWARD = 30


# ── Loading ────────────────────────────────────────────────────────────────────

def load_leccionarios():
    """Load both ES and EU lectionaries.

    The Spanish cache is also injected as the global `liturgia._leccionario_cache`
    so any code path that calls `lookup_readings(result)` without a cache argument
    keeps the previous behaviour.
    """
    es_path = DATA_DIR / "Leccionario_CL.json"
    with open(es_path, "r", encoding="utf-8") as f:
        es = json.load(f)
    liturgia._leccionario_cache = es

    eu_path = DATA_DIR / "Lezionarioa_CL.json"
    eu = None
    if eu_path.exists():
        with open(eu_path, "r", encoding="utf-8") as f:
            eu = json.load(f)

    return {"es": es, "eu": eu}


def load_templates(templates_dir=None):
    if templates_dir is None:
        templates_dir = TEMPLATES_DIR
    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=True,
    )
    env.globals["cache_bust"] = int(hoy_local().strftime("%Y%m%d"))
    # dateModified real del JSON-LD: el sitio entero se regenera en cada build
    # (cron nocturno), y esa es la frescura que un motor debe ver — no la fecha
    # litúrgica de la página. build_site() lo pisa con su `today` explícito.
    env.globals["build_date"] = hoy_local().isoformat()
    return env


# ── URL helpers ────────────────────────────────────────────────────────────────

def page_urls(es_path: str, lang: str) -> dict:
    """Compute the bilingual URL bundle for a given canonical ES path."""
    eu_path = STATIC_ROUTE_MAP.get(es_path)
    if eu_path is None:
        # Date page or other passthrough: prefix with /eu.
        eu_path = "/eu" + es_path
    return {
        "canonical_es": es_path,
        "canonical_eu": eu_path,
        "canonical_self": es_path if lang == "es" else eu_path,
        "toggle_url_es": es_path,
        "toggle_url_eu": eu_path,
    }


# ── Day data ───────────────────────────────────────────────────────────────────

# Orden de la página del día. Cuando el leccionario da dos lecturas a elegir, la
# segunda («opción 2») vive en `<ranura>_alt` y va justo detrás de la suya.
DAY_SLOTS = ("primera", "primera_alt", "salmo", "salmo_alt", "segunda", "segunda_alt",
             "evangelio", "evangelio_alt")


def _slot_present(source, key):
    """La ranura tiene lectura; una alternativa solo cuenta si está su principal."""
    if not isinstance(source, dict):
        return False
    if key.endswith("_alt") and not _slot_present(source, key[:-4]):
        return False
    value = source.get(key)
    return isinstance(value, dict) and bool(value)


def _build_readings_es(readings_raw, i18n):
    reading_labels = i18n["READING_LABELS"]
    out = []
    if not readings_raw:
        return out

    if "vigilia_lecturas" in readings_raw:
        for i, lec in enumerate(readings_raw["vigilia_lecturas"], 1):
            p = lec.get("primera", {})
            if isinstance(p, dict) and p.get("texto"):
                out.append({
                    "key": f"lectura_{i}",
                    "label": i18n["vigilia_lectura_format"].format(n=i),
                    "cita": p.get("cita", ""),
                    "titulo": p.get("titulo", ""),
                    "texto": p.get("texto", ""),
                    "antifona": "",
                    "empty": False,
                })
            s = lec.get("salmo", {})
            if isinstance(s, dict) and s.get("texto"):
                is_psalm = "Sal" in s.get("cita", "")
                out.append({
                    "key": f"salmo_{i}",
                    "label": i18n["vigilia_salmo"] if is_psalm else i18n["vigilia_cantico"],
                    "cita": s.get("cita", ""),
                    "titulo": "",
                    "texto": s.get("texto", ""),
                    "antifona": s.get("antifona", ""),
                    "empty": False,
                })

    for key in DAY_SLOTS:
        if not _slot_present(readings_raw, key):
            continue
        r = readings_raw[key]
        label = reading_labels.get(key, key)
        if key == "segunda" and "vigilia_lecturas" in readings_raw:
            label = i18n["vigilia_epistola"]
        out.append({
            "key": key,
            "label": label,
            "cita": r.get("cita", ""),
            "titulo": r.get("titulo", ""),
            "texto": r.get("texto", ""),
            "antifona": r.get("antifona", ""),
            "empty": False,
        })

    return out


def _build_readings_eu(readings_raw, es_readings_raw, result, i18n, d):
    """For Basque, emit the SAME slots the Spanish page emits; mark empties so
    the template renders the 'no official Basque translation' notice with a
    link to the ES page.

    Which slots exist is read from the lectionary, never predicted from the
    rank of the day. It used to be `is_sunday or rank in ("Solemnidad",
    "Fiesta")`, and that guess is wrong in both directions: there are Feasts
    WITH a second reading (Transfiguration, Holy Family, Presentation) and
    Solemnities WITHOUT one (the six days of the Easter Octave), and Ash
    Wednesday has one while being neither. In 2026 that meant 25 days opening
    an empty "Bigarren Irakurgaia" promising a pending translation of a
    reading that does not exist, plus Ash Wednesday hiding a real one.

    Biblical citations (cita) are language-neutral — when missing in the EU
    lectionary we fall back to the ES one. We DO NOT fall back on `titulo`,
    `texto` or `antifona`: those are translated content and copying Spanish
    would violate no_translation_policy.

    Vigilia Pascual gets the same 7 OT readings + 7 psalms + epistle + gospel
    sequence as the ES rendering, with each slot independently marked empty.
    """
    reading_labels = i18n["READING_LABELS"]
    raw = readings_raw or {}
    es_raw = es_readings_raw or {}
    es_url = f"/{d.year:04d}/{d.month:02d}/{d.day:02d}/"

    def _es_cita_from(es_dict, key):
        ref = es_dict.get(key) if isinstance(es_dict, dict) else None
        return ref.get("cita", "") if isinstance(ref, dict) else ""

    def _emit(key, label, eu_dict, es_dict_for_cita):
        es_cita = _es_cita_from(es_dict_for_cita, key)
        r = eu_dict.get(key) if isinstance(eu_dict, dict) else None
        if isinstance(r, dict) and not liturgia.is_empty_reading(r):
            cita = r.get("cita") or es_cita
            return {
                "key": key,
                "label": label,
                "cita": localize_cita(cita, "eu"),
                "titulo": r.get("titulo", ""),
                "texto": r.get("texto", ""),
                "antifona": r.get("antifona", ""),
                "empty": False,
            }
        return {
            "key": key,
            "label": label,
            "cita": localize_cita(es_cita, "eu"),
            "titulo": "",
            "texto": "",
            "antifona": "",
            "empty": True,
            "es_url": es_url,
        }

    out = []

    # Vigilia Pascual: 7 OT readings + 7 psalms + epistle + gospel
    if "vigilia_lecturas" in raw or "vigilia_lecturas" in es_raw:
        eu_lecturas = raw.get("vigilia_lecturas") or [{}] * 7
        es_lecturas = es_raw.get("vigilia_lecturas") or [{}] * 7
        for i in range(7):
            eu_lec = eu_lecturas[i] if i < len(eu_lecturas) else {}
            es_lec = es_lecturas[i] if i < len(es_lecturas) else {}
            out.append(_emit(
                "primera",
                i18n["vigilia_lectura_format"].format(n=i + 1),
                eu_lec, es_lec,
            ) | {"key": f"lectura_{i + 1}"})
            # Psalm: ES sometimes uses "Cantico" instead of psalm — detect from ES cita.
            es_psalm_cita = _es_cita_from(es_lec, "salmo")
            label_psalm = (i18n["vigilia_salmo"] if "Sal" in es_psalm_cita
                           else i18n["vigilia_cantico"])
            out.append(_emit("salmo", label_psalm, eu_lec, es_lec)
                       | {"key": f"salmo_{i + 1}"})

        # Post-epistle psalm (Sal 117) + Epistle (Romans) + Gospel from the
        # top-level vigilia_pascual entry. Order matches ES rendering.
        out.append(_emit("salmo", reading_labels.get("salmo", "salmo"), raw, es_raw))
        out.append(_emit("segunda", i18n["vigilia_epistola"], raw, es_raw))
        out.append(_emit("evangelio", reading_labels.get("evangelio", "evangelio"),
                         raw, es_raw))
        return out

    # Ordinary day: exactly the slots the ES page emits, same order and same
    # presence test as `_build_readings_es` (a truthy dict). The EU lectionary
    # joins the union so a slot it has and ES lacks is not dropped either.
    expected = [k for k in DAY_SLOTS
                if _slot_present(es_raw, k) or _slot_present(raw, k)]

    for key in expected:
        out.append(_emit(key, reading_labels.get(key, key), raw, es_raw))
    return out


def get_day_data(d: date, lang: str, lectionaries: dict) -> dict:
    """Get liturgical info + readings for a date in the requested language."""
    i18n = get_i18n(lang)

    result = liturgia.calculate(d)
    cache = lectionaries.get(lang)
    readings_raw = liturgia.lookup_readings(result, cache=cache)

    day_name_es = result.get("day_name", "")
    day_name = localize_day_name(day_name_es, lang)
    month_name = i18n["month_names"][d.month - 1]
    fecha_larga = i18n["fecha_larga_format"].format(
        day_name=day_name, day=d.day, month=month_name, year=d.year,
    )

    color = result.get("color", "")
    color_css = COLOR_CSS.get(color, "white")

    if lang == "es":
        readings = _build_readings_es(readings_raw, i18n)
    else:
        # Citations are language-neutral; fall back to ES cache for cita-only fields.
        es_readings_raw = liturgia.lookup_readings(result, cache=lectionaries.get("es"))
        readings = _build_readings_eu(readings_raw, es_readings_raw, result, i18n, d)

    aclamacion = {}
    if readings_raw:
        acl = readings_raw.get("aclamacion")
        if isinstance(acl, dict) and acl.get("texto"):
            cita = acl.get("cita", "")
            if not cita and lang == "eu":
                # Pull cita from ES cache (citas are language-neutral references).
                es_acl = (liturgia.lookup_readings(result, cache=lectionaries.get("es")) or {}).get("aclamacion") or {}
                cita = es_acl.get("cita", "")
            aclamacion = {
                "tipo": acl.get("tipo", "aleluya"),
                "texto": acl.get("texto", ""),
                "cita": localize_cita(cita, lang),
            }

    # Saint's proper readings (alternative for memorias)
    saint_readings = []
    memorial = result.get("memorial", "")
    if memorial and result.get("readings_source") == "feriales":
        santos_key = f"{d.month:02d}-{d.day:02d}"
        lec = cache or {}
        santo = (lec.get("santos") or {}).get(santos_key, {})
        has_full_readings = santo and all(
            isinstance(santo.get(k), dict) and santo.get(k, {}).get("texto")
            for k in ("primera", "salmo", "evangelio")
        )
        if has_full_readings:
            for key in DAY_SLOTS:
                r = santo.get(key)
                if not r or not isinstance(r, dict) or not r.get("texto"):
                    continue
                saint_readings.append({
                    "key": key,
                    "label": i18n["READING_LABELS"].get(key, key),
                    "cita": r.get("cita", ""),
                    "titulo": r.get("titulo", ""),
                    "texto": r.get("texto", ""),
                    "antifona": r.get("antifona", ""),
                    "empty": False,
                })

    # Internal link to the gospel's book page in /libros/ — moves authority to
    # the long-tail. Derive the book from the language-neutral ES cita (EU citas
    # are localized, and parse_book only knows ES book variants).
    es_source = readings_raw if lang == "es" else es_readings_raw
    gospel = (es_source or {}).get("evangelio") if isinstance(es_source, dict) else None
    gospel_cita = gospel.get("cita", "") if isinstance(gospel, dict) else ""
    gospel_book = None
    book_code = parse_book(gospel_cita)
    if book_code:
        book_slug = slug_for(book_code, lang)
        if book_slug:
            folder = "eu/liburuak" if lang == "eu" else "libros"
            book_name = (DISPLAY_NAMES_EU if lang == "eu" else DISPLAY_NAMES_ES).get(book_code, book_code)
            gospel_book = {"url": f"/{folder}/{book_slug}/", "name": book_name}

    fecha_corta = f"{d.day}/{d.month}/{d.year}"

    name_es = result.get("name", "")
    rank_es = result.get("rank", "")
    season_es = result.get("season", "")
    sunday_cycle_es = result.get("sunday_cycle", "")
    weekday_cycle_es = result.get("weekday_cycle", "")
    memorial_rank_es = result.get("memorial_rank", "")

    memorial_es = result.get("memorial", "")

    if lang == "eu":
        name_out = localize_liturgical_name(name_es, "eu")
        rank_out = localize_rank(rank_es, "eu")
        season_out = localize_season(season_es, "eu")
        sunday_cycle_out = localize_sunday_cycle(sunday_cycle_es, "eu")
        weekday_cycle_out = localize_weekday_cycle(weekday_cycle_es, "eu")
        memorial_rank_out = localize_rank(memorial_rank_es, "eu")
        memorial_out = localize_memorial(memorial_es, "eu")
    else:
        name_out = name_es
        rank_out = rank_es
        season_out = season_es
        sunday_cycle_out = sunday_cycle_es
        weekday_cycle_out = weekday_cycle_es
        memorial_rank_out = memorial_rank_es
        memorial_out = memorial_es

    # Título SEO: en una feria con memoria obligatoria la gente busca el santo
    # («lecturas Virgen del Rosario»), no «miércoles de la XXVII semana».
    title_name = memorial_out if (memorial_out and rank_es == "Feria"
                                  and memorial_rank_es == "Memoria Obligatoria") else name_out

    return {
        "date": result.get("date", d.isoformat()),
        "date_iso": d.isoformat(),
        "day_name": day_name,
        "fecha_corta": fecha_corta,
        "fecha_larga": fecha_larga,
        "name": name_out,
        "title_name": title_name,
        "rank": rank_out,
        "season": season_out,
        "color": color,
        "color_css": color_css,
        "sunday_cycle": sunday_cycle_out,
        "weekday_cycle": weekday_cycle_out,
        "memorial": memorial_out,
        "memorial_rank": memorial_rank_out,
        "memorial_note": result.get("memorial_note", ""),
        "readings_source": result.get("readings_source", ""),
        "readings": readings,
        "aclamacion": aclamacion,
        "saint_readings": saint_readings,
        "gospel_book": gospel_book,
    }


def format_prev_next(d: date, i18n: dict) -> str:
    return i18n["prev_next_format"].format(
        day=d.day, month_abbr=i18n["month_abbr"][d.month - 1],
    )


# ── Page generators ────────────────────────────────────────────────────────────

def generate_day(d, prev_d, next_d, outdir, templates, lang, lectionaries,
                 rango=None) -> dict:
    """Render a day page into the language-specific outdir.

    `rango` es (primer_dia, ultimo_dia) del build. Fuera de el la pagina no
    existe, asi que la flecha correspondiente se omite: sin esto, el primer y
    el ultimo dia de cada idioma enlazaban a un 404.
    """
    i18n = get_i18n(lang)
    day_data = get_day_data(d, lang, lectionaries)

    es_path = f"/{d.year:04d}/{d.month:02d}/{d.day:02d}/"
    urls = page_urls(es_path, lang)

    prefix = "eu/" if lang == "eu" else ""
    primero, ultimo = rango if rango else (None, None)
    hay_prev = primero is None or prev_d >= primero
    hay_next = ultimo is None or next_d <= ultimo
    prev_url = (f"{prefix}{prev_d.year}/{prev_d.month:02d}/{prev_d.day:02d}"
                if hay_prev else "")
    next_url = (f"{prefix}{next_d.year}/{next_d.month:02d}/{next_d.day:02d}"
                if hay_next else "")
    prev_label = format_prev_next(prev_d, i18n) if hay_prev else ""
    next_label = format_prev_next(next_d, i18n) if hay_next else ""

    template = templates.get_template("dia.html")
    html = template.render(
        day=day_data,
        prev_url=prev_url,
        next_url=next_url,
        prev_label=prev_label,
        next_label=next_label,
        i18n=i18n,
        lang=lang,
        **urls,
    )

    day_dir = Path(outdir) / f"{d.year}" / f"{d.month:02d}" / f"{d.day:02d}"
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / "index.html").write_text(html, encoding="utf-8")

    return day_data


def generate_home(today, outdir, templates, lectionaries, lang="es"):
    """Render today's readings as a language root (/ for ES, /eu/ for EU).

    Both roots are real, self-canonical pages: the domain's main URLs
    accumulate authority and can rank for evergreen queries, while dated pages
    remain the archive.

    The EU root was a redirect stub (index_redirect.html) until 2026-08-23. It
    emitted no <link> tags, so it could not return the hreflang declaration
    that / made about it — and search engines discard a non-reciprocal hreflang
    pair whole, which left the homepage with no Basque alternate at all. Making
    it a real page is what closes the pair.
    """
    i18n = get_i18n(lang)
    day_data = get_day_data(today, lang, lectionaries)
    prev_d = today - timedelta(days=1)
    next_d = today + timedelta(days=1)

    template = templates.get_template("dia.html")
    html = template.render(
        day=day_data,
        prev_url=f"{prev_d.year}/{prev_d.month:02d}/{prev_d.day:02d}",
        next_url=f"{next_d.year}/{next_d.month:02d}/{next_d.day:02d}",
        prev_label=format_prev_next(prev_d, i18n),
        next_label=format_prev_next(next_d, i18n),
        i18n=i18n,
        lang=lang,
        is_home=True,
        **page_urls("/", lang),
    )

    Path(outdir).mkdir(parents=True, exist_ok=True)
    (Path(outdir) / "index.html").write_text(html, encoding="utf-8")


def _next_sunday(today):
    """Return the date of the Sunday to feature on /domingo/.

    /domingo/ is an evergreen landing for the *upcoming* Sunday's Mass
    readings — people prepare the Sunday liturgy during the week, so between
    Monday and Saturday the page should already show next Sunday. This helper
    owns the one judgment call: which Sunday to feature given today's date
    (in particular, what to do when today *is* Sunday).

    Convention: date.weekday() → Monday=0 .. Saturday=5 .. Sunday=6.
    Must return a datetime.date within the generated range (±365 days).

    Rule (user decision): on Sunday, feature *this* Sunday, not next week —
    so the modulo-7 offset (0 on Sunday) is exactly what we want.
    """
    return today + timedelta(days=(6 - today.weekday()) % 7)


def generate_domingo(today, outdir, templates, lectionaries):
    """Render the upcoming Sunday's readings as an evergreen ES landing page.

    Mirrors generate_home but is self-canonical to /domingo/ and targets
    dominical queries ('evangelio del domingo', 'lecturas del domingo').
    ES-only, like the home page and /acerca/ (EU keeps its redirect root).
    """
    lang = "es"
    i18n = get_i18n(lang)
    sunday = _next_sunday(today)
    day_data = get_day_data(sunday, lang, lectionaries)
    prev_d = sunday - timedelta(days=1)
    next_d = sunday + timedelta(days=1)

    template = templates.get_template("dia.html")
    html = template.render(
        day=day_data,
        prev_url=f"{prev_d.year}/{prev_d.month:02d}/{prev_d.day:02d}",
        next_url=f"{next_d.year}/{next_d.month:02d}/{next_d.day:02d}",
        prev_label=format_prev_next(prev_d, i18n),
        next_label=format_prev_next(next_d, i18n),
        i18n=i18n,
        lang=lang,
        is_sunday=True,
        canonical_es=None,
        canonical_eu=None,
        canonical_self="/domingo/",
        toggle_url_es="/domingo/",
        toggle_url_eu="/eu/",
    )

    target = Path(outdir) / "domingo"
    target.mkdir(parents=True, exist_ok=True)
    (target / "index.html").write_text(html, encoding="utf-8")


# ── Liturgical calendar page (ES-only) ──────────────────────────────────────────

_MONTH_ABBR_ES = ["ene", "feb", "mar", "abr", "may", "jun",
                  "jul", "ago", "sep", "oct", "nov", "dic"]


def _fmt_cal(d: date, with_year: bool = True) -> str:
    s = f"{d.day} {_MONTH_ABBR_ES[d.month - 1]}"
    return f"{s} {d.year}" if with_year else s


def _liturgical_year_of(d: date) -> int:
    """Advent year of the liturgical year containing d (LY starts at Advent)."""
    return d.year if d >= liturgia.advent_start(d.year) else d.year - 1


def _season_blocks(advent_year: int) -> list[dict]:
    """Six season spans of the liturgical year that opens at Advent `advent_year`.
    Boundaries are computed, never hard-coded — liturgy is exact."""
    ay = advent_year
    adv = liturgia.advent_start(ay)
    nav = date(ay, 12, 25)
    bap = liturgia.baptism_of_lord(ay + 1)          # closes Christmas
    e = liturgia.easter(ay + 1)
    ash = e - timedelta(days=46)                     # Ash Wednesday
    triduo = e - timedelta(days=3)                   # Holy Thursday
    pent = e + timedelta(days=49)                    # Pentecost closes Easter
    adv_next = liturgia.advent_start(ay + 1)
    spans = [
        ("Adviento", adv, nav - timedelta(days=1)),
        ("Navidad", nav, bap),
        ("Tiempo Ordinario (I)", bap + timedelta(days=1), ash - timedelta(days=1)),
        ("Cuaresma", ash, triduo - timedelta(days=1)),
        ("Triduo Pascual y Pascua", triduo, pent),
        ("Tiempo Ordinario (II)", pent + timedelta(days=1), adv_next - timedelta(days=1)),
    ]
    return [{"name": n, "start": _fmt_cal(a), "end": _fmt_cal(b)} for n, a, b in spans]


def _ferial_cycle(advent_year: int) -> str:
    """Año I/II — read from the first weekday that carries a ferial cycle
    (Sundays blank it), scanning forward from the end of Christmas."""
    d = liturgia.baptism_of_lord(advent_year + 1) + timedelta(days=1)
    for _ in range(20):
        wc = liturgia.calculate(d).get("weekday_cycle", "")
        if wc:
            return wc.replace("Año ", "").replace("Ano ", "")
        d += timedelta(days=1)
    return ""


def _year_block(advent_year: int) -> dict:
    sun = liturgia.calculate(liturgia.advent_start(advent_year)).get("sunday_cycle", "").replace("Ciclo ", "")
    return {
        "label": f"{advent_year}-{advent_year + 1}",
        "sunday_cycle": sun,
        "ferial_cycle": _ferial_cycle(advent_year),
        "seasons": _season_blocks(advent_year),
    }


def generate_calendario(today, outdir, templates, lectionaries):
    """Render the ES-only /calendario/ liturgical-year overview.

    Hybrid: season summary (computed dates + cycle) for the current and next
    liturgical years, plus a linked list of upcoming Sundays and solemnities.
    The list only spans generated day pages (today..+365) so every link resolves;
    the Advent boundary splits it into current-year and next-year sections.
    Targets seasonal queries ('cuándo empieza el Adviento', 'ciclo A/B/C',
    'calendario litúrgico') and acts as an internal-linking hub.
    """
    lang = "es"
    i18n = get_i18n(lang)
    cur = _liturgical_year_of(today)
    current = _year_block(cur)
    upcoming = _year_block(cur + 1)

    boundary = liturgia.advent_start(cur + 1)
    entries_current, entries_upcoming = [], []
    for i in range(366):
        d = today + timedelta(days=i)
        r = liturgia.calculate(d)
        if r.get("day_name") != "Domingo" and r.get("rank") != "Solemnidad":
            continue
        entry = {
            "date": _fmt_cal(d, with_year=False),
            "url": f"/{d.year:04d}/{d.month:02d}/{d.day:02d}/",
            "name": r.get("name", ""),
            "rank": r.get("rank", ""),
            "color_css": COLOR_CSS.get(r.get("color", ""), "white"),
        }
        (entries_upcoming if d >= boundary else entries_current).append(entry)

    template = templates.get_template("calendario.html")
    html = template.render(
        day=None,
        i18n=i18n,
        lang=lang,
        current=current,
        upcoming=upcoming,
        entries_current=entries_current,
        entries_upcoming=entries_upcoming,
        canonical_es=None,
        canonical_eu=None,
        canonical_self="/calendario/",
        toggle_url_es="/calendario/",
        toggle_url_eu="/eu/",
    )
    target = Path(outdir) / "calendario"
    target.mkdir(parents=True, exist_ok=True)
    (target / "index.html").write_text(html, encoding="utf-8")


def generate_acerca(outdir, templates):
    """Render the ES-only /acerca/ page (site description, sources, authorship)."""
    i18n = get_i18n("es")
    template = templates.get_template("acerca.html")
    html = template.render(
        day=None,
        i18n=i18n,
        lang="es",
        canonical_es=None,
        canonical_eu=None,
        canonical_self="/acerca/",
        toggle_url_es="/",
        toggle_url_eu="/eu/",
    )
    target = Path(outdir) / "acerca"
    target.mkdir(parents=True, exist_ok=True)
    (target / "index.html").write_text(html, encoding="utf-8")


def generate_feed(all_days, today, outdir, num_items=14):
    """Emit /feed.xml — RSS 2.0 with the most recent days (ES only)."""
    base = "https://lecturasdeldia.org"
    recent = [d for d in all_days if d["date_iso"] <= today.isoformat()]
    recent.sort(key=lambda d: d["date_iso"], reverse=True)

    items = []
    for day_data in recent[:num_items]:
        iso = day_data["date_iso"]
        d = date.fromisoformat(iso)
        url = f"{base}/{iso[:4]}/{iso[5:7]}/{iso[8:10]}/"
        title = f"{day_data['fecha_larga']} — {day_data['name']}"
        citas = ", ".join(r.get("cita", "") for r in day_data.get("readings", []) if r.get("cita"))
        pub = email.utils.format_datetime(
            datetime(d.year, d.month, d.day, 4, 0, tzinfo=timezone.utc)
        )
        items.append(
            "  <item>\n"
            f"    <title>{xml_escape(title)}</title>\n"
            f"    <link>{url}</link>\n"
            f"    <guid>{url}</guid>\n"
            f"    <pubDate>{pub}</pubDate>\n"
            f"    <description>{xml_escape(citas)}</description>\n"
            "  </item>"
        )

    feed = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "<channel>\n"
        "  <title>Lecturas del Día</title>\n"
        f"  <link>{base}/</link>\n"
        "  <description>Evangelio de hoy y lecturas de la Misa del día — leccionario oficial CEE</description>\n"
        "  <language>es</language>\n"
        + "\n".join(items) + "\n"
        "</channel>\n"
        "</rss>\n"
    )
    (Path(outdir) / "feed.xml").write_text(feed, encoding="utf-8")


def generate_search_index(all_days, outdir, lang):
    """Per-language search-index.json (URLs include /eu/ prefix when lang=eu).

    Citas are run through book_codex.clean_cita to strip noise and canonicalize
    leading book tokens, then for EU through localize_cita to swap the ES book
    abbrev for its Basque equivalent.
    """
    lang_path = LANG_ROOT[lang]

    def _clean(cita: str) -> str:
        c = clean_cita(cita)
        # EU: translate EVERY book reference (not just the leading one) plus
        # the Spanish " y " connector — the index must never mix languages.
        return localize_cita_full(c, lang) if lang == "eu" else c

    entries = []
    for day_data in all_days:
        d = day_data["date_iso"]
        url = f"{lang_path}{d[:4]}/{d[5:7]}/{d[8:10]}/"
        citas = "|".join(_clean(r.get("cita", "")) for r in day_data.get("readings", []))
        titulos = "|".join(
            r.get("titulo", "") for r in day_data.get("readings", []) if r.get("titulo")
        )
        entries.append({
            "url": url,
            "fecha": day_data.get("fecha_larga", ""),
            "nombre": day_data.get("name", ""),
            "color": day_data.get("color_css", ""),
            "citas": citas,
            "santos": day_data.get("memorial", ""),
            "titulos": titulos,
        })

    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "search-index.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def generate_calendar_data(all_days, outdir, lang):
    lang_path = LANG_ROOT[lang]
    cal = {}
    for day_data in all_days:
        d = day_data["date_iso"]
        cal[d] = {
            "nombre": day_data.get("name", ""),
            "color": day_data.get("color_css", ""),
            "rank": day_data.get("rank", ""),
            "url": f"{lang_path}{d[:4]}/{d[5:7]}/{d[8:10]}/",
        }

    cal_dir = Path(outdir) / "calendario"
    cal_dir.mkdir(parents=True, exist_ok=True)
    (cal_dir / "data.json").write_text(
        json.dumps(cal, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def generate_search_page(outdir, templates, lang, slug):
    """Render the search page at /buscar/ (ES) or /eu/bilatu/ (EU)."""
    i18n = get_i18n(lang)
    es_path = "/buscar/"
    urls = page_urls(es_path, lang)
    template = templates.get_template("buscar.html")
    html = template.render(day=None, i18n=i18n, lang=lang, **urls)
    target = Path(outdir) / slug
    target.mkdir(parents=True, exist_ok=True)
    (target / "index.html").write_text(html, encoding="utf-8")


# ── Library / browse-by-book ───────────────────────────────────────────────────
# Strategy C from the search audit: when a query matches a known book alias
# but yields zero hits in the daily readings, the search UX redirects to a
# static /libros/<slug>/ page that lists every cita of that book in the
# entire lectionary, regardless of which year is currently indexed.

# Liturgical-context grouping order on /libros/<slug>/.
# (group_id, sort_priority). Lower priority = appears higher on the page.
_GROUP_ORDER = {
    "domingos_a": 10, "domingos_b": 11, "domingos_c": 12,
    "ferial_fuerte": 20,
    "ferial_to_i": 30, "ferial_to_ii": 31,
    "santos": 40,
    "rituales": 50, "difuntos": 51, "necesidades": 52,
    "otros": 99,
}


def _group_for(ctx: dict) -> str:
    section = ctx.get("section", "otros")
    cycle = ctx.get("cycle")
    if section == "dominical":
        return f"domingos_{cycle.lower()}" if cycle in ("A", "B", "C") else "otros"
    if section == "ferial_to":
        if cycle == "I":
            return "ferial_to_i"
        if cycle == "II":
            return "ferial_to_ii"
        return "ferial_to_i"  # gospel-only entries fall here
    if section == "ferial_fuerte":
        return "ferial_fuerte"
    if section == "santos":
        return "santos"
    if section == "rituales":
        return "rituales"
    if section in ("lecturas", "moniciones_entrada", "oraciones_fieles"):
        return "difuntos"
    if section in ("diversas_necesidades", "votivas"):
        return "necesidades"
    return "otros"


def _collect_book_citas(lectionaries: dict[str, dict]) -> dict[str, list[dict]]:
    """Walk each lectionary file and bucket every cita under its canonical book.

    Returns: {canonical_book: [ {cita, group, slug, slot, lectionary_name}, ... ]}
    """
    by_book: dict[str, list[dict]] = {}

    for lec_label, lec_data in lectionaries.items():
        if lec_data is None:
            continue
        for book, cita, ctx in walk_citas(lec_data):
            cleaned = clean_cita(cita)
            entry = {
                "cita": cleaned,
                "group": _group_for(ctx),
                "section": ctx.get("section", ""),
                "cycle": ctx.get("cycle"),
                "slug": ctx.get("slug", ""),
                "slot": ctx.get("slot", ""),
                "n": ctx.get("n"),
                # Rituales y necesidades: el titulo de la formula vive en el
                # JSON junto a sus lecturas; walk_citas lo salta como hoja.
                "titulo": _formula_titulo(lec_data, ctx),
                "source": lec_label,
            }
            by_book.setdefault(book, []).append(entry)

    return by_book


def _formula_titulo(lec_data: dict, ctx: dict) -> str:
    section, slug = ctx.get("section", ""), ctx.get("slug", "")
    if section not in ("rituales", "diversas_necesidades", "votivas"):
        return ""
    formula = (lec_data.get(section) or {}).get(slug) or {}
    return formula.get("titulo", "") if isinstance(formula, dict) else ""


def _books_for_lang(by_book: dict[str, list[dict]], lang: str) -> dict[str, list[dict]]:
    """Vista de by_book para UN idioma: sin formas del otro y sin filas repetidas.

    _collect_book_citas mezcla en una sola bolsa los leccionarios castellanos y
    los vascos, y esa bolsa se renderizaba entera en las dos lenguas. Producia
    dos defectos visibles: la pagina castellana ensenaba citas en forma vasca
    ("Sal 88, 4-5. 27 eta 29") venidas de lezionarioa_cl, y la vasca repetia cada
    cita dos veces, porque la version castellana se localiza al renderizar y acaba
    siendo identica a la vasca.

    ES: solo fuentes leccionario_*.
    EU: todas, deduplicadas por la cita YA localizada, prefiriendo la fuente vasca
        cuando existe (asi no se pierde la cobertura de los extras, que solo
        estan en castellano).
    """
    out: dict[str, list[dict]] = {}
    for book, entries in by_book.items():
        seen: dict[tuple, tuple[dict, bool]] = {}
        for e in entries:
            nativa = e["source"].startswith("lezionarioa_" if lang == "eu" else "leccionario_")
            if lang != "eu" and not nativa:
                continue
            cita = localize_cita_full(e["cita"], lang) if lang == "eu" else e["cita"]
            key = (cita, e["section"], e["slug"], e["slot"])
            if key not in seen or (nativa and not seen[key][1]):
                seen[key] = (e, nativa)
        if seen:
            out[book] = [v[0] for v in seen.values()]
    return out


def _format_label(entry: dict, lang: str) -> str:
    """Human-readable label for one cita's liturgical context.

    Fully language-aware: ES uses Spanish liturgical terminology,
    EU uses Basque. No mixing.
    """
    section = entry["section"]
    slug = entry["slug"]
    cycle = entry["cycle"]

    def roman(n: int) -> str:
        vals = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
                (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
                (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
        out = ""
        for v, s in vals:
            while n >= v:
                out += s; n -= v
        return out

    L = {
        "es": {
            "dom": "Domingo", "cycle": "Ciclo", "to": "TO",
            "adviento": "Adviento", "cuaresma": "Cuaresma", "pascua": "Pascua",
            "semana": "Semana", "weekday_sep": ", ",
            "months": ["enero", "febrero", "marzo", "abril", "mayo", "junio",
                       "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"],
            "day_of_month": "{d} de {m}",
            "weekdays": {"lunes":"lunes","martes":"martes","miercoles":"miércoles",
                         "jueves":"jueves","viernes":"viernes","sabado":"sábado","domingo":"domingo"},
        },
        "eu": {
            "dom": "Igandea", "cycle": "Urtea", "to": "U.A.",  # Urtean Aldia
            "adviento": "Abendua", "cuaresma": "Garizuma", "pascua": "Pazkoa",
            "semana": "Astea", "weekday_sep": ", ",
            "months": ["urtarrila", "otsaila", "martxoa", "apirila",
                       "maiatza", "ekaina", "uztaila", "abuztua",
                       "iraila", "urria", "azaroa", "abendua"],
            "day_of_month": "{m}ren {d}a",
            "weekdays": {"lunes":"astelehena","martes":"asteartea","miercoles":"asteazkena",
                         "jueves":"osteguna","viernes":"ostirala","sabado":"larunbata","domingo":"igandea"},
        },
    }[lang]

    if section in ("rituales", "diversas_necesidades", "votivas"):
        return ritual_title(entry.get("titulo") or slug.replace("_", " ").capitalize())
    if section in ("lecturas", "moniciones_entrada", "oraciones_fieles") and slug.isdigit():
        return formulario_label(int(slug), lang)

    if section in ("dominical", "ferial_fuerte"):
        fijo = calendar_key_label(slug, lang)
        if fijo:
            return fijo if section == "ferial_fuerte" else f"{fijo} ({L['cycle']} {cycle})"

    if section == "dominical":
        if slug.startswith("to_"):
            try:
                n = int(slug.split("_")[1])
                return f"{L['dom']} {roman(n)} {L['to']} ({L['cycle']} {cycle})"
            except (ValueError, IndexError):
                pass
        for prefix, name in (("adviento_", L["adviento"]),
                             ("cuaresma_", L["cuaresma"]),
                             ("pascua_", L["pascua"])):
            if slug.startswith(prefix):
                try:
                    n = int(slug.split("_")[1])
                    return f"{L['dom']} {roman(n)} {name} ({L['cycle']} {cycle})"
                except (ValueError, IndexError):
                    pass
        return f"{slug.replace('_', ' ').capitalize()} ({L['cycle']} {cycle})"

    if section == "ferial_to":
        parts = slug.split("_", 1)
        if len(parts) == 2 and parts[0].isdigit():
            n = int(parts[0])
            wd = L["weekdays"].get(parts[1], parts[1])
            return f"{L['semana']} {roman(n)} {L['to']}{L['weekday_sep']}{wd} ({L['cycle']} {cycle or '—'})"
        return slug.replace("_", " ")

    if section == "ferial_fuerte":
        # e.g. "pascua_2_lunes" → "Pascua II — lunes"
        parts = slug.split("_")
        if len(parts) >= 3 and parts[1].isdigit():
            season_key = parts[0]
            season_name = {"adviento": L["adviento"], "cuaresma": L["cuaresma"],
                           "pascua": L["pascua"]}.get(season_key, season_key.capitalize())
            wd = L["weekdays"].get(parts[2], parts[2])
            return f"{season_name} {roman(int(parts[1]))} — {wd}"
        return slug.replace("_", " ").capitalize()

    if section == "santos":
        if "-" in slug and len(slug) == 5:
            mm, dd = slug.split("-")
            try:
                return L["day_of_month"].format(d=int(dd), m=L["months"][int(mm) - 1])
            except (ValueError, IndexError):
                pass
        return slug

    return slug.replace("_", " ").replace("/", " · ")


def _slot_label(slot: str, lang: str, n: int | None = None) -> str:
    """Ranura de la cita. En rituales y necesidades la ranura es la categoria
    del leccionario (Antiguo Testamento, salmo...) y `n` el numero de lectura
    dentro de ella."""
    if slot in CATEGORY_LABELS:
        base = CATEGORY_LABELS[slot][lang]
        return f"{base} {n + 1}" if n is not None else base
    labels = {
        "es": {
            "primera": "1ª lectura", "primera_alt": "1ª lectura (alt.)", "primera_alt2": "1ª lectura (alt. 2)",
            "segunda": "2ª lectura", "segunda_alt": "2ª lectura (alt.)",
            "salmo": "salmo", "salmo_alt": "salmo (alt.)",
            "evangelio": "evangelio", "evangelio_alt": "evangelio (alt.)",
            "aclamacion": "aclamación", "aclamacion_alt": "aclamación (alt.)",
            # forma breve anidada en la lectura (canonico desde 2026-09-21)
            "primera_breve": "1ª lectura (forma breve)",
            "segunda_breve": "2ª lectura (forma breve)",
            "segunda_alt_breve": "2ª lectura (alt., forma breve)",
            "evangelio_breve": "evangelio (forma breve)",
        },
        "eu": {
            "primera": "1. irakurgaia", "primera_alt": "1. irakurgaia (b.)", "primera_alt2": "1. irakurgaia (b. 2)",
            "segunda": "2. irakurgaia", "segunda_alt": "2. irakurgaia (b.)",
            "salmo": "salmoa", "salmo_alt": "salmoa (b.)",
            "evangelio": "ebanjelioa", "evangelio_alt": "ebanjelioa (b.)",
            "aclamacion": "ebanjelio aurreko gorapena", "aclamacion_alt": "ebanjelio aurreko gorapena (b.)",  # término del libro (MMXXI, OLM 89)
            "primera_breve": "1. irakurgaia (laburra)",
            "segunda_breve": "2. irakurgaia (laburra)",
            "segunda_alt_breve": "2. irakurgaia (b., laburra)",
            "evangelio_breve": "ebanjelioa (laburra)",
        },
    }
    return labels.get(lang, labels["es"]).get(slot, slot)


def generate_libro_page(book: str, entries: list[dict], outdir, templates, lang: str):
    """Render /libros/<slug>/ (ES, slug in Spanish) or
    /eu/liburuak/<slug>/ (EU, slug in Basque) for one book."""
    i18n = get_i18n(lang)
    slug = slug_for(book, lang)
    if not slug:
        return
    display = (DISPLAY_NAMES_EU if lang == "eu" else DISPLAY_NAMES_ES).get(book, book)
    # The cross-language URL counterpart for hreflang/lang-toggle.
    other_slug = slug_for(book, "es" if lang == "eu" else "eu")

    # Group + sort
    grouped: dict[str, list[dict]] = {}
    for e in entries:
        cita_localized = localize_cita_full(e["cita"], lang) if lang == "eu" else e["cita"]
        grouped.setdefault(e["group"], []).append({
            "cita": cita_localized,
            "label": _format_label(e, lang),
            "slot": _slot_label(e["slot"], lang, e.get("n")),
            # Formularios de difuntos: 1..21 por numero, no "1, 10, 11, 2".
            "orden": int(e["slug"]) if e["slug"].isdigit() else 0,
        })

    # Sort each group by label (rough chronological/canonical order within group)
    for g in grouped:
        grouped[g].sort(key=lambda x: (x["orden"], x["label"], x["cita"]))

    # Order groups by liturgical priority
    ordered_groups = sorted(
        grouped.items(),
        key=lambda kv: (_GROUP_ORDER.get(kv[0], 99), kv[0]),
    )

    # Group display names
    group_titles = {
        "es": {
            "domingos_a": "Domingos — Ciclo A",
            "domingos_b": "Domingos — Ciclo B",
            "domingos_c": "Domingos — Ciclo C",
            "ferial_fuerte": "Tiempos fuertes (Adviento · Navidad · Cuaresma · Pascua)",
            "ferial_to_i": "Ferias del Tiempo Ordinario — Ciclo I",
            "ferial_to_ii": "Ferias del Tiempo Ordinario — Ciclo II",
            "santos": "Santos y memorias",
            "rituales": "Misas rituales",
            "difuntos": "Misas de difuntos",
            "necesidades": "Misas por diversas necesidades",
            "otros": "Otros",
        },
        "eu": {
            "domingos_a": "Igandeak — A urtea",
            "domingos_b": "Igandeak — B urtea",
            "domingos_c": "Igandeak — C urtea",
            "ferial_fuerte": "Aldi sendoak (Abendua · Eguberria · Garizuma · Pazkoa)",
            "ferial_to_i": "Urtean zeharreko aldia — I urtea",
            "ferial_to_ii": "Urtean zeharreko aldia — II urtea",
            "santos": "Santuak",
            "rituales": "Mezak",
            "difuntos": "Hildakoen Mezak",
            "necesidades": "Premietarako Mezak",
            "otros": "Bestelakoak",
        },
    }[lang]

    # ES path uses Spanish slug, EU path uses Basque slug — pure separation.
    es_slug = slug if lang == "es" else other_slug
    eu_slug = slug if lang == "eu" else other_slug
    es_path = f"/libros/{es_slug}/"
    eu_path = f"/eu/liburuak/{eu_slug}/"
    urls = page_urls(es_path, lang)
    urls["canonical_es"] = es_path
    urls["canonical_eu"] = eu_path
    urls["canonical_self"] = eu_path if lang == "eu" else es_path
    urls["toggle_url_es"] = es_path
    urls["toggle_url_eu"] = eu_path

    template = templates.get_template("libros_book.html")
    html = template.render(
        day=None,
        i18n=i18n,
        lang=lang,
        book_code=book,
        book_name=display,
        groups=ordered_groups,
        group_titles=group_titles,
        total_count=len(entries),
        **urls,
    )

    folder = "liburuak" if lang == "eu" else "libros"
    target = Path(outdir) / folder / slug  # slug is already lang-appropriate
    target.mkdir(parents=True, exist_ok=True)
    (target / "index.html").write_text(html, encoding="utf-8")


def generate_libros_index(by_book: dict[str, list[dict]], outdir, templates, lang: str):
    """Render the /libros/ landing page listing all books with cita counts."""
    i18n = get_i18n(lang)
    display_table = DISPLAY_NAMES_EU if lang == "eu" else DISPLAY_NAMES_ES

    book_list = []
    for book in CANONICAL_BOOKS_ES:
        entries = by_book.get(book, [])
        if not entries:
            continue
        book_list.append({
            "code": book,
            "slug": slug_for(book, lang),
            "name": display_table.get(book, book),
            "count": len(entries),
        })

    es_path = "/libros/"
    eu_path = "/eu/liburuak/"
    urls = page_urls(es_path, lang)
    urls["canonical_es"] = es_path
    urls["canonical_eu"] = eu_path
    urls["canonical_self"] = eu_path if lang == "eu" else es_path
    urls["toggle_url_es"] = es_path
    urls["toggle_url_eu"] = eu_path

    template = templates.get_template("libros_index.html")
    html = template.render(
        day=None,
        i18n=i18n,
        lang=lang,
        books=book_list,
        **urls,
    )

    folder = "liburuak" if lang == "eu" else "libros"
    target = Path(outdir) / folder
    target.mkdir(parents=True, exist_ok=True)
    (target / "index.html").write_text(html, encoding="utf-8")


def generate_book_aliases_json(by_book: dict[str, list[dict]], outdir, lang: str):
    """Emit /book-aliases.json — used by app.js to redirect zero-hit searches.

    LANGUAGE-PURE: ES contains only Spanish variants (full names + CEE
    abbrevs), EU contains only Basque variants (Hasiera, Has, Kolosarrei,
    Kol, ...). The two language sites NEVER share alias keys — searches and
    results stay strictly within one language.
    """
    import unicodedata
    from book_codex import BOOK_VARIANTS_ES, ES_TO_EU_SHORT

    def _key(s: str) -> str:
        return ''.join(c for c in unicodedata.normalize('NFD', s.lower())
                       if unicodedata.category(c) != 'Mn')

    aliases: dict[str, dict] = {}
    folder = "liburuak" if lang == "eu" else "libros"

    for canonical, entries in by_book.items():
        if not entries:
            continue
        slug = slug_for(canonical, lang)
        if not slug:
            continue
        url = f"/{folder}/{slug}/" if lang == "es" else f"/eu/{folder}/{slug}/"

        if lang == "es":
            display = DISPLAY_NAMES_ES.get(canonical, canonical)
            value = {"url": url, "name": display}
            aliases[_key(canonical)] = value
            aliases[_key(display)] = value
            for variant, canon_target in BOOK_VARIANTS_ES.items():
                if canon_target == canonical:
                    aliases[_key(variant)] = value
        else:
            display = DISPLAY_NAMES_EU.get(canonical, canonical)
            eu_short = ES_TO_EU_SHORT.get(canonical, canonical)
            value = {"url": url, "name": display}
            aliases[_key(eu_short)] = value
            aliases[_key(display)] = value

    out_path = Path(outdir) / "book-aliases.json"
    out_path.write_text(json.dumps(aliases, ensure_ascii=False, indent=2), encoding="utf-8")


def generate_sitemap(all_days_es, outdir, by_book=None, today=None):
    """ES-only sitemap: evergreen pages + a short window of dated pages.

    EU URLs and hreflang clusters are deliberately absent — the SEO scope is
    Spanish-only (decision 2026-07-05) and per-page hreflang already lives in
    base.html. With a young domain, a small sitemap concentrates crawl budget
    on the pages that can actually rank.
    """
    base = "https://lecturasdeldia.org"
    lines = ['<?xml version="1.0" encoding="UTF-8"?>']
    lines.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')

    def url(path: str):
        return ["  <url>", f"    <loc>{base}{path}</loc>", "  </url>"]

    for path in ("/", "/buscar/", "/domingo/", "/calendario/", "/acerca/"):
        lines.extend(url(path))

    # Browse-by-book pages.
    if by_book:
        lines.extend(url("/libros/"))
        for book in CANONICAL_BOOKS_ES:
            if not by_book.get(book):
                continue
            es_slug = slug_for(book, "es")
            if es_slug:
                lines.extend(url(f"/libros/{es_slug}/"))

    if today is not None:
        lo = (today - timedelta(days=SITEMAP_DAYS_BACK)).isoformat()
        hi = (today + timedelta(days=SITEMAP_DAYS_FORWARD)).isoformat()
    else:
        lo, hi = "0000-00-00", "9999-99-99"
    for day_data in all_days_es:
        d = day_data["date_iso"]
        if lo <= d <= hi:
            lines.extend(url(f"/{d[:4]}/{d[5:7]}/{d[8:10]}/"))

    lines.append("</urlset>")

    (Path(outdir) / "sitemap.xml").write_text("\n".join(lines), encoding="utf-8")


def generate_404(outdir, templates):
    """Single bilingual 404 served by GitHub Pages — language picked via JS sniff."""
    i18n_es = get_i18n("es")
    i18n_eu = get_i18n("eu")
    template = templates.get_template("404_bilingual.html")
    html = template.render(i18n_es=i18n_es, i18n_eu=i18n_eu)
    (Path(outdir) / "404.html").write_text(html, encoding="utf-8")


def copy_assets(outdir):
    src = ASSETS_DIR
    dst = Path(outdir) / "assets"
    if src.exists():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(str(src), str(dst))


def generate_robots(outdir):
    content = """User-agent: *
Allow: /

Sitemap: https://lecturasdeldia.org/sitemap.xml
"""
    (Path(outdir) / "robots.txt").write_text(content, encoding="utf-8")


def generate_llms_txt(outdir):
    """Emit /llms.txt — the answer-engine counterpart of robots.txt.

    A static markdown file (llmstxt.org convention) that tells an AI crawler
    what the site is, where the canonical entry points are and where the texts
    come from. Deliberately static: no dated URLs, so it never goes stale
    between builds.
    """
    content = """# Lecturas del Día

> Evangelio y lecturas completas de la Misa de cada día, con los textos
> oficiales del leccionario de la Conferencia Episcopal Española. Servicio
> vinculado a la Diócesis de Bilbao. El sitio se regenera cada noche y cubre
> todo el calendario litúrgico de España, con versión en euskera (bizkaiera).

Los textos litúrgicos se reproducen íntegros, sin resúmenes ni paráfrasis: son
las mismas lecturas que se proclaman en la Misa. Cada día indica la
celebración, el tiempo litúrgico, el ciclo dominical y ferial, el color
litúrgico y el santoral con sus lecturas propias.

## Páginas principales

- [Lecturas de hoy](https://lecturasdeldia.org/): evangelio de hoy y lecturas de la Misa del día
- [Lecturas del próximo domingo](https://lecturasdeldia.org/domingo/): evangelio y lecturas de la Misa dominical
- [Calendario litúrgico](https://lecturasdeldia.org/calendario/): todas las fechas navegables
- [Buscador](https://lecturasdeldia.org/buscar/): por cita bíblica, santo, celebración o fecha
- [Leccionario libro por libro](https://lecturasdeldia.org/libros/): citas del leccionario por libro de la Biblia
- [Acerca de](https://lecturasdeldia.org/acerca/): fuentes, autoría y preguntas frecuentes
- [Irakurgaiak](https://lecturasdeldia.org/eu/): lecturas de cada día en euskera

## Formato de URLs

- Cada día tiene URL propia y estable: `https://lecturasdeldia.org/AAAA/MM/DD/`
- Versión en euskera: `https://lecturasdeldia.org/eu/AAAA/MM/DD/`
- [RSS](https://lecturasdeldia.org/feed.xml) con los últimos días publicados

## Fuente de los textos

Leccionario oficial de la Conferencia Episcopal Española, con las
celebraciones propias del calendario litúrgico de España.
"""
    (Path(outdir) / "llms.txt").write_text(content, encoding="utf-8")


# ── Orchestrator ───────────────────────────────────────────────────────────────

def build_site(today=None, days_back=DAYS_BACK, days_forward=365, outdir=None):
    if today is None:
        today = hoy_local()
    if outdir is None:
        outdir = DEFAULT_OUTDIR
    outdir = Path(outdir)

    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    lectionaries = load_leccionarios()
    templates = load_templates()
    templates.globals["build_date"] = today.isoformat()

    start = today - timedelta(days=days_back)
    end = today + timedelta(days=days_forward)
    total = (end - start).days + 1

    languages = [("es", outdir, "buscar"), ("eu", outdir / "eu", "bilatu")]
    if lectionaries.get("eu") is None:
        # No Basque lectionary present — skip EU variant gracefully
        languages = languages[:1]

    # Walk all four lectionary files once — feeds /libros/<book>/ pages.
    all_lectionaries = {
        "leccionario_cl": lectionaries.get("es"),
        "lezionarioa_cl": lectionaries.get("eu"),
    }
    for extra in ("Leccionario_Difuntos.json",
                  "Leccionario_Necesidades.json",
                  "Leccionario_Rituales.json"):
        p = DATA_DIR / extra
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                all_lectionaries[extra.replace(".json", "").lower()] = json.load(f)
    by_book = _collect_book_citas(all_lectionaries)

    all_days_per_lang = {}
    for lang, lang_outdir, search_slug in languages:
        lang_outdir.mkdir(parents=True, exist_ok=True)

        days = []
        for i in range(total):
            d = start + timedelta(days=i)
            prev_d = d - timedelta(days=1)
            next_d = d + timedelta(days=1)
            day_data = generate_day(
                d, prev_d, next_d, lang_outdir, templates, lang, lectionaries,
                rango=(start, end),
            )
            days.append(day_data)
        all_days_per_lang[lang] = days

        # Both roots are real pages (today's readings), not redirects — that is
        # what makes the / <-> /eu/ hreflang pair reciprocal.
        generate_home(today, lang_outdir, templates, lectionaries, lang)
        if lang == "es":
            generate_domingo(today, lang_outdir, templates, lectionaries)
            generate_calendario(today, lang_outdir, templates, lectionaries)
            generate_acerca(lang_outdir, templates)
            generate_feed(days, today, lang_outdir)
        generate_search_index(days, lang_outdir, lang)
        generate_calendar_data(days, lang_outdir, lang)
        generate_search_page(lang_outdir, templates, lang, search_slug)

        # /libros/ landing + per-book pages + alias JSON for the search UX
        books_lang = _books_for_lang(by_book, lang)
        generate_libros_index(books_lang, lang_outdir, templates, lang)
        for book, entries in books_lang.items():
            generate_libro_page(book, entries, lang_outdir, templates, lang)
        generate_book_aliases_json(books_lang, lang_outdir, lang)

    # Site-wide files (live at the apex regardless of language).
    generate_sitemap(all_days_per_lang["es"], outdir,
                     by_book=_books_for_lang(by_book, "es"), today=today)
    generate_404(outdir, templates)
    copy_assets(outdir)
    generate_robots(outdir)
    generate_llms_txt(outdir)

    summary = ", ".join(
        f"{lang}={len(days)}" for lang, days in all_days_per_lang.items()
    )
    print(f"Site built: {summary} days in {outdir}")
    return all_days_per_lang


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = date.fromisoformat(sys.argv[1])
    else:
        target = hoy_local()
    build_site(today=target)
