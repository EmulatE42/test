"""
objavi.py - preuzme najnovije podatke (glavni.py) i napravi site/index.html za GitHub Pages.

Pokreće ga GitHub Actions svakog sata (.github/workflows/osvezavanje.yml), a može i lokalno:
  python objavi.py                    # preuzmi šta fali + napravi stranicu
  python objavi.py --bez-preuzimanja  # samo stranica iz postojećih podataka

Izlazni kod je 1 ako preuzimanje nije uspelo (npr. loš token) - stranica se ipak napravi
iz postojećih podataka, a GitHub ti pošalje mejl da je job pao.
"""
import argparse
import datetime
import html
import json
import numbers
import os
import sys
from zoneinfo import ZoneInfo

import numpy
import requests

import glavni

IZLAZ = os.path.join(glavni.BASE_DIR, "site")

# Koje tabele idu na stranicu: (deo naslova iz glavni.py, id sekcije, naslov na stranici)
TABELE = [
    ("UKUPNA RANG TABELA", "rang", "🏆 Ukupna rang tabela"),
    ("UČINAK I ALL-PLAY", "ucinak", "📊 Učinak (najbolje/najgore kolo, pobede u kolu, all-play)"),
    ("TABELA DUGOVANJA", "dugovanja", "💸 Dugovanja i kazne"),
    ("ZA DLAKU", "za-dlaku", f"😅 Za dlaku (razlika do {glavni.BLIZU_KAZNE_RAZLIKA} bodova na granici kazne)"),
    ("BODOVI PO ULOGAMA", "uloge", "🧩 Bodovi po ulogama"),
    ("KREDITI", "krediti", "💰 Krediti (budžet, vrednost tima, kredita na raspolaganju)"),
]


# Lepši nazivi kolona na stranici
NAZIVI_KOLONA = {"team_owner": "Vlasnik", "Odigrano_Kola": "Odigrano kola", "Ukupno_Bodova": "Ukupno bodova",
                 "Vlasnik Tima": "Vlasnik tima", "Poslednji (Kolo)": "Poslednji (kola)",
                 "Pretposlednji (Kolo)": "Pretposlednji (kola)"}


def preuzmi_podatke():
    """Isto kao 'python glavni.py' bez flagova: preuzme samo kola koja fale. Vraća True ako je uspelo."""
    args = argparse.Namespace(tournament=glavni.DEFAULT_TOURNAMENT_ID, rounds=None, last=False,
                              force=False, raw=False, list_tournaments=False)
    try:
        glavni.preuzmi(args)
        return True
    except SystemExit as e:
        print(e.code if isinstance(e.code, str) else "❌ Preuzimanje prekinuto.")
    except requests.RequestException as e:
        print(f"❌ Greška pri preuzimanju: {e}")
    return False


def nadji_tabelu(deo_naslova):
    for naslov, df in glavni.IZVOZ:
        if deo_naslova in naslov.upper():
            return df
    return None


def je_pravi_broj(v):
    return isinstance(v, numbers.Number) and not isinstance(v, (bool, numpy.bool_))


def format_vrednosti(v):
    if not je_pravi_broj(v):
        return str(v).replace(".", ",") if je_broj(v) else str(v)
    v = float(v)
    if v != v:
        return "-"
    if v.is_integer():
        return f"{int(v):,}".replace(",", ".")
    return f"{v:,.1f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def je_broj(v):
    if je_pravi_broj(v):
        return True
    return isinstance(v, str) and v[:1] in "+-" and v[1:].replace(".", "", 1).isdigit()


def html_tabele(df, istakni=None):
    """DataFrame -> <table>. istakni: {vrednost prve kolone: css klasa} za obojene redove."""
    istakni = istakni or {}
    ime_indeksa = df.index.name or "#"
    kolone = [str(c).replace("_", " ") for c in df.columns]
    zaglavlje = "".join(f"<th>{html.escape(k)}</th>" for k in [ime_indeksa] + kolone)
    redovi = []
    for idx, red in df.iterrows():
        vrednosti = list(red.values)
        klasa = istakni.get(str(vrednosti[0]), "")
        celije = [f'<td class="num idx">{html.escape(str(idx))}</td>']
        for i, v in enumerate(vrednosti):
            css = "num" if je_broj(v) else ("ime" if i == 0 else "")
            celije.append(f'<td class="{css}">{html.escape(format_vrednosti(v))}</td>')
        if str(idx) == "PROSEK LIGE" or str(vrednosti[0]) == "PROSEK LIGE":
            klasa = (klasa + " prosek").strip()
        redovi.append(f'<tr class="{klasa}">' + "".join(celije) + "</tr>")
    return (f'<div class="tabela-omot"><table><thead><tr>{zaglavlje}</tr></thead>'
            f'<tbody>{"".join(redovi)}</tbody></table></div>')


