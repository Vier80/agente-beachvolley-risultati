"""Agente Beach Volley risultati (progetto LA28) - versione 0.1 (14/12/2026)

Legge dal servizio pubblico VIS della FIVB (https://www.fivb.org/vis2009/XmlRequest.asmx)
gli incontri di beach volley dal 1/1/2025 e li scrive nel database Notion
"🏐 Agente Beach Volley": UNA RIGA PER INCONTRO, con la coppia vincitrice come Coppia 1.

Decisioni di Gualtiero (14/12/2026, scheda 77):
  - livelli: Elite16, World Series, Finals, Campionati del Mondo (+ Giochi Olimpici); Challenge escluso
  - dal 1/1/2025, qualificazioni comprese (colonna Fase)
  - turni tradotti in italiano (tabella TURNI qui sotto)
  - nessun lancio automatico: il workflow parte solo a mano

Regole di sicurezza (README del progetto):
  - scrive SOLO righe nuove: niente modifiche, niente cancellazioni (regola 10)
  - legge Notion a blocchi, per anno, per il limite delle 10.000 righe (regola 11)
  - anti-doppioni: ID univoco + "impronta" dell'incontro (lezione del taekwondo, scheda 61 §11)

Variabili d'ambiente:
  NOTION_TOKEN, NOTION_DATABASE_ID   (Secrets del repository)
  DRY_RUN      "true" (predefinito) = prova: non scrive in Notion, prepara solo rapporto e CSV
  DATA_INIZIO  prima data dei tornei, AAAA-MM-GG (predefinita 2025-01-01)
  SOLO_TORNEO  numero VIS di un solo torneo (es. 8978) per una prova veloce

File prodotti (negli Artifacts del workflow):
  rapporto_beachvolley.txt  riepilogo del lancio
  prova_beachvolley.csv     gli incontri NUOVI che verrebbero scritti (o che sono stati scritti)
"""
import csv
import os
import re
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import date, datetime
from urllib.parse import quote

import requests

VERSIONE = "0.1"
INIZIO_LANCIO = time.time()
LIMITE_MINUTI = 330          # il workflow ha 350 minuti: ci fermiamo prima, il resto al lancio dopo


# ------------------------------------------------------------------ parametri
def _pulisci(valore):
    """Toglie da un campo del workflow eventuali 'NOME =' o virgolette (errore già visto col taekwondo)."""
    v = (valore or "").strip().strip("'\"")
    v = re.sub(r"^[A-Za-z_ ]+\s*[=:]\s*", "", v)
    return v.strip().strip("'\"")


def _id_notion(raw):
    """Accetta l'ID del database anche con i trattini o dentro un link."""
    raw = (raw or "").strip().replace("-", "")
    trovato = re.search(r"[0-9a-fA-F]{32}", raw)
    return trovato.group(0) if trovato else raw


NOTION_TOKEN = os.getenv("NOTION_TOKEN", "").strip()
DATABASE_ID = _id_notion(os.getenv("NOTION_DATABASE_ID", ""))
DRY_RUN = (_pulisci(os.getenv("DRY_RUN")) or "true").lower() != "false"
DATA_INIZIO = _pulisci(os.getenv("DATA_INIZIO")) or "2025-01-01"
SOLO_TORNEO = _pulisci(os.getenv("SOLO_TORNEO"))

URL_VIS = "https://www.fivb.org/vis2009/XmlRequest.asmx?Request="
PAUSA_VIS = 0.5              # secondi tra due richieste al VIS (cortesia)
PAUSA_NOTION = 0.35          # secondi tra due scritture in Notion (limite: 3 al secondo)

# Tipi di torneo del VIS (campo "Type") -> opzione di "Livello" in Notion
LIVELLI = {
    "5": "Giochi Olimpici",
    "4": "Campionati del Mondo",
    "54": "Finals",          # Beach Pro Tour Finals (Doha 2022-2024)
    "33": "Finals",          # World Tour Finals (2015-2019; utile solo se DATA_INIZIO è anteriore)
    "3": "World Series",     # nuova serie dal 2027
    "51": "Elite16",         # Beach Pro Tour Elite / Beach Elite
}
GENERE = {"0": "Men", "1": "Women"}
FASE = {"3": "Qualificazione", "4": "Tabellone principale"}

