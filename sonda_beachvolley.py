"""Sonda Beach Volley risultati (progetto LA28) - versione 0.2 (14/12/2026)

SCOPO: solo VERIFICA. Non scrive nulla in Notion.
Controlla, dai server di GitHub, che il servizio pubblico VIS della FIVB
(https://www.fivb.org/vis2009/XmlRequest.asmx) risponda e conta, torneo per torneo,
quanti incontri si possono estrarre dal 1/1/2025 (decisione di Gualtiero del 14/12/2026)
per le categorie principali, qualificazioni comprese.

Il VIS è la banca dati ufficiale della FIVB: è la stessa fonte che alimenta
il sito Volleyball World. Le richieste sono "pubbliche" (nessuna password).

Cosa produce (cartella di lavoro, poi negli Artifacts del workflow):
  - rapporto_sonda_bv.txt   : riepilogo leggibile (per livello, per anno, anomalie)
  - tornei_bv.csv           : un torneo per riga, con il numero di incontri trovati
  - campione_bv.csv         : primi incontri normalizzati (vincitore sempre per primo)

Variabili d'ambiente (tutte facoltative):
  DATA_INIZIO   prima data dei tornei, AAAA-MM-GG (predefinita 2025-01-01)
  LIVELLI       elenco dei livelli da controllare, separati da virgola, con il numero VIS
                o il nome (predefinito: i livelli di PREDEFINITI qui sotto).
                Scrivi "tutti" per controllare tutta la tabella TUTTI_I_LIVELLI.
  SOLO_TORNEO   numero VIS di un solo torneo (es. 8978) per una prova veloce
  CAMPIONE      quanti incontri mettere in campione_bv.csv (predefinito 300)
"""
import csv
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import date
from urllib.parse import quote

import requests

VERSIONE = "0.2"
URL_VIS = "https://www.fivb.org/vis2009/XmlRequest.asmx?Request="

# ------------------------------------------------------------------ parametri
def _pulisci(valore):
    """Toglie da un campo del workflow eventuali 'NOME =' o virgolette (errore già visto col taekwondo)."""
    v = (valore or "").strip().strip("'\"")
    v = re.sub(r"^[A-Za-z_ ]+\s*[=:]\s*", "", v)
    return v.strip().strip("'\"")


DATA_INIZIO = _pulisci(os.getenv("DATA_INIZIO")) or "2025-01-01"
SOLO_TORNEO = _pulisci(os.getenv("SOLO_TORNEO"))
CAMPIONE = int(_pulisci(os.getenv("CAMPIONE")) or 300)
PAUSA = 0.5          # secondi di pausa tra una richiesta e l'altra (cortesia verso il sito)

# Tipi di torneo del VIS (campo "Type") -> nome del livello in italiano.
# I numeri vengono dalla documentazione VIS "BeachTournamentType"; il 51-54 sono
# i tipi del Beach Pro Tour (dal 2022), non documentati ma riconosciuti dai nomi.
TUTTI_I_LIVELLI = {
    "5": "Giochi Olimpici",
    "4": "Campionati del Mondo",
    "54": "Beach Pro Tour Finals",      # 2022-2024 (Doha)
    "33": "World Tour Finals",          # 2015-2019
    "3": "World Series",                # nuova serie dal 2027 (Dubai, gennaio 2027)
    "51": "Elite16",                    # Beach Pro Tour Elite (dal 2022)
    "52": "Challenge",                  # Beach Pro Tour Challenge (dal 2022)
    "0": "Grand Slam",                  # World Tour 2005-2016
    "32": "Major",                      # World Tour 2015-2016
    "1": "Open",                        # World Tour 2005-2016
    "38": "World Tour 5 stelle",        # 2017-2021
    "39": "World Tour 4 stelle",        # 2017-2021
    "40": "World Tour 3 stelle",        # 2017-2019
}
# Livelli richiesti da Gualtiero (14/12/2026): Elite, World Series, Finals, Mondiali.
# Le Olimpiadi sono comprese (nel periodo dal 2025 ci saranno solo quelle di LA28).
# Il Challenge (52) NON è compreso: si aggiunge scrivendo LIVELLI=Elite16,Challenge,... [DA DECIDERE]
PREDEFINITI = ["5", "4", "54", "33", "3", "51"]
_scelti = [x.strip() for x in _pulisci(os.getenv("LIVELLI")).split(",") if x.strip()]
if any(x.lower() == "tutti" for x in _scelti):
    LIVELLI = dict(TUTTI_I_LIVELLI)
