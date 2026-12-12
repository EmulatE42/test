"""
glavni.py - sve u jednom:
  1) preuzme podatke sa EuroLeague Fantasy API-ja u podaci2/<kolo>.json
  2) ispiše rang tabelu, tabelu dugovanja i top igrače po pozicijama
  3) statistike: učinak / all-play, za dlaku, napredak kroz kola (+ grafik),
     bodovi po ulogama, kapiteni, transferi, vlasništvo,
     svi igrači Evrolige (vrednost, propušteni igrači)

Šta se preuzima za svako kolo:
  podaci2/<kolo>.json        - timovi iz lige: sastav (sa ID igrača, cenom, klubom),
                               globalni rang, tačni transferi (trades_in / trades_out)
  podaci_igraci/<kolo>.json  - statistika SVIH igrača Evrolige u tom kolu
                               (fantasy poeni, cena, promena cene, poeni, skokovi...)

Original (pre statistika) je sačuvan u glavni_original.py.

Primeri:
  python glavni.py                     # preuzmi SAMO kola koja fale + tabele (Run dugme)
  python glavni.py --last              # samo poslednje završeno kolo (ako fali) + tabele
  python glavni.py --force             # ponovo preuzmi SVA kola + tabele
  python glavni.py -r 15 16            # ponovo preuzmi konkretna kola + tabele
  python glavni.py --bez-preuzimanja   # samo tabele iz postojećih podaci2/ fajlova (bez predloga)
  python glavni.py --predlog           # samo predlog transfera za sledeće kolo
  python glavni.py --list-tournaments  # prikaži lige i njihove ID-jeve

Ako preuzimanje ne uspe (npr. istekao token), tabele se svejedno ispišu
iz podataka koji su već u podaci2/.

TOKEN se NE čuva u kodu:
  - na GitHub-u: Settings -> Secrets and variables -> Actions -> FANTASY_TOKEN
  - lokalno: fajl .env pored glavni.py sa linijom  FANTASY_TOKEN=Bearer XXXXX
    (.env je u .gitignore i nikad ne ide na GitHub)
  Token se uzima ovako: uloguj se na https://euroleaguefantasy.euroleaguebasketball.net,
  DevTools (Cmd+Opt+I) -> Network -> filter: fantaking-api -> Request Headers -> Authorization.
"""
import argparse
import glob
import json
import math
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")
import pandas as pd  # noqa: E402
import requests  # noqa: E402


API = "https://fantaking-api.dunkest.com/api/v1"
LEAGUE_ID = 10  # EuroLeague (ne menjati - ID takmičenja, ne tvoje lige)
FOLDER_PATH = "podaci2"
RAW_FOLDER = "podaci_raw"
PODACI_IGRACI_FOLDER = "podaci_igraci"
RASPORED_FOLDER = "podaci_raspored"
MARKER_PREDLOGA = "### PODACI ZA PROVERU (ne menjati) ###"
PREDLOZI_FOLDER = "predlozi"            # predlozi/<kolo>.txt - predlog, snima se samo PRE početka kola
SLIKE_DUGOVANJA_FOLDER = "slikeDugovanja"
SLIKE_STATISTIKA_FOLDER = "slikeStatistika"
TOKEN = ""  # NE upisuj token ovde! Čita se iz FANTASY_TOKEN (GitHub secret ili lokalni .env fajl)

# Podrazumevana liga (tournament) - upiši ID da ne moraš da kucaš -t svaki put
DEFAULT_TOURNAMENT_ID = 193697

# Pokretanje bez flagova preuzima kola koja nemamo (ili su u starom formatu) i UVEK ponovo
# preuzima poslednje završeno kolo (ispravke statistike). Ostala kompletna kola se preskaču;
# --force ili -r <kolo> ih preuzimaju ponovo.
UVEK_OSVEZI_POSLEDNJE_KOLO = False    # False = i poslednje kolo se preskače ako je kompletno

# Podešavanja statistika
TOP_IGRACA = 1000               # koliko igrača po poziciji prikazati u top tabeli
BLIZU_KAZNE_RAZLIKA = 5         # "za dlaku" = razlika do toliko bodova
TRANSFER_PROZOR = 3             # koliko kola (od kola transfera) se gleda učinak transfera
STARTNI_KREDITI = 100           # budžet na početku sezone

# Predlog transfera - polazi od tvog tima iz poslednjeg završenog kola
PREDLOG_UVEK = True             # True = predlog se štampa na kraju svakog pokretanja (treba internet)
PREDLOG_FORMA_KOLA = 3          # koliko poslednjih kola čini "formu"
PREDLOG_TEZINA_FORME = 0.5      # 0 = samo prosek sezone, 1 = samo forma
PREDLOG_UCESCE = True           # množi očekivanje sa "učešćem" (koliko često igrač stvarno igra)
PREDLOG_UCESCE_KOLA = 5         # učešće = 70% iz poslednjih toliko kola + 30% iz cele sezone
PREDLOG_MAX_TRANSFERA = None    # None = koliko igra dozvoljava u kolu (obično 4)
PREDLOG_MIN_DOBITAK = 0.0       # transferi se ne prenose u sledeće kolo -> uzmi svaki koji donosi plus
PREDLOG_KANDIDATA = 30          # koliko najboljih kandidata po poziciji se razmatra
PREDLOG_SIRINA_PRETRAGE = 40    # koliko najboljih kombinacija se nosi u svaki sledeći korak
# Dozvoljene startne petorke (bekovi, krila, centri) i množioci uloga
FORMACIJE = [(2, 2, 1), (3, 1, 1), (1, 3, 1), (2, 1, 2), (1, 2, 2)]
# Trener: bodovi po rezultatu (proverreno na svim trenerima ove sezone; produžetak = kao 1-10)
TRENER_POBEDA = {"1-10": 10, "11-20": 20, "20+": 25}
TRENER_PORAZ = {"1-10": -5, "11-20": -10, "20+": -20}
TRENER_POLUZIVOT = 8            # utakmica stara toliko kola vredi upola manje u oceni snage timova

# Ako se ime sa API-ja razlikuje od imena u starim JSON fajlovima
# (npr. dijakritici), mapiraj ga ovde da bi se bodovi sabirali zajedno.
OWNER_ALIASES = {
    # "MIROSLAV KOŠPIĆ": "MIROSLAV KOSPIC",
}

POSITION_MAP = {
    1: "G", "1": "G", "g": "G", "guard": "G",
    2: "F", "2": "F", "f": "F", "forward": "F",
    3: "C", "3": "C", "c": "C", "center": "C",
    4: "HC", "4": "HC", "hc": "HC", "head coach": "HC", "coach": "HC",
}

API_PAUZA = 0.3          # sekundi između zahteva (da API ne vrati 429)
API_MAX_POKUSAJA = 6     # koliko puta ponoviti zahtev posle 429

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Izvoz za objavi.py (GitHub Pages): svaka odštampana tabela se pamti ovde
IZVOZ = []        # lista (naslov, DataFrame)
IZVOZ_META = {}   # dodatni podaci (poslednje kolo, kažnjeni, napredak po kolima)


