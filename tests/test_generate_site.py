"""Tests for generate_site.py."""

import json
import re
import os
import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pytest

# Ensure imports work from repo root
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generate_site


@pytest.fixture(scope="module")
def lectionaries():
    """Load both lectionaries once for the test module."""
    return generate_site.load_leccionarios()


@pytest.fixture
def outdir(tmp_path):
    """Provide a temporary output directory."""
    return tmp_path / "site"


class TestGenerateSingleDay:
    """Test generating a single day page."""

    def test_generate_single_day(self, outdir, lectionaries):
        """Generate April 9 2026 — Octava de Pascua Thursday."""
        d = date(2026, 4, 9)
        templates = generate_site.load_templates()

        day_data = generate_site.generate_day(
            d,
            prev_d=date(2026, 4, 8),
            next_d=date(2026, 4, 10),
            outdir=outdir,
            templates=templates,
            lang="es",
            lectionaries=lectionaries,
        )

        # Verify file exists
        html_path = outdir / "2026" / "04" / "09" / "index.html"
        assert html_path.exists(), f"HTML file not found at {html_path}"

        # Verify content
        html = html_path.read_text(encoding="utf-8")
        assert "Octava de Pascua" in html
        # Should have reading citations
        assert any(r["cita"] for r in day_data["readings"]), "No reading citations found"


class TestReadingKeys:
    """Test that readings have the correct keys."""

    def test_sunday_has_segunda_lectura(self, lectionaries):
        """Easter Sunday (2026-04-05) should have 'segunda' in reading keys."""
        d = date(2026, 4, 5)
        day_data = generate_site.get_day_data(d, "es", lectionaries)
        reading_keys = [r["key"] for r in day_data["readings"]]
        assert "segunda" in reading_keys, (
            f"Expected 'segunda' for Easter Sunday, got keys: {reading_keys}"
        )

    def test_weekday_no_segunda(self, lectionaries):
        """April 9 2026 (Thursday) should NOT have 'segunda' in reading keys."""
        d = date(2026, 4, 9)
        day_data = generate_site.get_day_data(d, "es", lectionaries)
        reading_keys = [r["key"] for r in day_data["readings"]]
        assert "segunda" not in reading_keys, (
            f"Weekday should not have 'segunda', got keys: {reading_keys}"
        )


class TestSegundaOpcion:
    """Si el leccionario da dos lecturas a elegir, la página enseña las dos."""

    @pytest.mark.parametrize("lang, rotulo", [("es", "(opción 2)"), ("eu", "(2. aukera)")])
    @pytest.mark.parametrize("d, clave", [
        (date(2026, 12, 21), "primera"),   # feria de Adviento
        (date(2027, 3, 19), "evangelio"),  # solemnidad del santoral
        (date(2027, 7, 29), "evangelio"),  # memoria con evangelio propio
        (date(2027, 3, 28), "segunda"),    # Pascua
    ])
    def test_las_dos_seguidas_y_con_texto(self, lectionaries, d, clave, lang, rotulo):
        rs = generate_site.get_day_data(d, lang, lectionaries)["readings"]
        i = [r["key"] for r in rs].index(clave)
        uno, dos = rs[i], rs[i + 1]
        assert dos["key"] == f"{clave}_alt" and rotulo in dos["label"] and rotulo not in uno["label"]
        assert uno["texto"] and dos["texto"] and uno["cita"] != dos["cita"]

    def test_sin_alternativa_no_se_anade_nada(self, lectionaries):
        rs = generate_site.get_day_data(date(2026, 12, 22), "es", lectionaries)["readings"]
        assert [r["key"] for r in rs] == ["primera", "salmo", "evangelio"]

    @pytest.mark.parametrize("lang", ["es", "eu"])
    def test_la_opcion_2_sale_recogida_y_la_1_desplegada(self, outdir, lectionaries, lang):
        """Sagrada Familia, año B: dos opciones de primera lectura, salmo y segunda."""
        d = date(2026, 12, 27)
        generate_site.generate_day(d, d - timedelta(1), d + timedelta(1), outdir,
                                   generate_site.load_templates(), lang, lectionaries)
        html = (outdir / "2026" / "12" / "27" / "index.html").read_text(encoding="utf-8")
        estado = {k: (exp, bool(hid)) for exp, k, hid in re.findall(
            r'aria-expanded="(\w+)" aria-controls="text-(\w+)">.*?<div id="text-\2" class="reading-text"( hidden)?>',
            html, re.S)}
        assert {"primera", "primera_alt", "segunda", "segunda_alt", "evangelio"} <= set(estado)
        for k, v in estado.items():
            recogida = k.endswith("_alt") or k == "aclamacion"
            assert v == (("false", True) if recogida else ("true", False)), k


