"""Zamiana rozmowy w pamięć: fakty, procedury i pytania o luki w wiedzy.

Ścieżka podstawowa to jedno wywołanie modelu zwracające JSON. Gdy model jest
niedostępny (tryb offline lub błąd sieci), działają reguły heurystyczne –
uboższe, ale dzięki nim pamięć nigdy nie przestaje rosnąć.
"""

from __future__ import annotations

import json
import re
import sqlite3

from ..llm import LLMClient, LLMError
from . import store

SUBJECT_USER = "użytkownik"

EXTRACTION_SYSTEM = """Jesteś modułem pamięci asystenta osobistego.
Na podstawie ostatniej wymiany zdań wypisz TYLKO trwałe informacje.

Zwróć wyłącznie JSON o strukturze:
{
  "facts": [{"subject": "...", "predicate": "...", "object": "...",
             "text": "zdanie po polsku", "confidence": 0.0-1.0,
             "single_valued": true/false}],
  "procedures": [{"name": "krótka nazwa", "kind": "rule|preference|workflow",
                  "trigger": "kiedy stosować", "steps": ["..."], "text": "opis"}],
  "questions": [{"question": "pytanie do użytkownika", "reason": "czego nie wiem"}]
}

Zasady:
- subject to "użytkownik", jeśli mowa o rozmówcy;
- "single_valued": true dla cech mających jedną wartość (imię, miasto, stanowisko);
- procedury to zasady i preferencje ("zawsze...", "nigdy...", "wolę...", powtarzalne procesy);
- questions tylko wtedy, gdy do sensownej pomocy naprawdę brakuje Ci informacji (maks. 2);
- nie zapisuj treści jednorazowych, small talku ani własnych domysłów;
- puste listy są poprawną odpowiedzią."""

# --------------------------------------------------------------- heurystyki
FACT_PATTERNS: list[tuple[str, str, bool]] = [
    (r"\b(?:mam na imię|nazywam się|jestem)\s+([A-ZĄĆĘŁŃÓŚŹŻ][\wąćęłńóśźż-]+)", "ma na imię", True),
    (r"\bmieszkam\s+w\s+([\wąćęłńóśźż\s-]{2,40})", "mieszka w", True),
    (r"\bpracuję\s+jako\s+([\wąćęłńóśźż\s-]{2,40})", "pracuje jako", True),
    (r"\bpracuję\s+w\s+([\wąćęłńóśźż\s-]{2,40})", "pracuje w", True),
    (r"\bpracuję\s+nad\s+([\wąćęłńóśźż\s-]{2,40})", "pracuje nad", False),
    (r"\bnie\s+lubię\s+([\wąćęłńóśźż\s-]{2,40})", "nie lubi", False),
    (r"\blubię\s+([\wąćęłńóśźż\s-]{2,40})", "lubi", False),
    (r"\buczę\s+się\s+([\wąćęłńóśźż\s-]{2,40})", "uczy się", False),
    (r"\bużywam\s+([\wąćęłńóśźż\s-]{2,40})", "używa", False),
    (r"\bmój\s+(?:projekt|pies|kot|zespół)\s+(?:to|nazywa się)\s+([\wąćęłńóśźż\s-]{2,40})", "ma", False),
]

PROCEDURE_PATTERNS: list[tuple[str, str]] = [
    (r"\b(?:zawsze|nigdy)\b[^.!?]{3,120}", "rule"),
    (r"\b(?:wolę|preferuję)\b[^.!?]{3,120}", "preference"),
    (r"\b(?:pamiętaj,?\s*(?:żeby|aby)|od\s+teraz)\b[^.!?]{3,120}", "rule"),
    (r"\b(?:kiedy|gdy)\b[^.!?]{3,60}(?:,\s*to|\s+to)\s[^.!?]{3,80}", "rule"),
]

#: podstawowe informacje, bez których asystent jest bezużyteczny
CORE_SLOTS: list[tuple[str, str]] = [
    ("ma na imię", "Jak mam się do Ciebie zwracać?"),
    ("pracuje jako", "Czym się zajmujesz zawodowo?"),
    ("pracuje nad", "Nad jakim projektem obecnie pracujesz?"),
    ("mieszka w", "W jakim mieście mieszkasz (przyda się przy strefach czasowych)?"),
]


#: spójniki kończące wartość faktu – „mieszkam w Gdańsku i pracuję jako..."
#: ma dać „Gdańsku", a nie całą resztę zdania
CONNECTORS = re.compile(
    r"\s+(?:i|oraz|albo|lub|ale|lecz|a|czyli|więc|bo|ponieważ|natomiast|zaś)\s+",
    flags=re.IGNORECASE | re.UNICODE,
)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" .,;:!?")


def _clean_object(value: str) -> str:
    return _clean(CONNECTORS.split(_clean(value), maxsplit=1)[0])