elif _scelti:
    # si possono indicare sia i numeri (es. 51) sia i nomi (es. Elite16)
    LIVELLI = {k: v for k, v in TUTTI_I_LIVELLI.items() if k in _scelti or v in _scelti}
else:
    LIVELLI = {k: TUTTI_I_LIVELLI[k] for k in PREDEFINITI}

GENERE = {"0": "Men", "1": "Women"}
FASE = {"1": "Quota confederazione", "2": "Quota federazione", "3": "Qualificazione", "4": "Tabellone principale"}
ESITO = {"0": "Normale", "1": "Forfait A", "2": "Forfait B", "3": "Forfait entrambi", "4": "Infortunio A",
         "5": "Infortunio B", "6": "Infortunio entrambi", "7": "Fuori A", "8": "Fuori B", "9": "Fuori entrambi",
         "10": "Squalifica A", "11": "Squalifica B", "12": "Squalifica entrambi"}

CAMPI_TORNEO = "No Code Name Title Type Gender CountryCode StartDateMainDraw EndDateMainDraw Season Status"
CAMPI_INCONTRO = ("No NoInTournament NoTournament LocalDate RoundName RoundCode RoundPhase TeamAName TeamBName "
                  "TeamAFederationCode TeamBFederationCode NoTeamA NoTeamB NoPlayerA1 NoPlayerA2 NoPlayerB1 "
                  "NoPlayerB2 MatchPointsA MatchPointsB PointsTeamASet1 PointsTeamBSet1 PointsTeamASet2 "
                  "PointsTeamBSet2 PointsTeamASet3 PointsTeamBSet3 DurationSet1 DurationSet2 DurationSet3 "
                  "ResultType Status WinnerRank LoserRank")

SESSIONE = requests.Session()
SESSIONE.headers.update({"User-Agent": "LA28-sonda-beachvolley/0.2 (progetto personale, contatto: GitHub vier80)"})
RICHIESTE = Counter()   # quante richieste riuscite / fallite


# ------------------------------------------------------------------ chiamata al VIS
def vis(richiesta_xml):
    """Manda una richiesta al VIS e restituisce l'albero XML della risposta.
    Riprova fino a 4 volte se il sito non risponde o se la risposta è tagliata."""
    url = URL_VIS + quote("<Requests>" + richiesta_xml + "</Requests>")
    ultimo = None
    for tentativo in range(4):
        try:
            r = SESSIONE.get(url, timeout=120)
            if r.status_code != 200:
                raise RuntimeError(f"stato HTTP {r.status_code}")
            testo = r.text
            # controllo "pagina tagliata": la risposta deve chiudersi con </Responses>
            if not testo.rstrip().endswith("</Responses>"):
                raise RuntimeError("risposta tagliata (manca </Responses>)")
            RICHIESTE["ok"] += 1
            time.sleep(PAUSA)
            return ET.fromstring(testo.encode("utf-8"))
        except Exception as e:          # rete, XML non valido, risposta tagliata...
            ultimo = e
            RICHIESTE["ripetute"] += 1
            time.sleep(3 + 5 * tentativo)
    RICHIESTE["fallite"] += 1
    raise RuntimeError(f"il VIS non risponde: {ultimo}")


def righe(albero, tag):
    """Tutte le righe <tag .../> della risposta, come dizionari {campo: valore}."""
    return [dict(e.attrib) for e in albero.iter(tag)]