# ------------------------------------------------------------------
# HTTP
# ------------------------------------------------------------------
class Api:
    def __init__(self, token=None, raw=False):
        self.s = requests.Session()
        self.s.headers.update({
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
            "Origin": "https://euroleaguefantasy.euroleaguebasketball.net",
            "Referer": "https://euroleaguefantasy.euroleaguebasketball.net/",
        })
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"
        self.raw = raw

    def get(self, path, params=None, raw_name=None):
        # API ograničava broj zahteva (429 Too Many Requests) -> sačekaj i probaj ponovo
        for pokusaj in range(API_MAX_POKUSAJA):
            time.sleep(API_PAUZA)
            r = self.s.get(API + path, params=params, timeout=30)
            if r.status_code != 429:
                break
            try:
                cekaj = float(r.headers.get("Retry-After") or 0)
            except ValueError:
                cekaj = 0
            cekaj = max(cekaj, 5 * (pokusaj + 1))
            print(f"   ⏳ API traži pauzu (429) - čekam {cekaj:g}s...")
            time.sleep(cekaj)
        if r.status_code == 401:
            sys.exit("❌ 401 Unauthenticated - token je istekao ili je pogrešan. Uzmi novi (vidi uputstvo na vrhu glavni.py).")
        r.raise_for_status()
        data = r.json()
        if self.raw and raw_name:
            os.makedirs(os.path.join(BASE_DIR, RAW_FOLDER), exist_ok=True)
            with open(os.path.join(BASE_DIR, RAW_FOLDER, raw_name + ".json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        return data


def unwrap(obj):
    """Skida {"data": ...} omotač (može biti i duplo)."""
    while isinstance(obj, dict) and "data" in obj and len(obj) <= 3 and not {"starters", "players"} & obj.keys():
        obj = obj["data"]
    return obj


def procitaj_env_fajl():
    """Lokalno: FANTASY_TOKEN iz .env fajla pored glavni.py (ako nije već u okruženju)."""
    putanja = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(putanja):
        return None
    with open(putanja, encoding="utf-8") as f:
        for linija in f:
            kljuc, _, vrednost = linija.strip().partition("=")
            if kljuc.strip() == "FANTASY_TOKEN":
                return vrednost.strip().strip('"').strip("'")
    return None


def load_token():
    token = (os.environ.get("FANTASY_TOKEN") or procitaj_env_fajl() or TOKEN or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        sys.exit("❌ Nema tokena. Postavi FANTASY_TOKEN (GitHub secret ili .env - uputstvo je na vrhu glavni.py).")
    return token


# ------------------------------------------------------------------
# Kola (matchdays)
# ------------------------------------------------------------------
def get_league_config(api):
    return unwrap(api.get(f"/leagues/{LEAGUE_ID}/config"))


def matchday_id_for(api, config, number):
    """Broj kola -> ID kola. Config ima listu svih kola; ako je nema, proveri preko rasporeda."""
    for md in config.get("matchdays") or []:
        if md.get("number") == number:
            return md["id"]
    ref = config.get("previous_matchday") or config["current_matchday"]
    guess = ref["id"] - (ref["number"] - number)
    try:
        md = unwrap(api.get(f"/schedules/{config['current_schedule_id']}/matchdays/{guess}"))
        if md.get("number") == number:
            return guess
    except requests.HTTPError:
        pass
    sys.exit(f"❌ Ne mogu da nađem ID za kolo {number}.")


# ------------------------------------------------------------------
# Lige
# ------------------------------------------------------------------
def list_tournaments(api):
    teams = unwrap(api.get("/user/fantasy-teams", params={"league": LEAGUE_ID, "game_mode": 1},
                         raw_name="user_fantasy_teams"))
    if isinstance(teams, dict):
        teams = teams.get("fantasy_teams") or teams.get("items") or list(teams.values())
    if not teams:
        print("Nema fantasy timova na ovom nalogu.")
        return
    for t in teams:
        if not isinstance(t, dict):
            continue
        print(f"\n🏀 Tvoj tim: {t.get('name')} (fantasy_team_id={t.get('id')})")
        tours = unwrap(api.get(f"/fantasy-teams/{t['id']}/tournaments", raw_name=f"tournaments_{t['id']}"))
        if isinstance(tours, dict):
            tours = tours.get("tournaments") or tours.get("items") or []
        for tr in tours:
            n = tr.get("num_fantasy_teams") or tr.get("num_participants") or ""
            print(f"   - {tr.get('name'):<40} tournament_id={tr.get('id')}  {n}")


def get_standings(api, tournament_id, md_id, md_number):
    """Svi timovi u ligi za dato kolo (sa paginacijom)."""
    rows, cursor, page = [], None, 0
    while True:
        params = {"matchday": md_id}
        if cursor:
            params["cursor"] = cursor
        resp = api.get(f"/tournaments/{tournament_id}/standings", params=params,
                       raw_name=f"standings_md{md_number}_p{page}")
        data = resp.get("data", resp) if isinstance(resp, dict) else resp
        if isinstance(data, dict):
            data = data.get("data") or data.get("standings") or []
        rows.extend(data)
        meta = (resp.get("meta") or {}) if isinstance(resp, dict) else {}
        cursor = meta.get("next_cursor")
        page += 1
        if not cursor:
            return rows


# ------------------------------------------------------------------
# Roster -> format kao iz Gemini-ja
# ------------------------------------------------------------------
def norm_position(p, default=None):
    if isinstance(p, dict):
        p = p.get("name") or p.get("abbreviation") or p.get("id")
    if p is None:
        return default
    return POSITION_MAP.get(p if isinstance(p, int) else str(p).strip().lower(), str(p).upper())


def player_name(p):
    return (p.get("last_name") or p.get("first_name") or p.get("name") or "?").strip()


def to_float(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return 0.0


# Raspored u /roster/preview (court_position):
#   1-5 = starteri, 6 = 6th man, 7-10 = klupa, 11 = trener
# API vraća "sirove" poene; kao na ekranu (i u starim JSON-ima):
#   kapiten x captain_multiplier (2), klupa (7-10) x BENCH_MULTIPLIER
BENCH_MULTIPLIER = 0.5


def role_for(p):
    pos = norm_position(p.get("position"))
    cp = p.get("court_position") or 0
    if pos == "HC":
        return "coach"
    if cp <= 5:
        return "starter"
    if cp == 6:
        return "6th man"
    return "bench"


def player_entry(p):
    role = role_for(p)
    pts = to_float(p.get("pts"))
    if p.get("is_captain"):
        pts *= p.get("captain_multiplier") or 2
    if role == "bench":
        pts *= BENCH_MULTIPLIER
    full_name = f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip()
    return {
        "name": player_name(p),
        "position": "HC" if role == "coach" else norm_position(p.get("position"), "?"),
        "points": round(pts, 2),
        "role": role,
        "captain": bool(p.get("is_captain")),
        # sirovi poeni (bez kapiten x2 i klupa x0.5) i puno ime - za statistike
        "raw_points": to_float(p.get("pts")),
        "full_name": full_name or None,
        "player_id": p.get("id"),
        "quotation": p.get("quotation"),                    # cena (krediti)
        "club": (p.get("team") or {}).get("abbreviation"),
        "opponent": (p.get("opponent") or {}).get("abbreviation"),
    }


def trade_player(p):
    """Igrač iz /trades/preview (doveden ili otpušten)."""
    full_name = f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip()
    return {
        "player_id": p.get("id"),
        "name": player_name(p),
        "full_name": full_name or None,
        "position": norm_position(p.get("position"), "?"),
        "club": (p.get("team") or {}).get("abbreviation"),
        "quotation": p.get("quotation"),
    }


ROLE_ORDER = {"starter": 0, "6th man": 1, "coach": 2, "bench": 3}


def parse_roster(roster):
    r = unwrap(roster)
    players = [player_entry(p) for p in sorted(r.get("players") or [], key=lambda p: p.get("court_position") or 99)]
    players.sort(key=lambda p: ROLE_ORDER[p["role"]])  # stabilno: zadržava court_position redosled
    return players


def owner_name(row):
    u = row.get("user") or {}
    name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() or u.get("username") or "?"
    name = name.upper()
    return OWNER_ALIASES.get(name, name)


def fetch_round(api, tournament_id, config, number):
    md_id = matchday_id_for(api, config, number)
    print(f"\n📥 Kolo {number} (matchday_id={md_id})")
    rows = get_standings(api, tournament_id, md_id, number)
    result = []
    for row in rows:
        ft_id = row.get("id")
        total = to_float(row.get("matchday_pts"))
        r = {}
        try:
            roster = api.get(f"/fantasy-teams/{ft_id}/matchdays/{md_id}/roster/preview",
                             raw_name=f"roster_md{number}_{ft_id}")
            players = parse_roster(roster)
            r = unwrap(roster)
        except requests.HTTPError as e:
            print(f"   ⚠️  {row.get('name')}: roster nije dostupan ({e.response.status_code})")
            players = []

        # Tačni transferi napravljeni PRED ovo kolo (None = nije dostupno)
        trades_in = trades_out = None
        try:
            tr = unwrap(api.get(f"/fantasy-teams/{ft_id}/matchdays/{md_id}/trades/preview",
                                raw_name=f"trades_md{number}_{ft_id}"))
            trades_in = [trade_player(p) for p in tr.get("in") or []]
            trades_out = [trade_player(p) for p in tr.get("out") or []]
        except requests.HTTPError as e:
            print(f"   ⚠️  {row.get('name')}: transferi nisu dostupni ({e.response.status_code})")

        team = {
            "team_owner": owner_name(row),
            "team_name": row.get("name"),
            "round": number,
            "total_points": total,
            "players": players,
            "fantasy_team_id": ft_id,
            "season_points": to_float(row.get("total_pts")),
            "global_rank": r.get("position"),           # rang među svim timovima u igri
            "team_value_change": r.get("plus"),         # promena vrednosti tima u kolu
            "num_trades": r.get("trades"),
            "wildcard_used": r.get("wildcard_used"),
            "trades_in": trades_in,
            "trades_out": trades_out,
        }
        s = round(sum(p["points"] for p in players), 2)
        check = "✅" if abs(s - total) < 0.05 else f"⚠️  zbir igrača={s}"
        rang = f"global #{team['global_rank']}" if team['global_rank'] else ""
        n_tr = len(trades_in) if trades_in is not None else "?"
        print(f"   {team['team_owner']:<22} {str(team['team_name']):<25} {total:>7}  {check}  "
              f"{rang}  transfera: {n_tr}")
        result.append(team)
    return result


def to_num(v):
    """'+0.9' -> 0.9, '-' -> None."""
    if v in (None, "", "-"):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_player_stats(api, config, number):
    """Statistika SVIH igrača Evrolige za jedno kolo (tabela 'Stats' u aplikaciji)."""
    md_id = matchday_id_for(api, config, number)
    comp = config.get("current_competition_id")
    players, page = [], 1
    while True:
        resp = api.get(f"/competitions/{comp}/stats/players/table",
                       params={"stats_type": "tot", "matchdays": md_id, "page": page,
                               "per_page": 100, "quotations": "0,100"},
                       raw_name=f"stats_md{number}_p{page}")
        data = resp.get("data") or {}
        cols = data.get("columns") or []
        for p in data.get("players") or []:
            rec = dict(zip(cols, p.get("row") or []))
            ig = {
                "player_id": p.get("id"),
                "name": rec.get("name"),
                "position": norm_position(rec.get("position"), "?"),
                "club": rec.get("team"),
            }
            for k in cols:
                if k not in ("rank", "name", "position", "team"):
                    ig[k] = to_num(rec.get(k))
            players.append(ig)
        meta = resp.get("meta") or {}
        if page >= (meta.get("last_page") or 1):
            break
        page += 1
    return {"round": number, "matchday_id": md_id, "players": players}



# ==================================================================
# ANALIZA
# ==================================================================
def ucitaj_podatke(folder_path):
    sve_runde = []
    json_fajlovi = glob.glob(os.path.join(folder_path, "*.json"))

    for fajl in json_fajlovi:
        with open(fajl, 'r', encoding='utf-8') as f:
            data = json.load(f)
            if isinstance(data, list):
                sve_runde.extend(data)
            elif isinstance(data, dict):
                sve_runde.append(data)

    return sve_runde


def sacuvaj_sliku_dugovanja(df_kazne, kolo, poslednji, pretposlednji):
    """Snima tabelu dugovanja kao slikeDugovanja/<kolo>.png.
    Red poslednjeg u tom kolu je crven, pretposlednjeg narandžast."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    kolone = ['Vlasnik Tima', 'Ukupan Dug (RSD)', 'Poslednji (Kolo)', 'Pretposlednji (Kolo)']
    redovi = [[str(i)] + [str(v) for v in red] for i, red in zip(df_kazne.index, df_kazne[kolone].values.tolist())]
    zaglavlje = ['#', 'Vlasnik tima', 'Ukupan dug (RSD)', 'Poslednji (kolo)', 'Pretposlednji (kolo)']

    visina_reda = 0.5
    visina_tabele = visina_reda * (len(redovi) + 1)
    fig = plt.figure(figsize=(12, visina_tabele + 1.4), dpi=150)
    fig.patch.set_facecolor("white")
    ukupno = visina_tabele + 1.4
    ax = fig.add_axes([0.02, 0.6 / ukupno, 0.96, visina_tabele / ukupno])
    ax.axis("off")
    fig.text(0.5, 1 - 0.4 / ukupno, f"Tabela dugovanja posle {kolo}. kola",
             ha="center", va="center", fontsize=17, fontweight="bold")

    tabela = ax.table(cellText=redovi, colLabels=zaglavlje, cellLoc="center",
                      colWidths=[0.05, 0.25, 0.2, 0.25, 0.25], bbox=[0, 0, 1, 1])
    tabela.auto_set_font_size(False)
    tabela.set_fontsize(12)

    for (r, c), cell in tabela.get_celld().items():
        cell.set_edgecolor("#d0d0d0")
        if r == 0:
            cell.set_facecolor("#2b3a55")
            cell.set_text_props(color="white", fontweight="bold")
            continue
        vlasnik = redovi[r - 1][1]
        if vlasnik == poslednji:
            cell.set_facecolor("#f8d0d0")
        elif vlasnik == pretposlednji:
            cell.set_facecolor("#fde5c8")
        else:
            cell.set_facecolor("#ffffff" if r % 2 else "#f4f6fa")
        if c == 1:
            cell.set_text_props(ha="left")
            cell.PAD = 0.04
        if c == 2:
            cell.set_text_props(fontweight="bold")

    fig.text(0.5, 0.25 / ukupno,
             f"{kolo}. kolo:  poslednji {poslednji} (200 RSD)  ·  pretposlednji {pretposlednji} (100 RSD)",
             ha="center", fontsize=10, color="#555555")

    folder = os.path.join(BASE_DIR, SLIKE_DUGOVANJA_FOLDER)
    os.makedirs(folder, exist_ok=True)
    putanja = os.path.join(folder, f"{kolo}.png")
    fig.savefig(putanja, facecolor="white")
    plt.close(fig)
    print(f"🖼️  Slika tabele dugovanja: {SLIKE_DUGOVANJA_FOLDER}/{kolo}.png")


def obradi_podatke():
    podaci = ucitaj_podatke(os.path.join(BASE_DIR, FOLDER_PATH))

    if not podaci:
        print(f"Nisu pronađeni JSON fajlovi u folderu '{FOLDER_PATH}'!")
        return

    # DataFrame za timove i kola
    df = pd.DataFrame(podaci)
    df['round'] = df['round'].astype(int)
    df['total_points'] = df['total_points'].astype(float)

    # ==========================================
    # 1. RANG TABELA (Ukupno bodova iz svih kola)
    # ==========================================
    ukp_bodovi = df.groupby('team_owner').agg(
        Odigrano_Kola=('round', 'count'),
        Ukupno_Bodova=('total_points', 'sum')
    ).reset_index()

    ukp_bodovi = ukp_bodovi.sort_values(by='Ukupno_Bodova', ascending=False).reset_index(drop=True)
    ukp_bodovi.index += 1
    ukp_bodovi.index.name = 'Rang'

    print("\n" + "=" * 55)
    print("🏆 UKUPNA RANG TABELA (SVI BODOVI)")
    print("=" * 55)
    print(ukp_bodovi.to_markdown(tablefmt="grid"))
    IZVOZ.append(("🏆 UKUPNA RANG TABELA (SVI BODOVI)", ukp_bodovi.copy()))

    tabela_ucinka(df)

    # ==========================================
    # 2. TABELA DUGOVANJA I KAZNI
    # ==========================================
    kazne_po_vlasniku = {owner: {'poslednji_kola': [], 'pretposlednji_kola': [], 'dug': 0}
                         for owner in df['team_owner'].unique()}

    runde = sorted(df['round'].unique())

    for r in runde:
        df_runda = df[df['round'] == r].sort_values(by='total_points', ascending=True).reset_index(drop=True)

        if len(df_runda) >= 2:
            # Poslednji (najgori) - 200 dinara
            poslednji = df_runda.iloc[0]['team_owner']
            kazne_po_vlasniku[poslednji]['poslednji_kola'].append(r)
            kazne_po_vlasniku[poslednji]['dug'] += 200

            # Pretposlednji - 100 dinara
            pretposlednji = df_runda.iloc[1]['team_owner']
            kazne_po_vlasniku[pretposlednji]['pretposlednji_kola'].append(r)
            kazne_po_vlasniku[pretposlednji]['dug'] += 100

    prikaz_kazni = []
    for owner, stats in kazne_po_vlasniku.items():
        prikaz_kazni.append({
            'Vlasnik Tima': owner,
            'Ukupan Dug (RSD)': stats['dug'],
            'Poslednji (Kolo)': ", ".join(map(str, stats['poslednji_kola'])) if stats['poslednji_kola'] else "-",
            'Pretposlednji (Kolo)': ", ".join(map(str, stats['pretposlednji_kola'])) if stats['pretposlednji_kola'] else "-"
        })

    df_kazne = pd.DataFrame(prikaz_kazni)
    df_kazne = df_kazne.sort_values(by='Ukupan Dug (RSD)', ascending=False).reset_index(drop=True)
    df_kazne.index += 1

    print("\n" + "=" * 55)
    print("💸 TABELA DUGOVANJA I KAZNI")
    print("=" * 55)
    print(df_kazne.to_markdown(tablefmt="grid"))
    IZVOZ.append(("💸 TABELA DUGOVANJA I KAZNI", df_kazne.copy()))

    # Slika tabele dugovanja za poslednje kolo
    poslednje_kolo = int(runde[-1])
    df_posl = df[df['round'] == poslednje_kolo].sort_values(by='total_points', ascending=True)
    IZVOZ_META.update(poslednje_kolo=poslednje_kolo, poslednji=df_posl.iloc[0]['team_owner'],
                      pretposlednji=df_posl.iloc[1]['team_owner'])
    sacuvaj_sliku_dugovanja(df_kazne, poslednje_kolo,
                            df_posl.iloc[0]['team_owner'], df_posl.iloc[1]['team_owner'])

    tabela_za_dlaku(df)
    tabela_napretka(df, poslednje_kolo)

    # ==========================================
    # 3. STATISTIKE IGRAČA
    # ==========================================
    df_igr = napravi_df_igraca(podaci)
    if df_igr.empty:
        return
    df_svi = ucitaj_statistike_igraca()
    tabela_uloga(df_igr)
    tabela_kapitena(df_igr)
    tabela_transfera(df_igr, podaci, df_svi)
    tabela_kredita(podaci, df_svi)
    tabela_vlasnistva(df_igr)
    tabela_top_igraca(df_igr)
    tabela_svih_igraca(df_svi, df_igr)
    tabela_provere_predloga(podaci)


# ==================================================================
# STATISTIKE
# ==================================================================
def naslov(tekst):
    IZVOZ_META['_naslov'] = tekst
    print("\n" + "=" * 55)
    print(tekst)
    print("=" * 55)


def stampaj(df_tab):
    df_tab = df_tab.copy()
    df_tab.index = range(1, len(df_tab) + 1)
    IZVOZ.append((IZVOZ_META.get('_naslov', ''), df_tab))
    print(df_tab.to_markdown(tablefmt="grid"))


def sirovi_poeni(igrac):
    """Poeni bez kapiten x2 / klupa x0.5. Stari JSON-i nemaju raw_points pa se izračuna unazad."""
    if igrac.get('raw_points') is not None:
        return float(igrac['raw_points'])
    pts = float(igrac['points'])
    if igrac.get('captain'):
        pts /= 2
    if igrac.get('role') == 'bench':
        pts /= BENCH_MULTIPLIER
    return round(pts, 2)


def napravi_df_igraca(podaci):
    """Jedan red = jedan igrač u jednom timu u jednom kolu."""
    redovi = []
    for tim in podaci:
        for ig in tim.get('players', []):
            full = ig.get('full_name')
            redovi.append({
                'owner': tim['team_owner'],
                'round': int(tim['round']),
                'name': ig['name'],
                'full_name': full if isinstance(full, str) and full else None,
                'position': ig['position'],
                'role': ig.get('role'),
                'captain': bool(ig.get('captain')),
                'points': float(ig['points']),
                'raw': sirovi_poeni(ig),
                'player_id': ig.get('player_id'),
                'quotation': ig.get('quotation'),
                'club': ig.get('club'),
            })
    df = pd.DataFrame(redovi)
    if df.empty:
        return df

    # Ključ igrača: puno ime + pozicija (da se dva "Jones" ne spoje).
    # Stari fajlovi imaju samo prezime -> ako je (prezime, pozicija) jednoznačno
    # povezano sa punim imenom iz novijih fajlova, koristi to puno ime.
    sa_imenom = df.dropna(subset=['full_name'])
    jednoznacno = {}
    for (ime, poz), g in sa_imenom.groupby(['name', 'position']):
        imena = g['full_name'].unique()
        if len(imena) == 1:
            jednoznacno[(ime, poz)] = imena[0]

    def prikaz(r):
        return r['full_name'] or jednoznacno.get((r['name'], r['position']), r['name'])

    df['display'] = df.apply(prikaz, axis=1)

    # ID igrača sa API-ja je najsigurniji ključ. Stari fajlovi ga nemaju -> ako je
    # (prezime, pozicija) jednoznačno povezano sa ID-jem iz novijih fajlova, koristi taj ID.
    id_mapa = {}
    for (ime, poz), g in df.dropna(subset=['player_id']).groupby(['name', 'position']):
        ids = g['player_id'].unique()
        if len(ids) == 1:
            id_mapa[(ime, poz)] = ids[0]
    df['player_id'] = df.apply(lambda r: r['player_id'] if pd.notna(r['player_id'])
                               else id_mapa.get((r['name'], r['position'])), axis=1)
    df['key'] = df.apply(lambda r: f"id:{int(r['player_id'])}" if pd.notna(r['player_id'])
                         else r['display'] + "|" + r['position'], axis=1)
    return df


def ucitaj_statistike_igraca():
    """podaci_igraci/<kolo>.json -> jedan red = jedan igrač Evrolige u jednom kolu."""
    redovi = []
    for fajl in glob.glob(os.path.join(BASE_DIR, PODACI_IGRACI_FOLDER, "*.json")):
        with open(fajl, encoding='utf-8') as f:
            d = json.load(f)
        for p in d.get('players', []):
            redovi.append({**p, 'round': int(d['round'])})
    return pd.DataFrame(redovi)


def tabela_ucinka(df):
    """Prosek, konzistentnost, najbolje/najgore kolo, pobede u kolu i all-play rekord."""
    piv = df.pivot_table(index='team_owner', columns='round', values='total_points', aggfunc='sum')
    mesto = piv.rank(ascending=False, method='min')
    pobedjeni = piv.rank(method='average') - 1          # koliko timova si nadjačao (nerešeno = 0.5)
    protivnika = piv.notna().sum() - 1
    porazi = protivnika - pobedjeni

    redovi = []
    for o in piv.index:
        bod = piv.loc[o].dropna()
        w, l = pobedjeni.loc[o].sum(), porazi.loc[o].sum()
        redovi.append({
            'Vlasnik': o,
            'Prosek': round(bod.mean(), 1),
            'Std (manje = stabilnije)': round(bod.std(), 1),
            'Najbolje (kolo)': f"{bod.max():g} ({bod.idxmax()})",
            'Najgore (kolo)': f"{bod.min():g} ({bod.idxmin()})",
            'Pobede u kolu': int((mesto.loc[o] == 1).sum()),
            'Prosečno mesto': round(mesto.loc[o].mean(), 2),
            'All-play W-L': f"{w:g}-{l:g}",
            'All-play %': round(100 * w / (w + l), 1) if w + l else 0.0,
        })
    t = pd.DataFrame(redovi).sort_values('All-play %', ascending=False)

    naslov("📊 UČINAK I ALL-PLAY (svako kolo protiv svih ostalih)")
    stampaj(t)
    print("All-play: kao da u svakom kolu igraš protiv svih ostalih timova - meri snagu bez sreće.")


def tabela_za_dlaku(df):
    """Kola u kojima je granica kazne bila tesna."""
    dogadjaji = []
    for r, g in df.groupby('round'):
        g = g.sort_values('total_points')
        if len(g) < 3:
            continue
        posl, pretp, spasen = g.iloc[0], g.iloc[1], g.iloc[2]
        dogadjaji.append({'Kolo': r, 'Granica': 'bez kazne / 100 RSD',
                          'Prošao bolje': spasen['team_owner'], 'Prošao gore': pretp['team_owner'],
                          'Razlika': round(spasen['total_points'] - pretp['total_points'], 2)})
        dogadjaji.append({'Kolo': r, 'Granica': '100 / 200 RSD',
                          'Prošao bolje': pretp['team_owner'], 'Prošao gore': posl['team_owner'],
                          'Razlika': round(pretp['total_points'] - posl['total_points'], 2)})
    d = pd.DataFrame(dogadjaji)
    naslov(f"😅 ZA DLAKU (razlika do {BLIZU_KAZNE_RAZLIKA} bodova na granici kazne)")
    if d.empty:
        print("Nema podataka.")
        return
    blizu = d[d['Razlika'] <= BLIZU_KAZNE_RAZLIKA].sort_values('Razlika')
    if blizu.empty:
        print("Nije bilo tesnih kola.")
        return
    stampaj(blizu)


def tabela_napretka(df, poslednje_kolo):
    """Mesto na ukupnoj tabeli posle svakog kola + grafik."""
    piv = df.pivot_table(index='team_owner', columns='round', values='total_points', aggfunc='sum')
    kum = piv.fillna(0).cumsum(axis=1)
    mesto = kum.rank(ascending=False, method='min').astype(int)
    zaostatak = kum.max() - kum

    t = mesto.copy()
    t.columns = [f"K{c}" for c in t.columns]
    t = t.sort_values(t.columns[-1])
    t.insert(0, 'Vlasnik', t.index)

    IZVOZ_META['napredak'] = {
        'kola': [int(k) for k in kum.columns],
        'redosled': list(t.index),
        'mesto': {o: [int(v) for v in mesto.loc[o]] for o in t.index},
        'bodovi': {o: [round(float(v), 1) for v in kum.loc[o]] for o in t.index},
        'zaostatak': {o: [round(float(v), 1) for v in zaostatak.loc[o]] for o in t.index},
    }
    naslov("📈 MESTO NA TABELI POSLE SVAKOG KOLA")
    stampaj(t)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    kola = list(kum.columns)
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 9), dpi=130, sharex=True)
    for o in t.index:
        ax1.plot(kola, mesto.loc[o], marker="o", linewidth=2, label=o)
        ax1.annotate(o, (kola[-1], mesto.loc[o].iloc[-1]), xytext=(6, 0),
                     textcoords="offset points", va="center", fontsize=8)
        ax2.plot(kola, zaostatak.loc[o], marker="o", linewidth=2, label=o)
    ax1.invert_yaxis()
    ax1.set_yticks(range(1, len(mesto) + 1))
    ax1.set_ylabel("Mesto")
    ax1.set_title(f"Mesto na ukupnoj tabeli posle svakog kola (do {poslednje_kolo}. kola)", fontweight="bold")
    ax1.grid(alpha=0.3)
    ax2.set_ylabel("Zaostatak za prvim (bodovi)")
    ax2.set_xlabel("Kolo")
    ax2.set_xticks(kola)
    ax2.grid(alpha=0.3)
    ax2.legend(fontsize=8, loc="upper left")
    fig.tight_layout()

    folder = os.path.join(BASE_DIR, SLIKE_STATISTIKA_FOLDER)
    os.makedirs(folder, exist_ok=True)
    fig.savefig(os.path.join(folder, f"napredak_{poslednje_kolo}.png"), facecolor="white")
    plt.close(fig)
    print(f"🖼️  Grafik napretka: {SLIKE_STATISTIKA_FOLDER}/napredak_{poslednje_kolo}.png")


def tabela_uloga(df_igr):
    """Odakle dolaze bodovi: starteri, kapiten bonus, 6th man, trener, klupa."""
    p = df_igr.pivot_table(index='owner', columns='role', values='points', aggfunc='sum', fill_value=0)
    for r in ['starter', '6th man', 'coach', 'bench']:
        if r not in p.columns:
            p[r] = 0.0
    kap = df_igr[df_igr['captain']]
    bonus = (kap['points'] - kap['raw']).groupby(kap['owner']).sum().reindex(p.index).fillna(0)
    kap_ukupno = kap['points'].groupby(kap['owner']).sum().reindex(p.index).fillna(0)

    t = pd.DataFrame({
        'Starteri (sa kap.)': p['starter'],
        'od toga kapiteni ukupno': kap_ukupno,
        'od toga kapiten bonus': bonus,
        '6th man': p['6th man'],
        'Trener': p['coach'],
        'Klupa': p['bench'],
    })
    t['Ukupno'] = t['Starteri (sa kap.)'] + t['6th man'] + t['Trener'] + t['Klupa']
    t = t.sort_values('Ukupno', ascending=False)
    t.loc['PROSEK LIGE'] = t.mean()
    t = t.round(1)
    t.insert(0, 'Vlasnik', t.index)

    naslov("🧩 BODOVI PO ULOGAMA")
    stampaj(t)


def tabela_kapitena(df_igr):
    """Da li je kapiten bio najbolji starter i koliko je bodova izgubljeno lošim izborom."""
    rez = []
    for (owner, rnd), g in df_igr.groupby(['owner', 'round']):
        kap = g[g['captain']]
        if kap.empty:
            continue
        kandidati = g[(g['role'] == 'starter') | g['captain']]
        naj = kandidati.loc[kandidati['raw'].idxmax()]
        k = kap.iloc[0]
        rez.append({'owner': owner, 'round': rnd, 'kap': k['display'], 'kap_raw': k['raw'],
                    'naj': naj['display'], 'naj_raw': naj['raw']})
    if not rez:
        return
    d = pd.DataFrame(rez)
    d['hit'] = d['kap_raw'] >= d['naj_raw'] - 1e-9
    d['izgubljeno'] = d['naj_raw'] - d['kap_raw']   # kapiten x2 => propušteno = razlika sirovih

    redovi = []
    for o, g in d.groupby('owner'):
        vc = g['kap'].value_counts()
        redovi.append({
            'Vlasnik': o,
            'Pogođen kapiten': f"{int(g['hit'].sum())}/{len(g)}",
            'Pogodak %': round(100 * g['hit'].mean(), 1),
            'Prosek kapitena (sirovo)': round(g['kap_raw'].mean(), 1),
            'Izgubljeno bodova': round(g['izgubljeno'].sum(), 1),
            'Najčešći kapiten': f"{vc.index[0]} ({vc.iloc[0]}x)",
        })
    naslov("🅒 KAPITENI (da li je kapiten bio najbolji starter?)")
    stampaj(pd.DataFrame(redovi).sort_values('Izgubljeno bodova'))

    najgori = d.sort_values('izgubljeno', ascending=False).head(5)
    najgori = pd.DataFrame({
        'Kolo': najgori['round'], 'Vlasnik': najgori['owner'],
        'Kapiten (sirovo)': najgori['kap'] + " (" + najgori['kap_raw'].map('{:g}'.format) + ")",
        'Trebalo je (sirovo)': najgori['naj'] + " (" + najgori['naj_raw'].map('{:g}'.format) + ")",
        'Izgubljeno': najgori['izgubljeno'].round(1),
    })
    print("\n🔻 Najskuplji promašaji kapitena")
    stampaj(najgori)


def tabela_transfera(df_igr, podaci, df_svi):
    """Transferi: tačni iz API-ja (trades_in/trades_out u podaci2/), a za stare fajlove bez
    toga - razlika sastava između kola N-1 i N.
    Učinak = sirovi fantasy poeni u TRANSFER_PROZOR kola od transfera. Poeni se uzimaju iz
    podaci_igraci/ (SVI igrači Evrolige), a ako toga nema - samo kad je igrača imao neko iz lige."""
    poeni_liga = df_igr.groupby(['key', 'round'])['raw'].max()
    poeni_svi, kola_svi = {}, set()
    if not df_svi.empty:
        poeni_svi = df_svi.dropna(subset=['fpt']).set_index(['player_id', 'round'])['fpt'].to_dict()
        kola_svi = set(df_svi['round'])
    prikaz = df_igr.drop_duplicates('key').set_index('key')['display'].to_dict()

    def poeni(key, r):
        if key.startswith('id:') and r in kola_svi:
            return poeni_svi.get((int(key[3:]), r), 0.0)   # nema ga u tabeli = nije igrao
        return poeni_liga.get((key, r))

    potezi = []

    def dodaj(owner, kolo, smer, key, ime, cena):
        vrednosti = [poeni(key, r) for r in range(kolo, kolo + TRANSFER_PROZOR)]
        vrednosti = [v for v in vrednosti if v is not None]
        potezi.append({'owner': owner, 'round': kolo, 'smer': smer, 'key': key, 'ime': ime,
                       'cena': cena, 'zbir': sum(vrednosti) if vrednosti else None,
                       'prosek': sum(vrednosti) / len(vrednosti) if vrednosti else None,
                       'kola': len(vrednosti)})

    tacni = {(t['team_owner'], int(t['round'])): t for t in podaci if isinstance(t.get('trades_in'), list)}
    sastavi = df_igr.groupby(['owner', 'round'])['key'].apply(set)
    n_api = n_razlika = 0
    for owner in sastavi.index.get_level_values(0).unique():
        s = sastavi.loc[owner]
        kola = sorted(s.index)
        for i, sad in enumerate(kola):
            t = tacni.get((owner, sad))
            if t is not None:
                n_api += 1
                for smer, lista in (('in', t['trades_in']), ('out', t['trades_out'])):
                    for tp in lista:
                        ime = tp.get('full_name') or tp.get('name')
                        key = f"id:{tp['player_id']}" if tp.get('player_id') else f"{ime}|{tp.get('position')}"
                        dodaj(owner, sad, smer, key, ime, tp.get('quotation'))
            elif i > 0:
                n_razlika += 1
                pre = kola[i - 1]
                for smer, igraci in (('in', s[sad] - s[pre]), ('out', s[pre] - s[sad])):
                    for k in igraci:
                        dodaj(owner, sad, smer, k, prikaz.get(k, k), None)

    naslov(f"✅ NAJBOLJA POJAČANJA (prosek sirovih poena u {TRANSFER_PROZOR} kola od transfera)")
    if not potezi:
        print("Nema transfera.")
        return
    d = pd.DataFrame(potezi)
    sub = d[d['smer'] == 'in'].dropna(subset=['prosek']).sort_values('prosek', ascending=False).head(5)
    stampaj(pd.DataFrame({'Kolo': sub['round'], 'Vlasnik': sub['owner'], 'Doveden': sub['ime'],
                          'Cena': sub['cena'], 'Prosek (sirovo)': sub['prosek'].round(1),
                          'Kola sa podacima': sub['kola']}))


def ucitaj_predlog(putanja):
    """Čita podatke za proveru sa dna predlozi/<kolo>.txt (None ako ih nema)."""
    with open(putanja, encoding="utf-8") as f:
        tekst = f.read()
    if MARKER_PREDLOGA not in tekst:
        return None
    try:
        return json.loads(tekst.split(MARKER_PREDLOGA, 1)[1].strip().splitlines()[0])
    except (ValueError, IndexError):
        return None


def tabela_provere_predloga(podaci):
    """Posle završenog kola: da li bi bolje prošao da si poslušao predlog?"""
    redovi, detalji = [], []
    for putanja in sorted(glob.glob(os.path.join(BASE_DIR, PREDLOZI_FOLDER, "*.txt")),
                          key=lambda x: int(os.path.basename(x).split(".")[0])
                          if os.path.basename(x).split(".")[0].isdigit() else 0):
        pr = ucitaj_predlog(putanja)
        if not pr:
            continue
        n = pr["kolo"]
        moj = next((t for t in podaci if int(t["round"]) == n
                    and t.get("fantasy_team_id") == pr["fantasy_team_id"]), None)
        statistika = os.path.join(BASE_DIR, PODACI_IGRACI_FOLDER, f"{n}.json")
        if moj is None or not os.path.exists(statistika):
            continue                                    # kolo još nije završeno/preuzeto
        with open(statistika, encoding="utf-8") as f:
            poeni = {p["player_id"]: p.get("fpt") or 0.0 for p in json.load(f)["players"]}
        fp = lambda pid: poeni.get(pid, 0.0)
        imena = {int(k): v for k, v in pr["igraci"].items()}

        moji_ids = [ig.get("player_id") for ig in moj["players"]]
        predlog_ids = [pid for pid in pr["polazni_tim"]
                       if pid not in {t["prodaj"] for t in pr["transferi"]}] + [t["kupi"] for t in pr["transferi"]]
        stvarno = moj["total_points"]

        # predlog sa postavom kakva je bila predložena
        pst = pr["postava"]
        predlog_postava = (sum(fp(x) for x in pst["starteri"]) + fp(pst["kapiten"]) + sum(fp(x) for x in pst["sesti"])
                           + sum(fp(x) for x in pst["trener"]) + BENCH_MULTIPLIER * sum(fp(x) for x in pst["klupa"]))

        # fer poređenje izbora igrača: najbolja moguća postava naknadno, za oba tima
        def naknadno(ids, poz):
            return najbolja_postava([{"player_id": x, "poz": poz.get(x, "?"), "ocek": fp(x)} for x in ids])[0]
        moje_poz = {ig.get("player_id"): ig.get("position") for ig in moj["players"]}
        predlog_poz = {k: v["poz"] for k, v in imena.items()}
        ti_naj, pr_naj = naknadno(moji_ids, moje_poz), naknadno(predlog_ids, predlog_poz)

        poslusao = set(moji_ids) == set(predlog_ids)
        razlika = predlog_postava - stvarno
        redovi.append({
            "Kolo": n,
            "Tvoj rezultat": round(stvarno, 1),
            "Predlog (njegova postava)": round(predlog_postava, 1),
            "Razlika": f"{razlika:+.1f}",
            "Ti - najbolja postava naknadno": round(ti_naj, 1),
            "Predlog - najbolja postava naknadno": round(pr_naj, 1),
            "Razlika izbora igrača": f"{pr_naj - ti_naj:+.1f}",
            "Presuda": ("poslušao si predlog" if poslusao else
                        f"zeznuo si se za {razlika:.1f}" if razlika > 0 else f"bio si bolji za {-razlika:.1f}"),
        })

        if not poslusao:
            moji_kupljeni = [x for x in moji_ids if x not in pr["polazni_tim"]]
            moji_prodati = [x for x in pr["polazni_tim"] if x not in moji_ids]
            ime = lambda x: imena.get(x, {}).get("ime") or next(
                (ig["name"] for ig in moj["players"] if ig.get("player_id") == x), str(x))
            linije = [f"\n{n}. kolo - transferi (stvarni fantasy poeni u kolu):"]
            linije.append("   Predlog: " + ("; ".join(
                f"{ime(t['prodaj'])} ({fp(t['prodaj']):g}) -> {ime(t['kupi'])} ({fp(t['kupi']):g})"
                for t in pr["transferi"]) or "bez transfera"))
            linije.append("   Ti:      " + ("; ".join(
                f"{ime(o)} ({fp(o):g}) -> {ime(i)} ({fp(i):g})" for o, i in zip(moji_prodati, moji_kupljeni))
                or "bez transfera"))
            linije.append(f"   Kupljeni ukupno: predlog {sum(fp(t['kupi']) for t in pr['transferi']):g}, "
                          f"ti {sum(fp(x) for x in moji_kupljeni):g}")
            detalji += linije

    if not redovi:
        return
    naslov("🧾 PROVERA PREDLOGA (posle završenog kola)")
    stampaj(pd.DataFrame(redovi))
    print("Razlika = predlog sa njegovom postavom minus tvoj stvarni rezultat (+ = predlog bi bio bolji).")
    print("'Najbolja postava naknadno' poredi samo izbor igrača (fer prema zamenama između termina).")
    for l in detalji:
        print(l)


def tabela_kredita(podaci, df_svi):
    """Krediti svakog tima: budžet = STARTNI_KREDITI + zbir promena vrednosti tima ('plus')
    po kolima (isto što API vraća kao 'credits' za tvoj tim); na raspolaganju = budžet minus
    trenutna cena 11 igrača iz poslednjeg poznatog sastava."""
    naslov("💰 KREDITI (budžet, vrednost tima, kredita na raspolaganju)")
    if not any('team_value_change' in t for t in podaci):
        print("Nema podataka - pokreni: python glavni.py --force")
        return

    po_vlasniku = {}
    for t in podaci:
        po_vlasniku.setdefault(t['team_owner'], {})[int(t['round'])] = t

    # trenutna cena = cena u poslednjem kolu + promena posle tog kola
    cene = {}
    if not df_svi.empty:
        posl_svi = df_svi[df_svi['round'] == df_svi['round'].max()]
        for _, r in posl_svi.iterrows():
            plus = r['plus'] if pd.notna(r.get('plus')) else 0
            if pd.notna(r['quotation']):
                cene[r['player_id']] = r['quotation'] + plus

    redovi, nepoznato = [], 0
    for o, kola in po_vlasniku.items():
        posl = max(kola)
        promene = [kola[r].get('team_value_change') or 0 for r in sorted(kola)]
        budzet = STARTNI_KREDITI + sum(promene)
        vrednost = 0.0
        for ig in kola[posl].get('players', []):
            cena = cene.get(ig.get('player_id'))
            if cena is None:                      # nema u podaci_igraci -> cena iz sastava
                cena = ig.get('quotation') or 0
                nepoznato += 1
            vrednost += cena
        redovi.append({
            'Vlasnik': o,
            'Budžet': round(budzet, 1),
            'Vrednost tima': round(vrednost, 1),
            'Kredita na raspolaganju': round(budzet - vrednost, 1),
            'Zarada od cena (sezona)': f"{sum(promene):+.1f}",
            f'Zarada u {posl}. kolu': f"{promene[-1]:+.1f}",
        })
    stampaj(pd.DataFrame(redovi).sort_values('Kredita na raspolaganju', ascending=False))
    print("Stanje posle poslednjeg preuzetog kola, po trenutnim cenama. Transferi drugih za "
          "sledeće kolo vide se tek kad kolo počne.")
    if nepoznato:
        print(f"(Za {nepoznato} igrača cena je uzeta iz sastava jer nisu u {PODACI_IGRACI_FOLDER}/.)")


def tabela_svih_igraca(df_svi, df_igr):
    """Svi igrači Evrolige: top, vrednost (poeni po kreditu), forma i propušteni igrači."""
    naslov("🔎 SVI IGRAČI EVROLIGE (ne samo oni iz naše lige)")
    if df_svi.empty:
        print(f"Nema podataka u {PODACI_IGRACI_FOLDER}/ - pokreni: python glavni.py")
        return
    kola = sorted(df_svi['round'].unique())
    posl = kola[-1]
    print(f"Kola sa podacima: {kola[0]}-{posl} ({len(kola)} kola)")

    sort = df_svi.sort_values('round')
    t = sort.groupby('player_id').agg(
        Igrač=('name', 'last'), Poz=('position', 'last'), Klub=('club', 'last'),
        Ukupno=('fpt', 'sum'), Kola=('fpt', 'count'), Cena=('quotation', 'last'),
        Promena_cene=('plus', 'sum'))
    t['Prosek'] = (t['Ukupno'] / t['Kola']).round(1)
    t['Po kreditu'] = (t['Prosek'] / t['Cena']).round(2)
    posl3 = df_svi[df_svi['round'].isin(kola[-3:])]
    t['Forma (posl. 3)'] = posl3.groupby('player_id')['fpt'].mean().round(1)
    t['Ukupno'] = t['Ukupno'].round(1)
    t['Promena_cene'] = t['Promena_cene'].round(1)

    ima_id = df_igr['player_id'].notna().any()
    if ima_id:
        ids = df_igr.dropna(subset=['player_id']).copy()
        ids['pid'] = ids['player_id'].astype(int)
        t['Kola u ligi'] = ids.groupby('pid')['round'].nunique().reindex(t.index).fillna(0).astype(int)
        t['Vlasnika sada'] = ids[ids['round'] == posl].groupby('pid')['owner'].nunique() \
            .reindex(t.index).fillna(0).astype(int)
    else:
        print("(Vlasništvo u ligi nije dostupno dok se podaci2/ ne preuzmu ponovo sa --force.)")
    t = t.rename(columns={'Promena_cene': 'Promena cene'})

    kolone = ['Igrač', 'Poz', 'Klub', 'Ukupno', 'Prosek', 'Forma (posl. 3)', 'Cena', 'Po kreditu', 'Promena cene']
    if ima_id:
        kolone += ['Kola u ligi', 'Vlasnika sada']

    print("\n🏅 Top 20 po ukupnim fantasy poenima")
    stampaj(t.sort_values('Ukupno', ascending=False).head(20)[kolone])

    print("\n📈 Najbolja forma (prosek poslednja 3 kola)")
    stampaj(t.sort_values('Forma (posl. 3)', ascending=False).head(15)[kolone])

    min_kola = max(1, len(kola) // 3)   # da 1-2 dobre utakmice ne bi bile na vrhu
    dovoljno = t[t['Kola'] >= min_kola]
    print(f"\n💎 Najbolja vrednost (poeni po kreditu, prosek ≥ 10, bar {min_kola} kola)")
    stampaj(dovoljno[dovoljno['Prosek'] >= 10].sort_values('Po kreditu', ascending=False).head(15)[kolone])



def tabela_vlasnistva(df_igr):
    """Najposedovaniji igrači u ligi tokom sezone."""
    vlasnika = df_igr.groupby(['round', 'key'])['owner'].nunique().rename('vlasnika')
    timova_po_kolu = df_igr.groupby('round')['owner'].nunique()

    po_igracu = vlasnika.reset_index().groupby('key').agg(vl=('vlasnika', 'sum'), kola=('round', 'count'))
    po_igracu['Vlasništvo % (sezona)'] = (100 * po_igracu['vl'] / timova_po_kolu.sum()).round(1)
    po_igracu['Prosečno timova kad je posedovan'] = (po_igracu['vl'] / po_igracu['kola']).round(1)
    info = df_igr.drop_duplicates('key').set_index('key')[['display', 'position']]
    po_igracu = po_igracu.join(info).sort_values('Vlasništvo % (sezona)', ascending=False).head(15)
    naslov("👥 NAJPOSEDOVANIJI IGRAČI U LIGI")
    stampaj(po_igracu.rename(columns={'display': 'Igrač', 'position': 'Poz', 'kola': 'Kola u ligi'})[
        ['Igrač', 'Poz', 'Vlasništvo % (sezona)', 'Prosečno timova kad je posedovan', 'Kola u ligi']])


def tabela_top_igraca(df_igr):
    """Top igrači po SIROVIM poenima (kvalitet igrača) uz bodove donete timovima (sa kap./klupom)."""
    po_kolu = df_igr.groupby(['key', 'round'])['raw'].max().reset_index()
    sirovo = po_kolu.groupby('key').agg(Sirovo=('raw', 'sum'), Kola=('round', 'count'))
    doneto = df_igr.groupby('key').agg(Doneto=('points', 'sum'), Nastupa=('points', 'count'))
    info = df_igr.drop_duplicates('key').set_index('key')[['display', 'position']]
    t = sirovo.join(doneto).join(info)
    t['Prosek'] = (t['Sirovo'] / t['Kola']).round(1)
    t['Sirovo'] = t['Sirovo'].round(1)
    t['Doneto'] = t['Doneto'].round(1)

    naslov("🌟 TOP IGRAČI / TRENERI PO POZICIJAMA (sirovi poeni)")
    print("Sirovi = poeni igrača u kolima kad ga je imao bar jedan tim (bez kapiten x2 / klupa x0.5).")
    print("Doneto timovima = zbir bodova koje je doneo svim timovima (sa kapiten/klupa množiocima).")

    pozicije_nazivi = {
        'G': 'BEKOVI / GUARDS (G)',
        'F': 'KRILA / FORWARDS (F)',
        'C': 'CENTRI / CENTERS (C)',
        'HC': 'TRENERI / HEAD COACHES (HC)'
    }
    for pos, naziv in pozicije_nazivi.items():
        df_pos = t[t['position'] == pos].sort_values('Sirovo', ascending=False).head(TOP_IGRACA)
        if df_pos.empty:
            continue
        print(f"\n🔹 {naziv}")
        stampaj(df_pos.rename(columns={
            'display': 'Ime / Prezime', 'Sirovo': 'Sirovi bodovi', 'Kola': 'Kola u ligi',
            'Prosek': 'Prosek po kolu', 'Doneto': 'Doneto timovima', 'Nastupa': 'Nastupa u timovima',
        })[['Ime / Prezime', 'Sirovi bodovi', 'Kola u ligi', 'Prosek po kolu',
            'Doneto timovima', 'Nastupa u timovima']])


# ==================================================================
# PREDLOG TRANSFERA ZA SLEDEĆE KOLO (samo za tvoj tim)
# ==================================================================
def raspored_kola(api, config, md_id, number, kesiraj=True):
    """Raspored kola: broj utakmica po klubu (nekad klub igra 2 puta) i utakmice
    (domaćin, gost, rezultat). Završena kola se keširaju u podaci_raspored/."""
    number, md_id = int(number), int(md_id)
    putanja = os.path.join(BASE_DIR, RASPORED_FOLDER, f"{number}.json")
    if kesiraj and os.path.exists(putanja):
        with open(putanja, encoding="utf-8") as f:
            d = json.load(f)
        if "matches" in d:                       # stari keš bez utakmica -> preuzmi ponovo
            return d
    md = unwrap(api.get(f"/schedules/{config['current_schedule_id']}/matchdays/{md_id}"))
    igre, utakmice = {}, []
    for rd in md.get("rounds") or []:
        for m in rd.get("matches") or []:
            h, a = m.get("home_team") or {}, m.get("away_team") or {}
            utakmice.append({"home": h.get("abbreviation"), "away": a.get("abbreviation"),
                             "home_score": h.get("score"), "away_score": a.get("score"),
                             "status": m.get("status"), "ot": bool(m.get("ot")),
                             "dan": rd.get("number"), "start": m.get("started_at")})
            for ab in (h.get("abbreviation"), a.get("abbreviation")):
                if ab:
                    igre[ab] = igre.get(ab, 0) + 1
    rez = {"round": number, "matchday_id": md_id, "games": igre, "matches": utakmice}
    if kesiraj:
        os.makedirs(os.path.join(BASE_DIR, RASPORED_FOLDER), exist_ok=True)
        with open(putanja, "w", encoding="utf-8") as f:
            json.dump(rez, f, ensure_ascii=False)
    return rez


def snage_timova(rasporedi):
    """Ocena snage timova iz rezultata: razlika = snaga_domaćina - snaga_gosta + prednost_domaćeg.
    Novije utakmice vrede više (TRENER_POLUZIVOT). Vraća (snage, prednost_domaćeg, rasipanje)."""
    import numpy as np
    utak = [(n, m) for n, r in rasporedi.items() for m in r.get("matches", [])
            if m.get("status") == "played" and m.get("home_score") is not None and m.get("away_score") is not None]
    if len(utak) < 20:
        return {}, 3.0, 12.0
    timovi = sorted({m["home"] for _, m in utak} | {m["away"] for _, m in utak})
    idx = {t: i for i, t in enumerate(timovi)}
    posl = max(n for n, _ in utak)
    X, y, w = [], [], []
    for n, m in utak:
        red = [0.0] * (len(timovi) + 1)
        red[idx[m["home"]]], red[idx[m["away"]]], red[-1] = 1.0, -1.0, 1.0
        X.append(red)
        y.append(m["home_score"] - m["away_score"])
        w.append(0.5 ** ((posl - n) / TRENER_POLUZIVOT))
    for t in timovi:                        # blago vuče snage ka 0 (stabilnije na početku sezone)
        red = [0.0] * (len(timovi) + 1)
        red[idx[t]] = 1.0
        X.append(red); y.append(0.0); w.append(1.0)
    X, y, sw = np.array(X), np.array(y), np.sqrt(np.array(w))
    # numpy na macOS (Accelerate) ume da prijavi lažna upozorenja za matmul - rezultat je ispravan
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        b, *_ = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)
        n_ut = len(utak)
        ostatak = (y[:n_ut] - X[:n_ut] @ b)
    rasipanje = float(np.sqrt(np.average(ostatak ** 2, weights=np.array(w[:n_ut]))))
    return {t: float(b[i]) for t, i in idx.items()}, float(b[-1]), max(rasipanje, 8.0)


def ocekivano_trener(razlika, rasipanje):
    """Očekivani bodovi trenera i šansa za pobedu, ako je razlika ~ Normal(razlika, rasipanje)."""
    F = lambda x: 0.5 * (1 + math.erf((x - razlika) / (rasipanje * math.sqrt(2))))
    p = {
        ("W", "20+"): 1 - F(20.5), ("W", "11-20"): F(20.5) - F(10.5), ("W", "1-10"): F(10.5) - F(0),
        ("L", "1-10"): F(0) - F(-10.5), ("L", "11-20"): F(-10.5) - F(-20.5), ("L", "20+"): F(-20.5),
    }
    ocek = sum(v * (TRENER_POBEDA if k[0] == "W" else TRENER_PORAZ)[k[1]] for k, v in p.items())
    return ocek, 1 - F(0)


def lista_igraca(api, config, md_id):
    """Svi igrači sa trenutnom cenom, pozicijom, klubom i šansom da igraju."""
    igraci, page = {}, 1
    while True:
        resp = api.get(f"/players-lists/{config['current_players_list_id']}/matchdays/{md_id}/players",
                       params={"per_page": 100, "page": page, "sort_by": "quotation", "sort_order": "desc"})
        data = resp.get("data") or []
        for p in data:
            prob = p.get("probability_of_playing")
            igraci[p["id"]] = {
                "player_id": p["id"],
                "ime": f"{(p.get('first_name') or '')[:1]}. {p.get('last_name') or ''}".strip(". "),
                "poz": norm_position(p.get("position"), "?"),
                "klub": (p.get("team") or {}).get("abbreviation"),
                "cena": to_float(p.get("quotation")),
                "sansa": 0.0 if p.get("is_injured") else (1.0 if prob is None else float(prob)),
                "povredjen": bool(p.get("is_injured")),
            }
        meta = resp.get("meta") or {}
        poslednja = meta.get("last_page")
        if not data or (poslednja and page >= poslednja) or (not poslednja and len(data) < 100):
            break
        page += 1
    return igraci


def ocekivani_poeni(df_svi, rasporedi, igraci, sledece_kolo):
    """Očekivani fantasy poeni u sledećem kolu za svakog igrača.
    po utakmici = mešavina proseka sezone i forme (samo kola u kojima je igrao),
    'skupljeno' ka proseku koji odgovara njegovoj ceni kad ima malo utakmica;
    učešće = koliko često stvarno igra (API nema minute - ovo je zamena za minutažu);
    ukupno = po utakmici x učešće x broj utakmica kluba u kolu x šansa da igra."""
    d = df_svi.dropna(subset=['fpt']).sort_values('round').copy()
    # Igrač koji je promenio klub: gledaju se samo kola u TRENUTNOM klubu (npr. Abass: DUB 1-13 bez
    # igranja, pa VIR od 14. kola - učešće je 2/2, ne 2/15)
    posl_klub = d.groupby('player_id')['club'].transform('last')
    drugi_klub_do = d['round'].where(d['club'] != posl_klub).groupby(d['player_id']).transform('max')
    d = d[drugi_klub_do.isna() | (d['round'] > drugi_klub_do)]
    d['igre'] = [rasporedi.get(r, {}).get("games", {}).get(k, 1) or 1 for r, k in zip(d['round'], d['club'])]
    # "igrao" = ima bilo kakvu statistiku (i 0 fantasy poena može biti odigrana utakmica)
    stat_kol = [c for c in ('pts', 'reb', 'ast', 'stl', 'tov', 'blk', 'blka', 'fd', 'pf',
                            'fg_missed', 'ft_missed') if c in d.columns]
    d['igrao'] = (d['fpt'] != 0) | (d[stat_kol].fillna(0).abs().sum(axis=1) > 0)
    kola = sorted(df_svi['round'].unique())
    uc_sezona = d.groupby('player_id')['igrao'].mean()
    uc_posl = d[d['round'].isin(kola[-PREDLOG_UCESCE_KOLA:])].groupby('player_id')['igrao'].mean()
    igrali_kola = d.groupby('player_id')['igrao'].agg(['sum', 'count'])

    d = d[d['igrao']]
    d['po_utakmici'] = d['fpt'] / d['igre']
    sezona = d.groupby('player_id')['po_utakmici'].agg(['mean', 'count'])
    forma = d[d['round'].isin(kola[-PREDLOG_FORMA_KOLA:])].groupby('player_id')['po_utakmici'].mean()

    # "očekivano po ceni": linearna veza cene i proseka (za igrače sa dovoljno utakmica)
    cene = {pid: ig['cena'] for pid, ig in igraci.items()}
    tacke = [(cene[pid], r['mean']) for pid, r in sezona.iterrows() if r['count'] >= 5 and pid in cene]
    if len(tacke) >= 10:
        xs, ys = zip(*tacke)
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        a = sum((x - mx) * (y - my) for x, y in tacke) / (sum((x - mx) ** 2 for x in xs) or 1)
        b = my - a * mx
    else:
        a, b = 1.0, 0.0
    K = 3   # koliko "utakmica" vredi procena po ceni

    igre_sledece = sledece_kolo.get("games", {})
    parovi = {}                              # klub -> [(protivnik, da li je domaćin)]
    for m in sledece_kolo.get("matches", []):
        if m.get("home") and m.get("away"):
            parovi.setdefault(m["home"], []).append((m["away"], True, m.get("dan")))
            parovi.setdefault(m["away"], []).append((m["home"], False, m.get("dan")))
    snage, prednost, rasipanje = snage_timova(rasporedi)

    for pid, ig in igraci.items():
        prior = max(0.0, a * ig['cena'] + b)
        if pid in sezona.index:
            n, avg = sezona.at[pid, 'count'], sezona.at[pid, 'mean']
            f = forma.get(pid, avg)
            mesano = PREDLOG_TEZINA_FORME * f + (1 - PREDLOG_TEZINA_FORME) * avg
            po_ut = (n * mesano + K * prior) / (n + K)
            ig['prosek'], ig['forma'] = round(avg, 1), round(f, 1)
        else:
            po_ut = prior
            ig['prosek'] = ig['forma'] = None
        if pid in uc_sezona.index:
            ucesce = 0.7 * uc_posl.get(pid, uc_sezona[pid]) + 0.3 * uc_sezona[pid]
            ig['igrao'] = f"{int(igrali_kola.at[pid, 'sum'])}/{int(igrali_kola.at[pid, 'count'])}"
        else:
            ucesce, ig['igrao'] = 0.8, "-"           # nema istorije (npr. novo pojačanje)
        ig['ucesce'] = ucesce
        if not PREDLOG_UCESCE or ig['poz'] == 'HC':
            ucesce = 1.0
        ig['igre'] = igre_sledece.get(ig['klub'], 0)
        ig['ocek'] = round(po_ut * ucesce * ig['igre'] * ig['sansa'], 1)
        ig['protivnik'] = ", ".join(("vs " if dom else "@ ") + op for op, dom, _ in parovi.get(ig['klub'], [])) or "-"
        ig['termin'] = "+".join(f"T{d}" for _, _, d in parovi.get(ig['klub'], []) if d) or "-"
        ig['pobeda'] = None

        # Trener: bodovi zavise samo od rezultata -> procena iz snage timova, protivnika i terena
        if ig['poz'] == 'HC' and snage and parovi.get(ig['klub']):
            ukupno, sanse = 0.0, []
            for op, dom, _ in parovi[ig['klub']]:
                razlika = snage.get(ig['klub'], 0) - snage.get(op, 0) + (prednost if dom else -prednost)
                o, pw = ocekivano_trener(razlika, rasipanje)
                ukupno += o
                sanse.append(pw)
            ig['ocek'] = round(ukupno * ig['sansa'], 1)
            ig['pobeda'] = round(100 * sum(sanse) / len(sanse))


def najbolja_postava(tim):
    """Najbolja postava za listu igrača (11 sa trenerom): vraća (ukupno, postava)."""
    trener = [p for p in tim if p['poz'] == 'HC']
    po = {pz: sorted([p for p in tim if p['poz'] == pz], key=lambda p: -p['ocek']) for pz in 'GFC'}
    naj = None
    for g, f, c in FORMACIJE:
        if len(po['G']) < g or len(po['F']) < f or len(po['C']) < c:
            continue
        starteri = po['G'][:g] + po['F'][:f] + po['C'][:c]
        ostali = sorted(po['G'][g:] + po['F'][f:] + po['C'][c:], key=lambda p: -p['ocek'])
        kap = max(starteri, key=lambda p: p['ocek'])
        ukupno = (sum(p['ocek'] for p in starteri) + kap['ocek']
                  + (ostali[0]['ocek'] if ostali else 0)
                  + BENCH_MULTIPLIER * sum(p['ocek'] for p in ostali[1:])
                  + sum(p['ocek'] for p in trener))
        if naj is None or ukupno > naj[0]:
            naj = (ukupno, {'starteri': starteri, 'kapiten': kap, 'sesti': ostali[:1],
                            'klupa': ostali[1:], 'trener': trener, 'formacija': f"{g}-{f}-{c}"})
    return naj or (0.0, None)


def pretrazi_transfere(tim, svi, budzet, max_tr, max_klub):
    """Beam pretraga: za 1..max_tr transfera nađi kombinaciju sa najviše očekivanih poena.
    Igrač se menja samo za igrača iste pozicije (sastav je uvek 4G/4F/2C/1HC)."""
    u_timu = {p['player_id'] for p in tim}
    kandidati = {}
    for pz in ('G', 'F', 'C', 'HC'):
        mogući = [p for p in svi.values() if p['poz'] == pz and p['player_id'] not in u_timu and p['ocek'] > 0]
        po_poenima = sorted(mogući, key=lambda p: -p['ocek'])[:PREDLOG_KANDIDATA]
        po_vrednosti = sorted(mogući, key=lambda p: -p['ocek'] / max(p['cena'], 1))[:PREDLOG_KANDIDATA // 2]
        kandidati[pz] = list({p['player_id']: p for p in po_poenima + po_vrednosti}.values())

    def ok(sastav):
        if sum(p['cena'] for p in sastav) > budzet + 1e-9:
            return False
        klubovi = {}
        for p in sastav:
            klubovi[p['klub']] = klubovi.get(p['klub'], 0) + 1
        return max(klubovi.values()) <= max_klub

    pocetna = najbolja_postava(tim)[0]
    rezultati = {0: (pocetna, [], tim)}
    snop = [(pocetna, [], tim)]
    for k in range(1, max_tr + 1):
        novi = {}
        for _, potezi, sastav in snop:
            ids = {p['player_id'] for p in sastav}
            for out in sastav:
                if out['player_id'] not in u_timu:      # ne prodaj nekog koga smo upravo kupili
                    continue
                for inn in kandidati[out['poz']]:
                    if inn['player_id'] in ids:
                        continue
                    nov = [p for p in sastav if p is not out] + [inn]
                    kljuc = frozenset(p['player_id'] for p in nov)
                    if kljuc in novi or not ok(nov):
                        continue
                    novi[kljuc] = (najbolja_postava(nov)[0], potezi + [(out, inn)], nov)
        if not novi:
            break
        snop = sorted(novi.values(), key=lambda x: -x[0])[:PREDLOG_SIRINA_PRETRAGE]
        rezultati[k] = snop[0]
    return rezultati, kandidati


class _Tee:
    """Piše istovremeno na ekran i u bafer (da se predlog sačuva i u fajl)."""
    def __init__(self, *tokovi):
        self.tokovi = tokovi

    def write(self, x):
        for t in self.tokovi:
            t.write(x)

    def flush(self):
        for t in self.tokovi:
            t.flush()


def predlozi_transfere():
    """Štampa predlog i snima ga u predlozi/<kolo>.txt - samo dok kolo nije počelo
    (do tada se prepisuje, pa ostaje poslednja verzija pre početka kola)."""
    import io
    from datetime import datetime
    bafer, sazetak = io.StringIO(), {}
    ekran = sys.stdout
    sys.stdout = _Tee(ekran, bafer)
    try:
        _predlozi_transfere(sazetak)
    finally:
        sys.stdout = ekran
    if not sazetak.get("kolo"):
        return
    ime = f"{sazetak['kolo']}.txt"
    if sazetak.get("kolo_pocelo"):
        print(f"\n🔒 Predlog NIJE sačuvan - {sazetak['kolo']}. kolo je već počelo; "
              f"{PREDLOZI_FOLDER}/{ime} ostaje kakav je bio pre početka kola.")
        return
    os.makedirs(os.path.join(BASE_DIR, PREDLOZI_FOLDER), exist_ok=True)
    sada = datetime.now()
    with open(os.path.join(BASE_DIR, PREDLOZI_FOLDER, ime), "w", encoding="utf-8") as f:
        f.write(f"PREDLOG ZA {sazetak['kolo']}. KOLO - generisano {sada:%d.%m.%Y %H:%M} (pre početka kola)\n")
        f.write("=" * 70 + "\n")
        f.write("\n".join(sazetak.get("linije", [])) + "\n\n")
        f.write("=" * 70 + "\nCEO IZLAZ PREDLOGA\n" + "=" * 70 + "\n")
        f.write(bafer.getvalue())
        if sazetak.get("podaci"):
            f.write("\n" + MARKER_PREDLOGA + "\n" + json.dumps(sazetak["podaci"], ensure_ascii=False) + "\n")
    print(f"\n💾 Predlog sačuvan: {PREDLOZI_FOLDER}/{ime}")


def _predlozi_transfere(sazetak):
    api = Api(load_token())
    config = get_league_config(api)
    md = config["current_matchday"]
    md_id, sledece = md["id"], md["number"]
    naslov(f"🧠 PREDLOG TRANSFERA ZA {sledece}. KOLO (tvoj tim)")
    sazetak["kolo"] = sledece

    timovi = unwrap(api.get("/user/fantasy-teams", params={"league": LEAGUE_ID, "game_mode": 1}))
    if isinstance(timovi, dict):
        timovi = timovi.get("fantasy_teams") or timovi.get("items") or []
    if not timovi:
        print("Nema fantasy tima na ovom nalogu.")
        return
    moj = timovi[0]
    info = unwrap(api.get(f"/fantasy-teams/{moj['id']}/matchdays/{md_id}"))

    # Polazni tim = tvoj sastav iz POSLEDNJEG ZAVRŠENOG kola (iz podaci2/), ne ono što je
    # trenutno sačuvano u aplikaciji - tako je predlog uvek "pre transfera".
    podaci = ucitaj_podatke(os.path.join(BASE_DIR, FOLDER_PATH))
    moji = [t for t in podaci if t.get("fantasy_team_id") == moj["id"]]
    if not moji:
        print(f"Tvoj tim nije pronađen u {FOLDER_PATH}/ - pokreni: python glavni.py --force")
        return
    posl_tim = max(moji, key=lambda t: int(t["round"]))
    posl_kolo = int(posl_tim["round"])

    df_svi = ucitaj_statistike_igraca()
    if df_svi.empty:
        print(f"Nema podataka u {PODACI_IGRACI_FOLDER}/ - pokreni prvo: python glavni.py")
        return
    md_ids = {m["number"]: m["id"] for m in config.get("matchdays") or []}
    rasporedi = {n: raspored_kola(api, config, md_ids[n], n) for n in sorted(df_svi['round'].unique()) if n in md_ids}
    sledece_kolo = raspored_kola(api, config, md_id, sledece, kesiraj=False)
    termini = sorted({m.get("dan") for m in sledece_kolo.get("matches", []) if m.get("dan")})
    from datetime import datetime, timezone
    pocetci = [m["start"] for m in sledece_kolo.get("matches", []) if m.get("start")]
    if pocetci:
        prvi = min(datetime.fromisoformat(x.replace("Z", "+00:00")) for x in pocetci)
        if datetime.now(timezone.utc) >= prvi:
            sazetak["kolo_pocelo"] = f"prva utakmica {prvi.astimezone():%d.%m. %H:%M}"
            print(f"⚠️  {sledece}. kolo je već počelo ({sazetak['kolo_pocelo']}) - transferi su verovatno zatvoreni, "
                  f"a odigrane utakmice ovog kola NISU uračunate (statistika ide do {sledece - 1}. kola).")
    vise_termina = len(termini) > 1     # postava se može menjati između termina (T1, T2...)
    igre_sledece = sledece_kolo["games"]

    svi = lista_igraca(api, config, md_id)
    ocekivani_poeni(df_svi, rasporedi, svi, sledece_kolo)

    tim, trenutne_uloge = [], {}
    nazivi_uloga = {'starter': 'starter', '6th man': '6th man', 'coach': 'trener', 'bench': 'klupa'}
    for p in posl_tim["players"]:
        ig = svi.get(p.get("player_id"))
        if ig is None:      # igrač više nije na listi (npr. napustio Evroligu) -> 0 očekivanih
            ig = {"player_id": p.get("player_id"), "ime": p.get("name"), "poz": p.get("position"),
                  "klub": p.get("club"), "cena": to_float(p.get("quotation")), "sansa": 0.0,
                  "povredjen": False, "prosek": None, "forma": None, "igre": 0, "ocek": 0.0}
        tim.append(ig)
        trenutne_uloge[ig["player_id"]] = "kapiten" if p.get("captain") else nazivi_uloga.get(p.get("role"), "")

    # budžet = početni krediti + sve promene vrednosti tima do kraja poslednjeg kola
    # (isto što API vraća kao 'credits')
    budzet = STARTNI_KREDITI + sum(t.get("team_value_change") or 0 for t in moji)
    vrednost = sum(p['cena'] for p in tim)
    max_tr = info.get("max_num_trades_per_matchday") or 4
    preostalo = max_tr if PREDLOG_MAX_TRANSFERA is None else min(max_tr, PREDLOG_MAX_TRANSFERA)
    max_klub = info.get("max_num_same_team_players") or 6

    print(f"Tim: {moj.get('name')} ({posl_tim['team_owner']}) - polazni sastav iz {posl_kolo}. kola "
          f"(trenutno stanje u aplikaciji se ne gleda)")
    print(f"Budžet: {budzet:.1f}  |  vrednost tima: {vrednost:.1f}  |  kredita na raspolaganju: "
          f"{budzet - vrednost:.1f}  |  transfera: {preostalo}")
    utak = sorted(set(igre_sledece.values()))
    print(f"Utakmica po klubu u {sledece}. kolu: " + (", ".join(
        f"{n}x: {sum(1 for v in igre_sledece.values() if v == n)} klubova" for n in utak) or "?"))
    print(f"Očekivano = prosek kad igra ({int((1 - PREDLOG_TEZINA_FORME) * 100)}% sezona, "
          f"{int(PREDLOG_TEZINA_FORME * 100)}% forma posl. {PREDLOG_FORMA_KOLA} kola) x učešće "
          f"(koliko često igra: 70% posl. {PREDLOG_UCESCE_KOLA} kola, 30% sezona) x broj utakmica x šansa da igra.")
    _, prednost, rasipanje = snage_timova(rasporedi)
    print(f"Trener = očekivani bodovi iz šanse za pobedu/poraz po razlici (snaga timova iz rezultata, "
          f"prednost domaćeg terena {prednost:+.1f}, rasipanje ±{rasipanje:.0f}).")

    def tabela_igraca(lista, uloge=None):
        return pd.DataFrame([{
            'Poz': p['poz'], 'Igrač': p['ime'], 'Klub': p['klub'],
            **({f'Uloga u {posl_kolo}. kolu': uloge.get(p['player_id'], '')} if uloge else {}),
            'Protivnik': p.get('protivnik', '-'), 'Termin': p.get('termin', '-'),
            **({'Pobeda': f"{p['pobeda']}%" if p.get('pobeda') is not None else ''}
               if any(x['poz'] == 'HC' for x in lista) else {}),
            'Utakmica': p['igre'], 'Šansa': f"{int(p['sansa'] * 100)}%",
            'Igrao (kola)': p.get('igrao', '-'),
            'Učešće': f"{int(round(100 * p['ucesce']))}%" if p.get('ucesce') is not None and p['poz'] != 'HC' else '',
            'Prosek': p['prosek'], 'Forma': p['forma'], 'Cena': p['cena'], 'Očekivano': p['ocek'],
        } for p in lista])

    red = {'G': 0, 'F': 1, 'C': 2, 'HC': 3}
    print(f"\n📋 Tvoj tim iz {posl_kolo}. kola (cene i očekivanja za {sledece}. kolo)")
    stampaj(tabela_igraca(sorted(tim, key=lambda p: (red.get(p['poz'], 9), -p['ocek'])), trenutne_uloge))
    upozorenja = [p for p in tim if p['sansa'] < 1 or p['igre'] == 0]
    for p in upozorenja:
        razlog = "ne igra u ovom kolu" if p['igre'] == 0 else (
            "povređen" if p['povredjen'] else f"šansa da igra {int(p['sansa'] * 100)}%")
        print(f"   ⚠️  {p['ime']} ({p['klub']}): {razlog}")

    def stampaj_postavu(tim_, naslov_):
        ukupno, post = najbolja_postava(tim_)
        if not post:
            return
        print(f"\n{naslov_}  (formacija {post['formacija']}, očekivano {ukupno:.1f})")
        redovi = [('Kapiten (x2)' if p is post['kapiten'] else 'Starter', p) for p in post['starteri']]
        redovi += [('6th man', p) for p in post['sesti']]
        redovi += [('Trener', p) for p in post['trener']]
        redovi += [('Klupa (x0.5)', p) for p in post['klupa']]
        stampaj(pd.DataFrame([{'Uloga': u, 'Poz': p['poz'], 'Igrač': p['ime'], 'Klub': p['klub'],
                               'Termin': p.get('termin', '-'), 'Očekivano': p['ocek']} for u, p in redovi]))


    # poređenje sa postavom iz prošlog kola (kad bi je samo ostavio)
    mnozilac = {'kapiten': 2, 'starter': 1, '6th man': 1, 'trener': 1, 'klupa': BENCH_MULTIPLIER}
    sacuvano = sum(p['ocek'] * mnozilac.get(trenutne_uloge.get(p['player_id']), 1) for p in tim)
    najbolje = najbolja_postava(tim)[0]
    if vise_termina:
        print(f"\nℹ️  {sledece}. kolo se igra u {len(termini)} termina ({', '.join(f'T{t}' for t in termini)}) - "
              f"postavu menjaš između termina, pa se ovde poredi samo izbor igrača (najbolja postava).")
    elif najbolje - sacuvano >= 0.5:
        print(f"\n🚨 Postava iz {posl_kolo}. kola bi sada očekivala {sacuvano:.1f}, a najbolja {najbolje:.1f} "
              f"(+{najbolje - sacuvano:.1f}) - promeni uloge/kapitena.")
    else:
        print(f"\n👍 Postava iz {posl_kolo}. kola je i dalje (skoro) najbolja: {sacuvano:.1f} očekivanih poena.")

    if preostalo <= 0:
        print("\nNema preostalih transfera za ovo kolo.")
        return
    rezultati, kandidati = pretrazi_transfere(tim, svi, budzet, preostalo, max_klub)
    osnova = rezultati[0][0]

    print(f"\n🔄 Najbolji transferi (za svaki broj transfera)")
    redovi, preporuka = [], 0
    for k in sorted(rezultati):
        if k == 0:
            continue
        ukupno, potezi, sastav = rezultati[k]
        dobitak_koraka = ukupno - rezultati[k - 1][0]
        if dobitak_koraka > PREDLOG_MIN_DOBITAK and preporuka == k - 1:
            preporuka = k
        redovi.append({
            'Transfera': k,
            'Prodaj → Kupi': "; ".join(f"{o['ime']} ({o['cena']:g}) → {i['ime']} ({i['cena']:g})" for o, i in potezi),
            'Očekivano': round(ukupno, 1),
            'Dobitak': f"{ukupno - osnova:+.1f}",
            'Dobitak ovog koraka': f"{dobitak_koraka:+.1f}",
            'Kredita posle': round(budzet - sum(p['cena'] for p in sastav), 1),
        })
    stampaj(pd.DataFrame(redovi))

    ukupno, potezi, sastav = rezultati[preporuka]

    # kratak sažetak za predlozi/<kolo>.txt
    lin = [f"Polazni tim: {posl_kolo}. kolo | budžet {budzet:.1f} | kredita na raspolaganju {budzet - vrednost:.1f}",
           f"Bez transfera (najbolja postava): očekivano {osnova:.1f}", ""]
    if preporuka == 0:
        lin.append("PREPORUKA: bez transfera")
    else:
        lin.append(f"PREPORUKA: {preporuka} transfer(a) -> očekivano {ukupno:.1f} ({ukupno - osnova:+.1f}), "
                   f"kredita posle {budzet - sum(p['cena'] for p in sastav):.1f}")
        for br, (o, i) in enumerate(potezi, 1):
            lin.append(f"  {br}. PRODAJ {o['ime']} ({o['poz']}, {o['klub']}, {o['cena']:g} kr, očekivano {o['ocek']})"
                       f"  ->  KUPI {i['ime']} ({i['poz']}, {i['klub']}, {i['cena']:g} kr, očekivano {i['ocek']})")
    _, post = najbolja_postava(sastav)
    if post:
        lin += ["", f"Postava (formacija {post['formacija']}):"]
        lin += [f"  {'KAPITEN' if p is post['kapiten'] else 'Starter':<8} {p['ime']:<20} {p['klub']:<4} "
                f"{p.get('termin', ''):<4} očekivano {p['ocek']}" for p in post['starteri']]
        lin += [f"  {'6th man':<8} {p['ime']:<20} {p['klub']:<4} {p.get('termin', ''):<4} očekivano {p['ocek']}"
                for p in post['sesti']]
        lin += [f"  {'Trener':<8} {p['ime']:<20} {p['klub']:<4} {p.get('termin', ''):<4} očekivano {p['ocek']}"
                for p in post['trener']]
        lin += [f"  {'Klupa':<8} {p['ime']:<20} {p['klub']:<4} {p.get('termin', ''):<4} očekivano {p['ocek']}"
                for p in post['klupa']]
    lin += ["", "Za proveru posle kola: uporedi stvarne poene ovih igrača sa onima koje si ti izabrao."]
    sazetak["linije"] = lin
    if post:
        sazetak["podaci"] = {
            "kolo": sledece, "fantasy_team_id": moj["id"], "polazno_kolo": posl_kolo,
            "ocekivano": round(ukupno, 1),
            "polazni_tim": [p['player_id'] for p in tim],
            "transferi": [{"prodaj": o['player_id'], "kupi": i['player_id']} for o, i in potezi],
            "postava": {"starteri": [p['player_id'] for p in post['starteri']],
                        "kapiten": post['kapiten']['player_id'],
                        "sesti": [p['player_id'] for p in post['sesti']],
                        "trener": [p['player_id'] for p in post['trener']],
                        "klupa": [p['player_id'] for p in post['klupa']]},
            "igraci": {str(p['player_id']): {"ime": p['ime'], "poz": p['poz'], "klub": p['klub']}
                       for p in list(tim) + list(sastav)},
        }
    if preporuka == 0:
        print(f"\n✅ Preporuka: bez transfera (nijedan ne donosi više od {PREDLOG_MIN_DOBITAK:g} očekivanih poena).")
    else:
        print(f"\n✅ PREPORUKA: {preporuka} transfer(a), +{ukupno - osnova:.1f} očekivanih poena")
        for o, i in potezi:
            print(f"   ➖ {o['ime']} ({o['poz']}, {o['klub']}, {o['cena']:g} kr, očekivano {o['ocek']})"
                  f"  ➜  ➕ {i['ime']} ({i['poz']}, {i['klub']}, {i['cena']:g} kr, očekivano {i['ocek']})")
        stampaj_postavu(sastav, "🏀 Postava POSLE preporučenih transfera")

    # Ako si u aplikaciji već napravio transfere za ovo kolo -> uporedi ih sa predlogom
    uporedi_sa_aplikacijom(api, moj, md_id, svi, tim, sastav, potezi, budzet, osnova, stampaj_postavu,
                           vise_termina)

    print("\n🔎 Top alternative po poziciji (ako hoćeš da biraš sam)")
    nazivi = {'G': 'Bekovi', 'F': 'Krila', 'C': 'Centri', 'HC': 'Treneri'}
    for pz in ('G', 'F', 'C', 'HC'):
        top = sorted(kandidati[pz], key=lambda p: -p['ocek'])[:5]
        print(f"\n{nazivi[pz]}")
        stampaj(tabela_igraca(top))
    print("\nNapomena: igrači se procenjuju iz proseka i forme (bez protivnika, minuta i vesti); treneri iz "
          "snage timova, protivnika i domaćeg terena. Proveri povrede pre zatvaranja transfera.")


def uporedi_sa_aplikacijom(api, moj, md_id, svi, tim, predlog_sastav, predlog_potezi, budzet,
                           bez_transfera, stampaj_postavu, vise_termina=False):
    """Poredi transfere koje si već napravio u aplikaciji (za sledeće kolo) sa predlogom.
    Ako nisi napravio nijedan transfer, ne štampa ništa."""
    try:
        roster = unwrap(api.get(f"/fantasy-teams/{moj['id']}/matchdays/{md_id}/roster"))
    except requests.HTTPError:
        return
    igraci = roster.get("players") or []
    stari = {p['player_id'] for p in tim}
    if not igraci or {p.get("id") for p in igraci} == stari:
        return                                   # nema izmena u aplikaciji

    sada, uloge = [], {}
    for p in igraci:
        ig = svi.get(p["id"])
        if ig is None:                           # igrač nije na listi -> 0 očekivanih
            ig = {"player_id": p["id"], "ime": player_name(p), "poz": norm_position(p.get("position"), "?"),
                  "klub": (p.get("team") or {}).get("abbreviation"), "cena": to_float(p.get("quotation")),
                  "ocek": 0.0}
        sada.append(ig)
        cp = p.get("court_position") or 0
        uloge[ig["player_id"]] = ("kapiten" if p.get("is_captain") else "trener" if ig["poz"] == "HC" else
                                  "starter" if cp <= 5 else "6th man" if cp == 6 else "klupa")

    # tvoji transferi: prodati/kupljeni, upareni po poziciji
    ids_sada = {p['player_id'] for p in sada}
    prodati = [p for p in tim if p['player_id'] not in ids_sada]
    kupljeni = [p for p in sada if p['player_id'] not in stari]
    red = {'G': 0, 'F': 1, 'C': 2, 'HC': 3}
    prodati.sort(key=lambda p: (red.get(p['poz'], 9), -p['ocek']))
    kupljeni.sort(key=lambda p: (red.get(p['poz'], 9), -p['ocek']))

    print("\n🆚 TVOJE IZMENE U APLIKACIJI vs PREDLOG")
    print(f"U aplikaciji si već napravio {len(kupljeni)} transfer(a) za ovo kolo:")
    for o, i in zip(prodati, kupljeni):
        print(f"   ➖ {o['ime']} ({o['poz']}, {o['cena']:g} kr, očekivano {o['ocek']})"
              f"  ➜  ➕ {i['ime']} ({i['poz']}, {i['cena']:g} kr, očekivano {i['ocek']})")

    predlog_kupi = {i['player_id'] for _, i in predlog_potezi}
    predlog_prodaj = {o['player_id'] for o, _ in predlog_potezi}
    isto_kupljeno = [p['ime'] for p in kupljeni if p['player_id'] in predlog_kupi]
    isto_prodato = [p['ime'] for p in prodati if p['player_id'] in predlog_prodaj]
    samo_predlog = [i['ime'] for _, i in predlog_potezi if i['player_id'] not in ids_sada]
    print(f"   Isto kao predlog - kupljeni: {', '.join(isto_kupljeno) or 'nijedan'}; "
          f"prodati: {', '.join(isto_prodato) or 'nijedan'}")
    if samo_predlog:
        print(f"   Predlog bi još kupio: {', '.join(samo_predlog)}")

    mnozilac = {'kapiten': 2, 'starter': 1, '6th man': 1, 'trener': 1, 'klupa': BENCH_MULTIPLIER}
    sacuvano = sum(p['ocek'] * mnozilac.get(uloge.get(p['player_id']), 1) for p in sada)
    tvoje_najbolje = najbolja_postava(sada)[0]
    predlog = najbolja_postava(predlog_sastav)[0]
    kredita = lambda sastav: round(budzet - sum(p['cena'] for p in sastav), 1)
    redovi = [
        {'Varijanta': 'Bez transfera (najbolja postava)', 'Transfera': 0,
         'Očekivano': round(bez_transfera, 1), 'Razlika vs predlog': round(bez_transfera - predlog, 1),
         'Kredita posle': kredita(tim)},
        {'Varijanta': 'Tvoje izmene - postava kako je sačuvana', 'Transfera': len(kupljeni),
         'Očekivano': round(sacuvano, 1), 'Razlika vs predlog': round(sacuvano - predlog, 1),
         'Kredita posle': kredita(sada)},
        {'Varijanta': 'Tvoje izmene (najbolja postava)', 'Transfera': len(kupljeni),
         'Očekivano': round(tvoje_najbolje, 1), 'Razlika vs predlog': round(tvoje_najbolje - predlog, 1),
         'Kredita posle': kredita(sada)},
        {'Varijanta': 'Predlog (najbolja postava)', 'Transfera': len(predlog_potezi),
         'Očekivano': round(predlog, 1), 'Razlika vs predlog': 0.0,
         'Kredita posle': kredita(predlog_sastav)},
    ]
    if vise_termina:
        # postava se menja između termina (npr. T1 igrači sada u startu) -> sačuvanu postavu ne ocenjujemo
        redovi.pop(1)
    stampaj(pd.DataFrame(redovi))
    if vise_termina:
        print("Poredi se samo izbor igrača: sačuvana postava se ne ocenjuje jer je menjaš između termina.")
    elif tvoje_najbolje - sacuvano >= 0.5:
        print(f"🚨 Tvoja sačuvana postava gubi {tvoje_najbolje - sacuvano:.1f} očekivanih poena - "
              f"predlog postave za tvoj trenutni tim:")
        stampaj_postavu(sada, "🏀 Najbolja postava za tvoj tim iz aplikacije")


# ==================================================================
# GLAVNI PROGRAM
# ==================================================================
def kolo_kompletno(n):
    """Da li za kolo n već imamo sve podatke u novom formatu (pa ne treba preuzimanje)."""
    p2 = os.path.join(BASE_DIR, FOLDER_PATH, f"{n}.json")
    pi = os.path.join(BASE_DIR, PODACI_IGRACI_FOLDER, f"{n}.json")
    if not (os.path.exists(p2) and os.path.exists(pi)):
        return False
    try:
        with open(p2, encoding="utf-8") as f:
            timovi = json.load(f)
        with open(pi, encoding="utf-8") as f:
            igraci = json.load(f)
    except (OSError, ValueError):
        return False
    if not timovi or not igraci.get("players"):
        return False
    for t in timovi:
        # stari format (pre ID-jeva / ranga / transfera) -> treba ponovo preuzeti
        if "global_rank" not in t or "trades_in" not in t:
            return False
        if not t.get("players") or any("player_id" not in ig for ig in t["players"]):
            return False
    return True


def preuzmi(args):
    api = Api(load_token(), raw=args.raw)

    if args.list_tournaments:
        list_tournaments(api)
        return
    if not args.tournament:
        sys.exit("❌ Navedi ligu: -t <tournament_id>  (ID-jeve vidiš sa --list-tournaments)")

    config = get_league_config(api)
    last_done = (config.get("previous_matchday") or {}).get("number")
    print(f"Trenutno kolo: {config['current_matchday']['number']}, poslednje završeno: {last_done}")

    if args.rounds:
        rounds = args.rounds
    elif args.last:
        rounds = [last_done]
    else:
        # podrazumevano: sva završena kola, ali samo ona kojima nešto fali
        rounds = list(range(1, last_done + 1))

    # -r (konkretna kola) i --force uvek preuzimaju; inače preskoči kola koja već imamo.
    # Poslednje završeno kolo se UVEK preuzima ponovo (zaštita od naknadnih ispravki statistike).
    if not (args.rounds or args.force):
        potrebna = []
        for n in rounds:
            if not kolo_kompletno(n):
                potrebna.append(n)
            elif n == last_done and UVEK_OSVEZI_POSLEDNJE_KOLO:
                print(f"🔁 Kolo {n} (poslednje završeno): preuzimam ponovo, za slučaj ispravki statistike.")
                potrebna.append(n)
        preskocena = [n for n in rounds if n not in potrebna]
        if preskocena:
            print(f"✔️  Već imamo kompletne podatke za kola: {sazmi_kola(preskocena)} - preskačem.")
        rounds = potrebna
        if not rounds:
            print("✅ Svi podaci su ažurni, ništa se ne preuzima.")
            return

    os.makedirs(os.path.join(BASE_DIR, FOLDER_PATH), exist_ok=True)
    for n in rounds:
        out = os.path.join(BASE_DIR, FOLDER_PATH, f"{n}.json")
        data = fetch_round(api, args.tournament, config, n)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"💾 Snimljeno: {FOLDER_PATH}/{n}.json ({len(data)} timova)")

        stats = fetch_player_stats(api, config, n)
        os.makedirs(os.path.join(BASE_DIR, PODACI_IGRACI_FOLDER), exist_ok=True)
        with open(os.path.join(BASE_DIR, PODACI_IGRACI_FOLDER, f"{n}.json"), "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=1)
        print(f"💾 Snimljeno: {PODACI_IGRACI_FOLDER}/{n}.json ({len(stats['players'])} igrača Evrolige)")


def sazmi_kola(kola):
    """[1,2,3,5,7,8] -> '1-3, 5, 7-8'"""
    delovi, kola = [], sorted(kola)
    i = 0
    while i < len(kola):
        j = i
        while j + 1 < len(kola) and kola[j + 1] == kola[j] + 1:
            j += 1
        delovi.append(str(kola[i]) if i == j else f"{kola[i]}-{kola[j]}")
        i = j + 1
    return ", ".join(delovi)


def main():
    ap = argparse.ArgumentParser(description="EuroLeague Fantasy: preuzimanje + tabele")
    ap.add_argument("-t", "--tournament", type=int, default=DEFAULT_TOURNAMENT_ID, help="ID privatne lige")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--last", action="store_true", help="samo poslednje završeno kolo (ako mu nešto fali)")
    mode.add_argument("-r", "--rounds", type=int, nargs="+", help="broj(evi) kola - UVEK preuzima ponovo")
    mode.add_argument("--bez-preuzimanja", action="store_true", help="ne preuzimaj, samo ispiši tabele")
    ap.add_argument("--predlog", action="store_true",
                    help="SAMO predlog transfera i postave za sledeće kolo (bez ostalih tabela)")
    ap.add_argument("--force", action="store_true",
                    help="preuzmi ponovo i kola koja već imamo (sva, ili samo poslednje uz --last)")
    ap.add_argument("--raw", action="store_true", help=f"snimi sirove API odgovore u {RAW_FOLDER}/")
    ap.add_argument("--list-tournaments", action="store_true", help="prikaži tvoje lige i ID-jeve")
    args = ap.parse_args()

    if not args.bez_preuzimanja:
        try:
            preuzmi(args)
        except SystemExit as e:
            print(e.code if isinstance(e.code, str) else "❌ Preuzimanje prekinuto.")
            print("➡️  Tabele se prave iz postojećih podataka u podaci2/.")
        except requests.RequestException as e:
            print(f"❌ Greška pri preuzimanju: {e}")
            print("➡️  Tabele se prave iz postojećih podataka u podaci2/.")
        if args.list_tournaments:
            return

    if not args.predlog:
        obradi_podatke()
    if args.predlog or (PREDLOG_UVEK and not args.bez_preuzimanja):
        try:
            predlozi_transfere()
        except SystemExit as e:
            print(e.code if isinstance(e.code, str) else "❌ Predlog prekinut.")
        except requests.RequestException as e:
            print(f"❌ Greška pri preuzimanju za predlog: {e}")


if __name__ == "__main__":
    main()