def heuristic_extract(text: str) -> dict:
    facts, procedures = [], []

    for pattern, predicate, single in FACT_PATTERNS:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE | re.UNICODE):
            obj = _clean_object(match.group(1))
            if len(obj) < 2:
                continue
            facts.append({
                "subject": SUBJECT_USER, "predicate": predicate, "object": obj,
                "text": f"{SUBJECT_USER} {predicate} {obj}", "confidence": 0.5,
                "single_valued": single,
            })

    for pattern, kind in PROCEDURE_PATTERNS:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE | re.UNICODE):
            sentence = _clean(match.group(0))
            if len(sentence) < 8:
                continue
            procedures.append({
                "name": " ".join(sentence.split()[:6]), "kind": kind,
                "trigger": "", "steps": [], "text": sentence,
            })

    return {"facts": facts, "procedures": procedures, "questions": []}


def _parse_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("brak obiektu JSON w odpowiedzi")
    return json.loads(raw[start:end + 1])


def llm_extract(client: LLMClient, user_text: str, assistant_text: str) -> dict:
    conversation = f"UŻYTKOWNIK: {user_text}\n\nASYSTENT: {assistant_text}"
    raw = client.chat(
        [{"role": "system", "content": EXTRACTION_SYSTEM},
         {"role": "user", "content": conversation}],
        temperature=0.0,
        json_mode=True,
    )
    data = _parse_json(raw)
    return {
        "facts": data.get("facts") or [],
        "procedures": data.get("procedures") or [],
        "questions": data.get("questions") or [],
    }


def missing_core_questions(conn: sqlite3.Connection, limit: int = 1,
                           current_text: str = "") -> list[dict]:
    """Pytania o podstawowe informacje, których jeszcze nie mamy w pamięci.

    `current_text` to bieżąca wypowiedź – dzięki niej nie pytamy o imię w tej
    samej turze, w której użytkownik właśnie je podał (fakt nie jest jeszcze
    zapisany, bo ekstrakcja biegnie po odpowiedzi)."""
    just_said = {f["predicate"] for f in heuristic_extract(current_text)["facts"]} if current_text else set()

    out = []
    for predicate, question in CORE_SLOTS:
        if predicate in just_said:
            continue
        known = conn.execute(
            "SELECT 1 FROM facts WHERE subject = ? AND predicate = ? AND status = 'active' LIMIT 1",
            (SUBJECT_USER, predicate),
        ).fetchone()
        already = conn.execute(
            "SELECT 1 FROM open_questions WHERE question = ? AND status IN ('answered','dismissed') LIMIT 1",
            (question,),
        ).fetchone()
        if not known and not already:
            out.append({"question": question, "reason": f"brak faktu: {predicate}"})
        if len(out) >= limit:
            break
    return out


def extract_and_store(conn: sqlite3.Connection, client: LLMClient, user_text: str,
                      assistant_text: str, source_message_id: int | None = None,
                      max_questions: int = 1) -> dict:
    """Uruchamia ekstrakcję i zapisuje wynik. Zwraca podsumowanie dla UI."""
    used_llm = False
    if client.offline:
        payload = heuristic_extract(user_text)
    else:
        try:
            payload = llm_extract(client, user_text, assistant_text)
            used_llm = True
        except (LLMError, ValueError, json.JSONDecodeError):
            payload = heuristic_extract(user_text)

    created = {"facts": [], "procedures": [], "questions": []}

    for fact in payload["facts"]:
        subject = str(fact.get("subject") or SUBJECT_USER)
        predicate = str(fact.get("predicate") or "").strip()
        object_ = str(fact.get("object") or "").strip()
        if not predicate or not object_:
            continue
        fact_id = store.upsert_fact(
            conn, client, subject, predicate, object_,
            text=fact.get("text"), confidence=float(fact.get("confidence", 0.6) or 0.6),
            source_message_id=source_message_id,
        )
        if fact.get("single_valued"):
            store.supersede_facts(conn, subject, predicate, fact_id)
        created["facts"].append({"id": fact_id, "text": fact.get("text") or f"{subject} {predicate} {object_}"})

    for proc in payload["procedures"]:
        text = str(proc.get("text") or "").strip()
        if not text:
            continue
        name = str(proc.get("name") or " ".join(text.split()[:6])).strip()
        steps = [str(s) for s in (proc.get("steps") or [])]
        proc_id = store.upsert_procedure(
            conn, client, name, text, kind=str(proc.get("kind") or "rule"),
            trigger=str(proc.get("trigger") or ""), steps=steps,
        )
        created["procedures"].append({"id": proc_id, "text": text})

    questions = list(payload["questions"]) + missing_core_questions(conn, max_questions)
    for item in questions:
        question = str(item.get("question") or "").strip()
        if not question:
            continue
        question_id = store.add_question(conn, question, str(item.get("reason") or ""))
        if question_id:
            created["questions"].append({"id": question_id, "question": question})

    created["used_llm"] = used_llm
    return created