# ------------------------------------------------------------------ normalizzazione di un incontro
def intero(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def normalizza(m, torneo):
    """Trasforma un incontro VIS in una riga 'vincitore per primo' (come gli altri agenti).
    Restituisce (riga, motivo_scarto). Se l'incontro va scartato, riga = None."""
    if m.get("NoTeamA") == "-1" or m.get("NoTeamB") == "-1":
        return None, "bye (squadra assente)"
    if intero(m.get("NoTeamA")) in (None, 0) or intero(m.get("NoTeamB")) in (None, 0):
        return None, "squadre non ancora note"
    a, b = intero(m.get("MatchPointsA")) or 0, intero(m.get("MatchPointsB")) or 0
    esito = m.get("ResultType") or "0"
    if a == b:
        # pari: incontro non giocato oppure a tavolino senza set (si decide dal ResultType)
        if esito in ("1", "4", "7", "10"):       # problema della squadra A -> vince B
            a, b = 0, 1
        elif esito in ("2", "5", "8", "11"):     # problema della squadra B -> vince A
            a, b = 1, 0
        else:
            return None, "senza risultato (0-0)"
    vince_a = a > b
    lato_v, lato_p = ("A", "B") if vince_a else ("B", "A")
    set_txt = []
    for s in (1, 2, 3):
        pv, pp = m.get(f"PointsTeam{lato_v}Set{s}"), m.get(f"PointsTeam{lato_p}Set{s}")
        if pv not in (None, "") and pp not in (None, ""):
            set_txt.append(f"{pv}-{pp}")
    riga = {
        "ID univoco": f"VIS|{m.get('NoTournament')}|{m.get('No')}",
        "Torneo": torneo.get("Title") or torneo.get("Name"),
        "Livello": LIVELLI.get(torneo.get("Type"), torneo.get("Type")),
        "Gender": GENERE.get(torneo.get("Gender"), torneo.get("Gender")),
        "Fase": FASE.get(m.get("RoundPhase"), m.get("RoundPhase")),
        "Turno": m.get("RoundName"),
        "Coppia 1": m.get(f"Team{lato_v}Name"), "NOC 1": m.get(f"Team{lato_v}FederationCode"),
        "Coppia 2": m.get(f"Team{lato_p}Name"), "NOC 2": m.get(f"Team{lato_p}FederationCode"),
        # numeri VIS dei due giocatori di ogni coppia (servono per l'ELO del singolo atleta)
        "ID giocatori 1": ",".join(x for x in (m.get(f"NoPlayer{lato_v}1"), m.get(f"NoPlayer{lato_v}2")) if x),
        "ID giocatori 2": ",".join(x for x in (m.get(f"NoPlayer{lato_p}1"), m.get(f"NoPlayer{lato_p}2")) if x),
        "Score": f"{max(a, b)}-{min(a, b)}",
        "Set": " · ".join(set_txt),
        "Esito": ESITO.get(esito, esito),
        "Data": m.get("LocalDate") or torneo.get("EndDateMainDraw"),
        "Fonte": f"VIS GetBeachMatch No={m.get('No')}",
    }
    return riga, None


# ------------------------------------------------------------------ programma principale
def main():
    print(f"Sonda Beach Volley {VERSIONE} - tornei dal {DATA_INIZIO} - livelli: {', '.join(LIVELLI.values())}")
    oggi = date.today().isoformat()

    # 1) elenco di TUTTI i tornei del VIS (una sola richiesta, circa 2,5 MB)
    tornei = righe(vis(f"<Request Type='GetBeachTournamentList' Fields='{CAMPI_TORNEO}'/>"), "BeachTournament")
    print(f"Tornei nel VIS (tutti gli anni e tutti i livelli): {len(tornei)}")
    scelti = [t for t in tornei
              if t.get("Type") in LIVELLI
              and (t.get("StartDateMainDraw") or "") >= DATA_INIZIO
              and (t.get("StartDateMainDraw") or "9999") <= oggi
              and t.get("Gender") in GENERE]
    if SOLO_TORNEO:
        scelti = [t for t in tornei if t.get("No") == SOLO_TORNEO]
    scelti.sort(key=lambda t: (t.get("StartDateMainDraw"), t.get("Gender")))
    print(f"Tornei da controllare: {len(scelti)}")
    if not scelti:
        print("Nessun torneo scelto: controlla DATA_INIZIO, LIVELLI o SOLO_TORNEO.")
        sys.exit(1)

    # 2) incontri di ogni torneo
    per_livello = defaultdict(Counter)
    per_anno = defaultdict(Counter)
    scarti = Counter()
    esiti = Counter()
    turni = Counter()
    vuoti, ids, campione, elenco = [], set(), [], []
    for i, t in enumerate(scelti, 1):
        try:
            incontri = righe(vis(f"<Request Type='GetBeachMatchList' Fields='{CAMPI_INCONTRO}'>"
                                 f"<Filter NoTournament='{t['No']}'/></Request>"), "BeachMatch")
        except RuntimeError as e:
            print(f"  ERRORE sul torneo {t['No']} {t.get('Title')}: {e}")
            elenco.append({**t, "Incontri": "ERRORE", "Principale": "", "Qualificazione": ""})
            continue
        buoni = Counter()
        for m in incontri:
            riga, motivo = normalizza(m, t)
            if motivo:
                scarti[motivo] += 1
                continue
            if riga["ID univoco"] in ids:
                scarti["ID univoco ripetuto"] += 1
                continue
            ids.add(riga["ID univoco"])
            buoni[riga["Fase"]] += 1
            esiti[riga["Esito"]] += 1
            turni[riga["Turno"]] += 1
            if len(campione) < CAMPIONE:
                campione.append(riga)
        liv = LIVELLI.get(t["Type"], t["Type"])
        anno = (t.get("StartDateMainDraw") or "????")[:4]
        tot = sum(buoni.values())
        per_livello[liv]["tornei"] += 1
        per_livello[liv]["incontri"] += tot
        per_livello[liv]["principale"] += buoni["Tabellone principale"]
        per_anno[anno][liv] += tot
        if tot == 0:
            vuoti.append(t)
        elenco.append({**t, "Incontri": tot, "Principale": buoni["Tabellone principale"],
                       "Qualificazione": tot - buoni["Tabellone principale"]})
        if i % 50 == 0:
            print(f"  ... {i}/{len(scelti)} tornei letti")

    # 3) per i tornei senza incontri (es. annullati o appena iniziati) provo la classifica finale
    classifiche = []
    for t in vuoti[:60]:
        try:
            cl = righe(vis(f"<Request Type='GetBeachTournamentRanking' No='{t['No']}' "
                           f"Fields='Rank TeamName TeamFederationCode EarnedPointsTeam'/>"),
                       "BeachTournamentRankingEntry")
        except RuntimeError:
            cl = []
        classifiche.append((t, len(cl)))

    # 4) file di uscita
    with open("tornei_bv.csv", "w", newline="", encoding="utf-8-sig") as f:
        campi = ["No", "Code", "Title", "Name", "Type", "Gender", "CountryCode", "StartDateMainDraw",
                 "EndDateMainDraw", "Status", "Incontri", "Principale", "Qualificazione"]
        w = csv.DictWriter(f, fieldnames=campi, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(elenco)
    if campione:
        with open("campione_bv.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(campione[0].keys()), delimiter=";")
            w.writeheader()
            w.writerows(campione)

    r = [f"SONDA BEACH VOLLEY {VERSIONE} - {date.today().isoformat()}",
         f"Fonte: {URL_VIS}... (servizio pubblico VIS della FIVB)",
         f"Tornei dal {DATA_INIZIO}; controllati {len(scelti)}",
         f"Richieste: riuscite {RICHIESTE['ok']}, ripetute {RICHIESTE['ripetute']}, fallite {RICHIESTE['fallite']}",
         "", "INCONTRI UTILI PER LIVELLO (bye e incontri senza risultato esclusi)"]
    for liv, c in sorted(per_livello.items(), key=lambda x: -x[1]["incontri"]):
        r.append(f"  {liv:<25} tornei {c['tornei']:>4}   incontri {c['incontri']:>6}   "
                 f"di cui tabellone principale {c['principale']:>6}")
    r.append(f"  TOTALE incontri utili: {sum(c['incontri'] for c in per_livello.values())}")
    r += ["", "INCONTRI PER ANNO"]
    for anno in sorted(per_anno):
        r.append(f"  {anno}: {sum(per_anno[anno].values()):>6}   " +
                 ", ".join(f"{k} {v}" for k, v in per_anno[anno].most_common()))
    r += ["", "SCARTI"] + [f"  {k}: {v}" for k, v in scarti.most_common()]
    r += ["", "ESITI DEGLI INCONTRI TENUTI"] + [f"  {k}: {v}" for k, v in esiti.most_common()]
    r += ["", "TURNI (nomi come nel VIS)"] + [f"  {k}: {v}" for k, v in turni.most_common()]
    r += ["", f"TORNEI SENZA INCONTRI: {len(vuoti)} (con la classifica finale, se c'è)"]
    for t, n in classifiche:
        r.append(f"  {t['No']:>5} {t.get('StartDateMainDraw')} {GENERE.get(t.get('Gender'))} "
                 f"{LIVELLI.get(t['Type'])}: {t.get('Title') or t.get('Name')} - squadre in classifica: {n}")
    if len(vuoti) > len(classifiche):
        r.append(f"  ... e altri {len(vuoti) - len(classifiche)} tornei (vedi tornei_bv.csv, colonna Incontri = 0)")
    testo = "\n".join(r)
    with open("rapporto_sonda_bv.txt", "w", encoding="utf-8") as f:
        f.write(testo + "\n")
    print("\n" + testo)
    if RICHIESTE["ok"] == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