class TestSearchIndex:
    """Test search index generation."""

    def test_search_index_generation(self, outdir, lectionaries):
        """Generate search index from sample data, verify JSON structure."""
        outdir.mkdir(parents=True, exist_ok=True)

        sample_days = [
            generate_site.get_day_data(date(2026, 4, 5), "es", lectionaries),
            generate_site.get_day_data(date(2026, 4, 9), "es", lectionaries),
        ]

        generate_site.generate_search_index(sample_days, outdir, "es")

        idx_path = outdir / "search-index.json"
        assert idx_path.exists()

        data = json.loads(idx_path.read_text(encoding="utf-8"))
        assert isinstance(data, list)
        assert len(data) == 2

        entry = data[0]
        for key in ("url", "fecha", "nombre", "color", "citas", "santos", "titulos"):
            assert key in entry
        assert entry["url"].startswith("/")
        assert not entry["url"].startswith("/eu/"), "ES search index should not carry /eu/ URLs"


class TestCalendarData:
    """Test calendar data generation."""

    def test_calendar_data_generation(self, outdir, lectionaries):
        """Generate calendar data, verify JSON structure."""
        outdir.mkdir(parents=True, exist_ok=True)

        sample_days = [
            generate_site.get_day_data(date(2026, 4, 5), "es", lectionaries),
            generate_site.get_day_data(date(2026, 4, 9), "es", lectionaries),
        ]

        generate_site.generate_calendar_data(sample_days, outdir, "es")

        cal_path = outdir / "calendario" / "data.json"
        assert cal_path.exists()

        data = json.loads(cal_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        assert "2026-04-05" in data
        assert "2026-04-09" in data

        entry = data["2026-04-05"]
        for key in ("nombre", "color", "rank", "url"):
            assert key in entry
        assert entry["url"] == "/2026/04/05/"


class TestFullBuild:
    def test_full_build_small_window(self):
        """Full build with a 3-day window produces all expected files for both languages."""
        with tempfile.TemporaryDirectory() as outdir:
            generate_site.build_site(
                today=date(2026, 4, 9), days_back=1, days_forward=1, outdir=outdir,
            )

            # ES day pages exist
            for d_offset in [-1, 0, 1]:
                d = date(2026, 4, 9) + timedelta(days=d_offset)
                path = os.path.join(outdir, str(d.year), f"{d.month:02d}", f"{d.day:02d}", "index.html")
                assert os.path.exists(path), f"Missing ES page for {d}"

            # EU day pages exist (Lezionarioa is committed to data/)
            for d_offset in [-1, 0, 1]:
                d = date(2026, 4, 9) + timedelta(days=d_offset)
                path = os.path.join(outdir, "eu", str(d.year), f"{d.month:02d}", f"{d.day:02d}", "index.html")
                assert os.path.exists(path), f"Missing EU page for {d}"

            # Apex supporting files
            assert os.path.exists(os.path.join(outdir, "index.html"))
            assert os.path.exists(os.path.join(outdir, "404.html"))
            assert os.path.exists(os.path.join(outdir, "search-index.json"))
            assert os.path.exists(os.path.join(outdir, "calendario", "data.json"))
            assert os.path.exists(os.path.join(outdir, "sitemap.xml"))
            assert os.path.exists(os.path.join(outdir, "robots.txt"))
            assert os.path.exists(os.path.join(outdir, "assets", "style.css"))
            assert os.path.exists(os.path.join(outdir, "assets", "app.js"))

            # EU supporting files
            assert os.path.exists(os.path.join(outdir, "eu", "index.html"))
            assert os.path.exists(os.path.join(outdir, "eu", "search-index.json"))
            assert os.path.exists(os.path.join(outdir, "eu", "calendario", "data.json"))
            assert os.path.exists(os.path.join(outdir, "eu", "bilatu", "index.html"))

            # Sitemap is ES-only: no EU URLs, no hreflang clusters
            with open(os.path.join(outdir, "sitemap.xml"), encoding="utf-8") as f:
                sitemap = f.read()
            assert "2026/04/09" in sitemap
            assert "hreflang" not in sitemap
            assert "/eu/" not in sitemap

            # ES search index covers the 3-day window with apex URLs
            with open(os.path.join(outdir, "search-index.json"), encoding="utf-8") as f:
                idx = json.load(f)
            assert len(idx) == 3
            assert all(not e["url"].startswith("/eu/") for e in idx)

            # EU search index has /eu/ URLs
            with open(os.path.join(outdir, "eu", "search-index.json"), encoding="utf-8") as f:
                eu_idx = json.load(f)
            assert len(eu_idx) == 3
            assert all(e["url"].startswith("/eu/") for e in eu_idx)

    def test_default_build_keeps_only_30_days_back(self):
        """Without days_back, day pages start at today-30; nothing older is built."""
        assert generate_site.DAYS_BACK == 30
        with tempfile.TemporaryDirectory() as outdir:
            generate_site.build_site(
                today=date(2026, 4, 9), days_forward=0, outdir=outdir,
            )
            for d in (date(2026, 3, 10), date(2026, 4, 9)):
                path = os.path.join(outdir, str(d.year), f"{d.month:02d}", f"{d.day:02d}", "index.html")
                assert os.path.exists(path), f"Missing page for {d}"
            assert not os.path.exists(os.path.join(outdir, "2026", "03", "09", "index.html"))


@pytest.fixture(scope="module")
def sitio_completo():
    """Un unico build de ventana de produccion, compartido por los tests de enlaces.

    AVISO DE COSTE EN WINDOWS: este test tarda ~40 s en local y <2 s en el CI.
    No es el build (1 s) ni el crawl: es la PRIMERA lectura de los ~950 ficheros
    recien escritos, que el antivirus analiza al vuelo. Medido el 07-08-2026 —
    primera pasada 37,8 s, segunda sobre los mismos ficheros 0,1 s. No depende
    de la ruta (probado en %TEMP% y en el repo). El runner Linux de CI, que es
    donde esto es puerta de despliegue, no lo sufre.

    Para saltarlo en local: pytest tests/ --deselect tests/test_generate_site.py::TestEnlacesInternos

    El directorio esta en .gitignore y se borra al terminar.
    """
    outdir = Path(generate_site.ROOT) / ".pytest-site"
    shutil.rmtree(outdir, ignore_errors=True)
    generate_site.build_site(
        today=date(2026, 4, 9), days_back=30, days_forward=365, outdir=str(outdir),
    )
    yield outdir
    shutil.rmtree(outdir, ignore_errors=True)


class TestEnlacesInternos:
    """Ningun href interno puede apuntar a una pagina que el build no genera.

    Motivo (2026-08-07): las flechas anterior/siguiente se emitian siempre, asi
    que el primer y el ultimo dia de cada idioma enlazaban fuera del intervalo
    generado — cuatro 404 en un sitio que por lo demas no tiene ninguno. Se
    comprueba sobre el artefacto entero porque el fallo solo existe en los
    extremos, que es justo lo que un test de "un dia cualquiera" nunca visita.

    La ventana es de produccion: con una corta, el calendario y la pagina del
    domingo enlazan legitimamente fuera de lo generado y el test se llena de
    falsos positivos.
    """

    _ESTATICOS = (".xml", ".txt", ".css", ".js", ".json", ".svg", ".png",
                  ".ico", ".webmanifest")

    def _destino_rel(self, url):
        if url.endswith(self._ESTATICOS):
            return url.lstrip("/")
        if url == "/":
            return "index.html"
        return f"{url.strip('/')}/index.html"

    def test_sin_enlaces_rotos(self, sitio_completo):
        site = sitio_completo
        existen = {p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()}
        rotos = set()
        for f in site.rglob("*.html"):
            html = f.read_text(encoding="utf-8")
            for m in re.finditer(r'href="(/[^"#?]*)"', html):
                if self._destino_rel(m.group(1)) not in existen:
                    rotos.add(f"{m.group(1)}  (desde {f.relative_to(site)})")
        assert not rotos, "Enlaces internos rotos:\n  " + "\n  ".join(sorted(rotos))

    def test_los_extremos_no_llevan_flecha(self, sitio_completo):
        site = sitio_completo
        primero = site / "2026" / "03" / "10" / "index.html"
        ultimo = site / "2027" / "04" / "09" / "index.html"
        assert 'class="nav-arrow prev"' not in primero.read_text(encoding="utf-8")
        assert 'class="nav-arrow next"' not in ultimo.read_text(encoding="utf-8")
        # El del medio si las lleva las dos: la guarda no puede pasar
        # simplemente porque nadie emita flechas.
        medio = (site / "2026" / "04" / "09" / "index.html").read_text(encoding="utf-8")
        assert 'class="nav-arrow prev"' in medio
        assert 'class="nav-arrow next"' in medio


class TestRotuloAclamacion:
    """El rótulo vasco es el del libro (MMXXI): «Aleluia» o «Ebanjelio aurreko
    txatala», sin el «Aldarria —» inventado que llevaba hasta el 2026-10-25."""

    def test_rotulo_vasco_sin_prefijo_y_castellano_con_el(self):
        with tempfile.TemporaryDirectory() as outdir:
            generate_site.build_site(today=date(2027, 2, 14), days_back=0, days_forward=0, outdir=outdir)
            def rotulo(*partes):
                html = Path(outdir, *partes, "2027", "02", "14", "index.html").read_text(encoding="utf-8")
                return re.search(r'aclamacion-section">\s*<button[^>]*>\s*<span class="reading-label">([^<]*)<', html).group(1)
            assert rotulo("eu") == "Ebanjelio aurreko txatala"
            assert rotulo().startswith("Aclamación — ")