# Turni: codice VIS (RoundCode) -> opzione di "Turno" in Notion (traduzione decisa il 14/12/2026)
TURNI = {
    "I": "Qualificazione turno 1", "II": "Qualificazione turno 2", "III": "Qualificazione turno 3",
    "LL": "Lucky loser",
    "R32": "Tabellone da 32", "R24": "Tabellone da 24", "R18": "Tabellone da 18",
    "R16": "Tabellone da 16", "R12": "Tabellone da 12",
    "QF": "Quarti di finale", "SF": "Semifinale", "F3": "Finale 3° posto", "F1": "Finale",
}

# Esito (ResultType del VIS) -> opzione di "Esito" in Notion e coppia che ha il problema
ESITI = {
    "0": ("Normale", None),
    "1": ("Forfait", "A"), "2": ("Forfait", "B"),
    "4": ("Infortunio", "A"), "5": ("Infortunio", "B"),
    "7": ("Fuori torneo", "A"), "8": ("Fuori torneo", "B"),
    "10": ("Squalifica", "A"), "11": ("Squalifica", "B"),
}
# Stati dell'incontro che vogliono dire "risultato definitivo" (12 finito, 13 ufficiale, 14 corretto, 15 chiuso)
STATI_FINITI = {"12", "13", "14", "15"}

CAMPI_TORNEO = "No Code Name Title Type Gender StartDateMainDraw EndDateMainDraw Status"
CAMPI_INCONTRO = ("No NoTournament LocalDate RoundName RoundCode RoundPhase TeamAName TeamBName "
                  "TeamAFederationCode TeamBFederationCode NoTeamA NoTeamB NoPlayerA1 NoPlayerA2 NoPlayerB1 "
                  "NoPlayerB2 MatchPointsA MatchPointsB PointsTeamASet1 PointsTeamBSet1 PointsTeamASet2 "
                  "PointsTeamBSet2 PointsTeamASet3 PointsTeamBSet3 ResultType Status WinnerRank LoserRank")

# Nomi ESATTI delle colonne del database (scheda 77 §6) e tipo atteso
COLONNE = {
    "Incontro": "title", "Coppia 1": "rich_text", "NOC 1": "rich_text", "ID VIS 1": "rich_text",
    "Coppia 2": "rich_text", "NOC 2": "rich_text", "ID VIS 2": "rich_text", "Gender": "select",
    "Score": "rich_text", "Set": "rich_text", "Esito": "select", "Fase": "select", "Turno": "select",
    "Piazzamento vincitore": "number", "Piazzamento sconfitto": "number", "Torneo": "select",
    "Livello": "select", "Data": "date", "Fonte": "url", "ID univoco": "rich_text",
}

SESSIONE = requests.Session()
SESSIONE.headers.update({"User-Agent": f"LA28-agente-beachvolley/{VERSIONE} (progetto personale, GitHub vier80)"})
CONTA = Counter()            # contatori per il rapporto
AVVISI = []                  # cose da segnalare nel rapporto


def stop(msg):
    print(f"ERRORE: {msg}")
    sys.exit(1)


def tempo_scaduto():
    return (time.time() - INIZIO_LANCIO) / 60 > LIMITE_MINUTI


# ------------------------------------------------------------------ VIS
def vis(richiesta_xml):
    """Manda una richiesta al VIS e restituisce l'albero XML. Riprova 4 volte; controlla le risposte tagliate."""
    url = URL_VIS + quote("<Requests>" + richiesta_xml + "</Requests>")
    ultimo = None
    for tentativo in range(4):
        try:
            r = SESSIONE.get(url, timeout=120)
            if r.status_code != 200:
                raise RuntimeError(f"stato HTTP {r.status_code}")
            if not r.text.rstrip().endswith("</Responses>"):      # risposta arrivata a metà
                CONTA["risposte VIS tagliate (riscaricate)"] += 1
                raise RuntimeError("risposta tagliata")
            CONTA["richieste VIS riuscite"] += 1
            time.sleep(PAUSA_VIS)
            return ET.fromstring(r.text.encode("utf-8"))
        except Exception as e:
            ultimo = e
            time.sleep(3 + 5 * tentativo)
    CONTA["richieste VIS fallite"] += 1
    raise RuntimeError(f"il VIS non risponde: {ultimo}")