def napravi_stranicu(preuzeto):
    meta = glavni.IZVOZ_META
    kolo = meta.get("poslednje_kolo")
    sada = datetime.datetime.now(ZoneInfo("Europe/Belgrade")).strftime("%d.%m.%Y. u %H:%M")

    sekcije, nav = [], []
    for deo, sid, naslov in TABELE:
        df = nadji_tabelu(deo)
        if df is not None:
            df = df.rename(columns=NAZIVI_KOLONA)
        nav.append(f'<a href="#{sid}">{html.escape(naslov.split(" ", 1)[1].split(" (")[0])}</a>')
        istakni, napomena = {}, ""
        if sid == "dugovanja" and kolo:
            istakni = {meta["poslednji"]: "poslednji", meta["pretposlednji"]: "pretposlednji"}
            napomena = (f'<p class="napomena"><span class="oznaka poslednji">poslednji</span> u {kolo}. kolu: '
                        f'<b>{html.escape(meta["poslednji"])}</b> (200 RSD) · '
                        f'<span class="oznaka pretposlednji">pretposlednji</span>: '
                        f'<b>{html.escape(meta["pretposlednji"])}</b> (100 RSD)</p>')
        if sid == "krediti":
            napomena = '<p class="napomena">Stanje posle poslednjeg završenog kola, po trenutnim cenama.</p>'
        if sid == "uloge":
            napomena = ('<p class="napomena">Starteri uključuju kapitena (duple poene); '
                        'klupa se računa upola.</p>')
        telo = html_tabele(df, istakni) if df is not None and not df.empty else \
            '<p class="prazno">Nije bilo tesnih kola.</p>' if sid == "za-dlaku" else \
            '<p class="prazno">Nema podataka.</p>'
        sekcije.append(f'<section id="{sid}"><h2>{html.escape(naslov)}</h2>{telo}{napomena}</section>')

    napredak = meta.get("napredak")
    if napredak:
        nav.append('<a href="#napredak">Napredak</a>')
        df_mesto = nadji_tabelu("MESTO NA TABELI")
        tabela_mesta = html_tabele(df_mesto) if df_mesto is not None else ""
        sekcije.append(f'''<section id="napredak">
  <h2>📈 Napredak kroz kola</h2>
  <div class="prekidac" role="tablist">
    <button class="aktivno" data-mera="mesto">Mesto na tabeli</button>
    <button data-mera="zaostatak">Zaostatak za prvim</button>
    <button data-mera="bodovi">Ukupno bodova</button>
  </div>
  <div class="grafik"><canvas id="grafik" aria-label="Grafik napretka timova po kolima"></canvas></div>
  <details><summary>Prikaži kao tabelu (mesto posle svakog kola)</summary>{tabela_mesta}</details>
</section>''')

    status = "" if preuzeto else \
        '<p class="upozorenje">⚠️ Poslednje preuzimanje nije uspelo - prikazani su poslednji sačuvani podaci.</p>'

    return SABLON.format(
        kolo=f"posle {kolo}. kola" if kolo else "",
        sada=sada,
        status=status,
        nav="".join(nav),
        sekcije="\n".join(sekcije),
        podaci=json.dumps(napredak or {}, ensure_ascii=False).replace("</", "<\\/"),
    )