def righe(albero, tag):
    return [dict(e.attrib) for e in albero.iter(tag)]


def url_fonte(numero_incontro):
    """Indirizzo cliccabile che mostra i dati dell'incontro direttamente dal VIS."""
    return URL_VIS + quote(f"<Requests><Request Type='GetBeachMatch' No='{numero_incontro}'/></Requests>")


# ------------------------------------------------------------------ dall'incontro VIS alla riga Notion
def intero(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def semplice(testo):
    """Testo senza accenti, minuscolo e senza spazi doppi: serve per l'impronta."""
    t = unicodedata.normalize("NFKD", str(testo or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def impronta(no_torneo, turno, coppia1, coppia2, score):
    """Riconosce lo stesso incontro anche se il VIS dovesse cambiargli il numero."""
    return "|".join(semplice(x) for x in (no_torneo, turno, coppia1, coppia2, score))


def nome_torneo(t):
    """Nome del torneo per la select 'Torneo': senza virgole (non ammesse) e senza spazi doppi."""
    nome = (t.get("Title") or t.get("Name") or f"Torneo {t.get('No')}").replace(",", " ")
    return re.sub(r"\s+", " ", nome).strip()[:100]


def converti(m, t):
    """Trasforma un incontro VIS in una riga per Notion (vincitore per primo).
    Restituisce (riga, motivo_scarto)."""
    if m.get("NoTeamA") == "-1" or m.get("NoTeamB") == "-1":
        return None, "bye (squadra assente)"
    if intero(m.get("NoTeamA")) in (None, 0) or intero(m.get("NoTeamB")) in (None, 0):
        return None, "squadre non ancora note"
    if m.get("Status") and m.get("Status") not in STATI_FINITI:
        return None, "incontro non ancora finito"
    a, b = intero(m.get("MatchPointsA")) or 0, intero(m.get("MatchPointsB")) or 0
    esito, chi = ESITI.get(m.get("ResultType") or "0", (None, None))
    if esito is None:
        return None, f"esito non gestito (ResultType {m.get('ResultType')})"
    if a == b:
        # pari: incontro non giocato, oppure vinto a tavolino senza set -> vince chi NON ha il problema
        if chi == "A":
            a, b = 0, 1
        elif chi == "B":
            a, b = 1, 0
        else:
            return None, "senza risultato (0-0)"
    v, p = ("A", "B") if a > b else ("B", "A")     # lato del vincitore e dello sconfitto

    set_txt = []
    for s in (1, 2, 3):
        pv, pp = m.get(f"PointsTeam{v}Set{s}"), m.get(f"PointsTeam{p}Set{s}")
        if pv not in (None, "") and pp not in (None, ""):
            set_txt.append(f"{pv}-{pp}")

    codice = (m.get("RoundCode") or "").strip()
    nome_vis = (m.get("RoundName") or "").strip()
    if codice in TURNI:
        turno = TURNI[codice]
    elif re.fullmatch(r"P[A-Z]", codice):
        turno = f"Girone {codice[1]}"                 # PA -> Girone A, PB -> Girone B ...
    else:
        turno = nome_vis or codice or "?"             # turno nuovo: scritto come nel VIS
        CONTA[f"turno non tradotto: {turno} ({codice})"] += 1

    coppia1, coppia2 = (m.get(f"Team{v}Name") or "").strip(), (m.get(f"Team{p}Name") or "").strip()
    score = f"{max(a, b)}-{min(a, b)}"
    riga = {
        "Incontro": f"{coppia1} vs {coppia2}",
        "Coppia 1": coppia1, "NOC 1": m.get(f"Team{v}FederationCode") or "",
        "ID VIS 1": ",".join(x for x in (m.get(f"NoPlayer{v}1"), m.get(f"NoPlayer{v}2")) if x),
        "Coppia 2": coppia2, "NOC 2": m.get(f"Team{p}FederationCode") or "",
        "ID VIS 2": ",".join(x for x in (m.get(f"NoPlayer{p}1"), m.get(f"NoPlayer{p}2")) if x),
        "Gender": GENERE.get(t.get("Gender"), ""),
        "Score": score,
        "Set": " · ".join(set_txt),
        "Esito": esito,
        "Fase": FASE.get(m.get("RoundPhase"), "Tabellone principale"),
        "Turno": turno,
        # WinnerRank/LoserRank: >0 = piazzamento finale deciso da questo incontro; 0 o negativo = nessuno
        "Piazzamento vincitore": intero(m.get("WinnerRank")) if (intero(m.get("WinnerRank")) or 0) > 0 else None,
        "Piazzamento sconfitto": intero(m.get("LoserRank")) if (intero(m.get("LoserRank")) or 0) > 0 else None,
        "Torneo": nome_torneo(t),
        "Livello": LIVELLI.get(t.get("Type"), ""),
        "Data": m.get("LocalDate") or t.get("EndDateMainDraw") or "",
        "Fonte": url_fonte(m.get("No")),
        "ID univoco": f"VIS|{m.get('NoTournament')}|{m.get('No')}",
    }
    riga["_impronta"] = impronta(m.get("NoTournament"), turno, coppia1, coppia2, score)
    return riga, None


# ------------------------------------------------------------------ Notion
INTESTAZIONI = {"Authorization": f"Bearer {NOTION_TOKEN}", "Notion-Version": "2022-06-28",
                "Content-Type": "application/json"}


def notion(metodo, percorso, **kwargs):
    r = None
    for tentativo in range(5):
        r = requests.request(metodo, "https://api.notion.com/v1" + percorso, headers=INTESTAZIONI,
                             timeout=60, **kwargs)
        if r.status_code == 429 or r.status_code >= 500:      # troppe richieste o errore di Notion: aspetto
            time.sleep(float(r.headers.get("Retry-After", 2)) + tentativo * 2)
            continue
        break
    if not r.ok:
        raise RuntimeError(f"Notion ha risposto {r.status_code}: {r.text[:400]}")
    return r.json()


def controlla_colonne():
    """Verifica che nel database ci siano tutte le colonne con il nome e il tipo giusto."""
    props = notion("GET", f"/databases/{DATABASE_ID}")["properties"]
    mancanti = [f"{n} ({tipo})" for n, tipo in COLONNE.items()
                if n not in props or props[n]["type"] != tipo]
    if mancanti:
        stop("nel database mancano o hanno un tipo diverso queste colonne: " + ", ".join(mancanti)
             + ". Controlla anche che la connessione «Agente Squash» sia aggiunta al database.")


def testo(prop):
    if not prop:
        return ""
    tipo = prop.get("type")
    if tipo in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in prop.get(tipo) or [])
    if tipo == "select":
        return (prop.get("select") or {}).get("name", "")
    return ""


def leggi_notion(anni):
    """Legge le righe già presenti, un anno alla volta (limite di 10.000 righe per ricerca).
    Restituisce gli ID univoci e le impronte già scritti."""
    ids, impronte = set(), set()
    blocchi = [(f"{a}-01-01", f"{a}-12-31") for a in anni] + [None]   # None = righe senza Data
    for blocco in blocchi:
        if blocco:
            filtro = {"and": [{"property": "Data", "date": {"on_or_after": blocco[0]}},
                              {"property": "Data", "date": {"on_or_before": blocco[1]}}]}
        else:
            filtro = {"property": "Data", "date": {"is_empty": True}}
        corpo, cursore, quante = {"page_size": 100, "filter": filtro}, None, 0
        while True:
            if cursore:
                corpo["start_cursor"] = cursore
            dati = notion("POST", f"/databases/{DATABASE_ID}/query", json=corpo)
            for pagina in dati["results"]:
                p = pagina["properties"]
                uid = testo(p.get("ID univoco"))
                ids.add(uid)
                no_torneo = uid.split("|")[1] if uid.count("|") >= 2 else ""
                impronte.add(impronta(no_torneo, testo(p.get("Turno")), testo(p.get("Coppia 1")),
                                      testo(p.get("Coppia 2")), testo(p.get("Score"))))
                quante += 1
            if quante >= 9900:
                stop(f"il blocco {blocco} ha quasi 10.000 righe: serve dividere la lettura in blocchi più piccoli")
            if not dati.get("has_more"):
                break
            cursore = dati["next_cursor"]
        print(f"  Notion, blocco {blocco[0][:4] if blocco else 'senza data'}: {quante} righe")
    return ids, impronte


def valore_notion(nome, valore):
    tipo = COLONNE[nome]
    if tipo == "title":
        return {"title": [{"text": {"content": str(valore)[:2000]}}]}
    if tipo == "rich_text":
        return {"rich_text": [{"text": {"content": str(valore)[:2000]}}] if valore else []}
    if tipo == "select":
        return {"select": {"name": str(valore).replace(",", " ")[:100]} if valore else None}
    if tipo == "number":
        return {"number": valore}
    if tipo == "date":
        return {"date": {"start": valore} if valore else None}
    if tipo == "url":
        return {"url": valore or None}
    raise RuntimeError(f"tipo non gestito: {tipo}")


def scrivi(riga):
    props = {n: valore_notion(n, riga.get(n)) for n in COLONNE}
    notion("POST", "/pages", json={"parent": {"database_id": DATABASE_ID}, "properties": props})
    time.sleep(PAUSA_NOTION)


# ------------------------------------------------------------------ programma principale
def main():
    print(f"Agente Beach Volley {VERSIONE} - {'PROVA (non scrive)' if DRY_RUN else 'LANCIO VERO'} "
          f"- tornei dal {DATA_INIZIO}" + (f" - solo il torneo {SOLO_TORNEO}" if SOLO_TORNEO else ""))
    if not NOTION_TOKEN or not DATABASE_ID:
        if DRY_RUN:
            AVVISI.append("NOTION_TOKEN o NOTION_DATABASE_ID mancanti: la prova non confronta con Notion "
                          "(tutti gli incontri risultano nuovi)")
        else:
            stop("mancano NOTION_TOKEN o NOTION_DATABASE_ID (controlla i Secrets del repository)")

    # 1) tornei
    oggi = date.today().isoformat()
    tutti = righe(vis(f"<Request Type='GetBeachTournamentList' Fields='{CAMPI_TORNEO}'/>"), "BeachTournament")
    print(f"Tornei nel VIS: {len(tutti)}")
    if SOLO_TORNEO:
        tornei = [t for t in tutti if t.get("No") == SOLO_TORNEO]
        if tornei and tornei[0].get("Type") not in LIVELLI:
            AVVISI.append(f"il torneo {SOLO_TORNEO} non è di un livello scelto (tipo {tornei[0].get('Type')}): "
                          f"lo leggo lo stesso perché indicato in SOLO_TORNEO")
    else:
        tornei = [t for t in tutti
                  if t.get("Type") in LIVELLI and t.get("Gender") in GENERE
                  and DATA_INIZIO <= (t.get("StartDateMainDraw") or "0000") <= oggi]
    tornei.sort(key=lambda t: (t.get("StartDateMainDraw") or "", t.get("Gender") or ""))
    print(f"Tornei da leggere: {len(tornei)}")
    if not tornei:
        stop("nessun torneo da leggere: controlla DATA_INIZIO e SOLO_TORNEO")

    # 2) righe già in Notion
    ids, impronte = set(), set()
    if NOTION_TOKEN and DATABASE_ID:
        controlla_colonne()
        anni = range(int(DATA_INIZIO[:4]), date.today().year + 2)
        ids, impronte = leggi_notion(anni)
        print(f"Righe già presenti in Notion: {len(ids)}")

    # 3) incontri di ogni torneo
    nuovi, per_torneo, vuoti = [], defaultdict(Counter), []
    for t in tornei:
        if tempo_scaduto():
            AVVISI.append("tempo quasi finito: lettura interrotta, il resto al prossimo lancio")
            break
        try:
            incontri = righe(vis(f"<Request Type='GetBeachMatchList' Fields='{CAMPI_INCONTRO}'>"
                                 f"<Filter NoTournament='{t['No']}'/></Request>"), "BeachMatch")
        except RuntimeError as e:
            AVVISI.append(f"torneo {t['No']} {nome_torneo(t)} non letto: {e}")
            continue
        chiave = f"{t.get('StartDateMainDraw')} {GENERE.get(t.get('Gender'))} {nome_torneo(t)} ({t['No']})"
        if not incontri:
            vuoti.append(chiave)
        for m in incontri:
            riga, motivo = converti(m, t)
            if motivo:
                CONTA[f"scartati: {motivo}"] += 1
                continue
            per_torneo[chiave]["letti"] += 1
            if riga["ID univoco"] in ids:
                per_torneo[chiave]["già in Notion"] += 1
                continue
            if riga["_impronta"] in impronte:
                CONTA["doppioni evitati (stesso incontro con un altro numero)"] += 1
                per_torneo[chiave]["già in Notion"] += 1
                continue
            ids.add(riga["ID univoco"])
            impronte.add(riga["_impronta"])
            per_torneo[chiave]["nuovi"] += 1
            nuovi.append(riga)
    print(f"Incontri nuovi da scrivere: {len(nuovi)}")

    # 4) scrittura
    scritti, errori = 0, 0
    if not DRY_RUN:
        for i, riga in enumerate(nuovi, 1):
            if tempo_scaduto():
                AVVISI.append(f"tempo quasi finito: scritti {scritti} su {len(nuovi)}, il resto al prossimo lancio")
                break
            try:
                scrivi(riga)
                scritti += 1
            except RuntimeError as e:
                errori += 1
                print(f"  Errore su {riga['ID univoco']}: {e}")
                if errori >= 20:
                    AVVISI.append("troppi errori di scrittura: lancio interrotto")
                    break
            if i % 250 == 0:
                print(f"  ... {i}/{len(nuovi)} righe scritte")

    # 5) file per il controllo
    campi_csv = [c for c in COLONNE if c != "Fonte"] + ["Fonte"]
    with open("prova_beachvolley.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=campi_csv, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(nuovi)

    livelli, fasi, turni, esiti = Counter(), Counter(), Counter(), Counter()
    for r in nuovi:
        livelli[r["Livello"]] += 1
        fasi[r["Fase"]] += 1
        turni[r["Turno"]] += 1
        esiti[r["Esito"]] += 1
    rap = [f"AGENTE BEACH VOLLEY {VERSIONE} - {datetime.now().strftime('%d/%m/%Y %H:%M')} UTC",
           f"Modalità: {'PROVA (dry_run): nulla scritto in Notion' if DRY_RUN else 'LANCIO VERO'}",
           f"Tornei dal {DATA_INIZIO}: letti {len(tornei)}" + (f" (solo {SOLO_TORNEO})" if SOLO_TORNEO else ""),
           f"Righe già in Notion all'inizio: {len(ids) - len(nuovi)}",
           f"Incontri nuovi: {len(nuovi)}" + ("" if DRY_RUN else f" · scritti {scritti} · errori {errori}"),
           "", "NUOVI PER LIVELLO"] + [f"  {k}: {v}" for k, v in livelli.most_common()]
    rap += ["", "NUOVI PER FASE"] + [f"  {k}: {v}" for k, v in fasi.most_common()]
    rap += ["", "NUOVI PER ESITO"] + [f"  {k}: {v}" for k, v in esiti.most_common()]
    rap += ["", "NUOVI PER TURNO"] + [f"  {k}: {v}" for k, v in turni.most_common()]
    rap += ["", "PER TORNEO (letti · già in Notion · nuovi)"]
    for k in sorted(per_torneo):
        c = per_torneo[k]
        rap.append(f"  {k}: {c['letti']} · {c['già in Notion']} · {c['nuovi']}")
    if vuoti:
        rap += ["", f"TORNEI SENZA INCONTRI ({len(vuoti)}, es. annullati o non ancora iniziati)"]
        rap += [f"  {k}" for k in vuoti]
    rap += ["", "CONTATORI"] + [f"  {k}: {v}" for k, v in sorted(CONTA.items())]
    if AVVISI:
        rap += ["", "AVVISI"] + [f"  - {a}" for a in AVVISI]
    testo_rap = "\n".join(rap)
    with open("rapporto_beachvolley.txt", "w", encoding="utf-8") as f:
        f.write(testo_rap + "\n")
    print("\n" + testo_rap)
    if errori:
        sys.exit(1)


if __name__ == "__main__":
    main()