SABLON = """<!doctype html>
<html lang="sr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fantazi liga</title>
<style>
:root {{
  --page: #f9f9f9; --surface: #ffffff; --ink: #191919; --ink-2: #666666;
  --line: #e7e7e7; --axis: #c2c2c2; --accent: #257de0;
  --row-alt: #f4f6fa; --bad: #fbe0e0; --warn: #fdebd3; --head: #2b3a55;
  --s1: #257de0; --s2: #f47230; --s3: #00b894; --s4: #f2a600;
  --s5: #ee7fac; --s6: #008a17; --s7: #6a4ce2; --s8: #ec4647;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --page: #0b0b0b; --surface: #191919; --ink: #efefef; --ink-2: #9c9c9c;
    --line: #303030; --axis: #474747; --accent: #338ced;
    --row-alt: #202226; --bad: #4a2224; --warn: #47331c; --head: #2b3a55;
    --s1: #338ced; --s2: #e76624; --s3: #00a888; --s4: #d28e05;
    --s5: #e24d8b; --s6: #0aac23; --s7: #9887ef; --s8: #eb6263;
  }}
}}
:root[data-theme="dark"] {{
  --page: #0b0b0b; --surface: #191919; --ink: #efefef; --ink-2: #9c9c9c;
  --line: #303030; --axis: #474747; --accent: #338ced;
  --row-alt: #202226; --bad: #4a2224; --warn: #47331c; --head: #2b3a55;
  --s1: #338ced; --s2: #e76624; --s3: #00a888; --s4: #d28e05;
  --s5: #e24d8b; --s6: #0aac23; --s7: #9887ef; --s8: #eb6263;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--page); color: var(--ink);
  font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
header {{ padding: 28px 16px 12px; max-width: 1100px; margin: 0 auto; }}
h1 {{ margin: 0 0 4px; font-size: 26px; }}
.podnaslov {{ color: var(--ink-2); margin: 0; }}
nav {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }}
nav a {{ color: var(--ink); text-decoration: none; border: 1px solid var(--line); background: var(--surface);
  padding: 4px 12px; border-radius: 999px; font-size: 13px; }}
nav a:hover {{ border-color: var(--accent); }}
main {{ max-width: 1100px; margin: 0 auto; padding: 0 16px 40px; }}
section {{ background: var(--surface); border: 1px solid var(--line); border-radius: 12px;
  padding: 18px; margin-top: 18px; scroll-margin-top: 12px; }}
h2 {{ margin: 0 0 12px; font-size: 18px; }}
.tabela-omot {{ overflow-x: auto; }}
table {{ border-collapse: collapse; width: 100%; font-size: 14px; }}
th {{ background: var(--head); color: #fff; text-align: left; padding: 8px 10px; white-space: nowrap; font-weight: 600; }}
td {{ padding: 7px 10px; border-bottom: 1px solid var(--line); white-space: nowrap; }}
tbody tr:nth-child(even) {{ background: var(--row-alt); }}
td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
td.idx {{ color: var(--ink-2); width: 1%; }}
td.ime {{ font-weight: 600; }}
tr.poslednji, tr.poslednji:nth-child(even) {{ background: var(--bad); }}
tr.pretposlednji, tr.pretposlednji:nth-child(even) {{ background: var(--warn); }}
tr.prosek td {{ font-style: italic; color: var(--ink-2); border-top: 2px solid var(--axis); }}
.napomena {{ color: var(--ink-2); font-size: 13px; margin: 10px 0 0; }}
.oznaka {{ padding: 1px 6px; border-radius: 4px; color: var(--ink); }}
.oznaka.poslednji {{ background: var(--bad); }}
.oznaka.pretposlednji {{ background: var(--warn); }}
.prazno {{ color: var(--ink-2); margin: 0; }}
.upozorenje {{ background: var(--warn); padding: 8px 12px; border-radius: 8px; margin: 12px 0 0; }}
.prekidac {{ display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; margin-bottom: 12px; flex-wrap: wrap; }}
.prekidac button {{ background: none; border: 0; color: var(--ink-2); padding: 6px 12px; font: inherit; font-size: 13px; cursor: pointer; }}
.prekidac button.aktivno {{ background: var(--accent); color: #fff; }}
.grafik {{ position: relative; height: 420px; }}
details {{ margin-top: 12px; }}
summary {{ cursor: pointer; color: var(--ink-2); font-size: 13px; }}
details .tabela-omot {{ margin-top: 10px; }}
footer {{ text-align: center; color: var(--ink-2); font-size: 12px; padding: 0 16px 30px; }}
@media (max-width: 600px) {{ .grafik {{ height: 340px; }} section {{ padding: 14px; }} h1 {{ font-size: 22px; }} }}
</style>
</head>
<body>
<header>
  <h1>🏀 Fantazi liga {kolo}</h1>
  <p class="podnaslov">Ažurirano {sada} · osvežava se automatski svakog sata</p>
  {status}
  <nav>{nav}</nav>
</header>
<main>
{sekcije}
</main>
<footer>Podaci: EuroLeague Fantasy · stranicu pravi objavi.py preko GitHub Actions</footer>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<script>
const PODACI = {podaci};
(function () {{
  if (!PODACI.kola || !window.Chart) return;
  const platno = document.getElementById("grafik");
  let mera = "mesto", grafik = null;
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const OZNAKE = {{ mesto: "Mesto", zaostatak: "Zaostatak za prvim (bodovi)", bodovi: "Ukupno bodova" }};

  function nacrtaj() {{
    if (grafik) grafik.destroy();
    const linija = css("--line"), tekst = css("--ink-2"), povrsina = css("--surface");
    const skupovi = PODACI.redosled.map((ime, i) => {{
      const boja = css("--s" + ((i % 8) + 1));
      return {{ label: ime, data: PODACI[mera][ime], borderColor: boja, backgroundColor: boja,
        borderWidth: 2, pointRadius: 4, pointHoverRadius: 6, pointBorderColor: povrsina,
        pointBorderWidth: 2, tension: mera === "mesto" ? 0 : 0.2, clip: 8 }};
    }});
    const n = PODACI.redosled.length;
    grafik = new Chart(platno, {{
      type: "line",
      data: {{ labels: PODACI.kola.map(k => k + ". kolo"), datasets: skupovi }},
      options: {{
        maintainAspectRatio: false, animation: false, layout: {{ padding: {{ top: 8, bottom: 4 }} }},
        interaction: {{ mode: "index", intersect: false }},
        plugins: {{
          legend: {{ position: "bottom", labels: {{ color: tekst, usePointStyle: true, boxWidth: 8, padding: 14 }} }},
          tooltip: {{
            itemSort: (a, b) => mera === "bodovi" ? b.parsed.y - a.parsed.y : a.parsed.y - b.parsed.y,
            callbacks: {{ label: c => " " + c.dataset.label + ": " +
              (mera === "mesto" ? c.parsed.y + ". mesto" : c.parsed.y.toLocaleString("sr-RS") + " b") }}
          }}
        }},
        scales: {{
          x: {{ grid: {{ color: linija }}, ticks: {{ color: tekst }} }},
          y: {{
            reverse: mera !== "bodovi",
            min: mera === "mesto" ? 1 : undefined, max: mera === "mesto" ? n : undefined,
            ticks: {{ color: tekst, stepSize: mera === "mesto" ? 1 : undefined }},
            grid: {{ color: linija }},
            title: {{ display: true, text: OZNAKE[mera], color: tekst }}
          }}
        }}
      }}
    }});
  }}

  document.querySelectorAll(".prekidac button").forEach(b => b.addEventListener("click", () => {{
    document.querySelectorAll(".prekidac button").forEach(x => x.classList.toggle("aktivno", x === b));
    mera = b.dataset.mera;
    nacrtaj();
  }}));
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", nacrtaj);
  nacrtaj();
}})();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description="Preuzmi podatke i napravi stranicu za GitHub Pages")
    ap.add_argument("--bez-preuzimanja", action="store_true", help="samo stranica iz postojećih podataka")
    args = ap.parse_args()

    preuzeto = True if args.bez_preuzimanja else preuzmi_podatke()
    glavni.obradi_podatke()

    os.makedirs(IZLAZ, exist_ok=True)
    with open(os.path.join(IZLAZ, "index.html"), "w", encoding="utf-8") as f:
        f.write(napravi_stranicu(preuzeto))
    print(f"\n🌐 Stranica: {os.path.relpath(os.path.join(IZLAZ, 'index.html'))}")

    if not preuzeto:
        sys.exit(1)


if __name__ == "__main__":
    main()
