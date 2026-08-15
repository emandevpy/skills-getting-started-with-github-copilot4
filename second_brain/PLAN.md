# Second Brain — plan aplikacji

Osobisty asystent z trwałą pamięcią: pamięta, o czym rozmawialiście, przypomina to na
żądanie i sam dopytuje, gdy czegoś o Tobie nie wie. Działa na modelach lokalnych
(Ollama / llama.cpp / LM Studio) albo na dużych modelach przez llmproxy.

## 1. Decyzje wyjściowe

| Decyzja | Wybór | Dlaczego |
|---|---|---|
| Interfejs | Desktop (Electron) + backend Python | Aplikacja lokalna, jedno okno, natywne uruchomienie |
| Pamięć | SQLite + `sqlite-vec` + FTS5 | Jeden plik `.db`, zero infrastruktury, prosty backup |
| Modele | Jeden klient zgodny z OpenAI | Ollama, LM Studio i llmproxy mówią tym samym API |
| Zakres | Plan + działający szkielet | Ten katalog zawiera działający MVP |

Świadomie **poza zakresem MVP**: powiadomienia/przypomnienia, synchronizacja między
urządzeniami, wielu użytkowników, załączniki i import plików (patrz §9).

## 2. Architektura

```
┌──────────────────────────────┐
│  Electron (desktop/main.js)  │  uruchamia backend, pokazuje okno
└───────────────┬──────────────┘
                │ http://127.0.0.1:8765
┌───────────────▼──────────────┐
│  Panele UI (ui/)             │  Rozmowa · Oś czasu · Wiedza · Zasady · Pytania · Ustawienia
└───────────────┬──────────────┘
                │ REST /api/*
┌───────────────▼──────────────────────────────────────────────┐
│  FastAPI (backend/app.py)                                     │
│  ┌────────────────────────────────────────────────────────┐  │
│  │ assistant.py — pętla jednej tury rozmowy               │  │
│  ├──────────────┬───────────────┬─────────────────────────┤  │
│  │ memory/store │ memory/       │ memory/extract          │  │
│  │  (zapis)     │  retrieval    │  (rozmowa → pamięć)     │  │
│  ├──────────────┴───────────────┴─────────────────────────┤  │
│  │ llm.py — local | proxy | offline (jedno API)            │  │
│  └────────────────────────────────────────────────────────┘  │
└───────────────┬──────────────────────────────────────────────┘
                │
        ┌───────▼────────┐        ┌─────────────────────────┐
        │ SQLite         │        │ model: Ollama / llmproxy│
        │ + vec0 + FTS5  │        └─────────────────────────┘
        └────────────────┘
```

Zasada: **backend jest jedynym miejscem, które dotyka bazy i modeli**. UI to cienki klient,
Electron to tylko okno — dzięki temu ta sama aplikacja działa też w przeglądarce.

## 3. Model pamięci

Trzy rodzaje pamięci mają osobne tabele źródłowe, ale **wspólny indeks wyszukiwania**
(`memory_items` + `memory_fts` + `memory_vec`), więc jedno zapytanie przeszukuje je naraz.

| Rodzaj | Odpowiada na pytanie | Tabele | Co tam trafia |
|---|---|---|---|
| **Epizodyczna** | „co i kiedy powiedzieliśmy?” | `episodes`, `messages` | wypowiedzi użytkownika + podsumowania zamkniętych epizodów |
| **Semantyczna** | „co jest prawdą?” | `facts` | trójki `podmiot–predykat–wartość` + zdanie po polsku |
| **Proceduralna** | „jak mam się zachowywać?” | `procedures` | zasady, preferencje, powtarzalne procesy (kroki w JSON) |
| *(pomocnicza)* | „czego nie wiem?” | `open_questions` | pytania do zadania użytkownikowi |

Szczegóły w [`backend/schema.sql`](backend/schema.sql).

Cykl życia wiedzy:

- **zapis** — każda wypowiedź użytkownika ląduje w pamięci epizodycznej i w indeksie;
- **ekstrakcja** — po każdej turze model wyciąga fakty, zasady i luki w wiedzy (JSON);
  bez modelu działają reguły heurystyczne, więc pamięć rośnie zawsze;
- **deduplikacja** — identyczna trójka podbija tylko pewność, nie tworzy duplikatu;
- **dezaktualizacja** — fakty jednowartościowe (imię, miasto, stanowisko) przy zmianie
  dostają status `superseded` i znikają z wyszukiwania, ale zostają w historii;
- **konsolidacja** — po `summarize_after` wiadomościach epizod jest zamykany
  podsumowaniem, które samo staje się wyszukiwalnym wspomnieniem (rozmowa sprzed
  miesiąca zajmuje 3 zdania, nie 200 wiadomości).

## 4. Przywoływanie (retrieval)

Wyszukiwanie hybrydowe: **wektory** (podobieństwo sensu) + **FTS5** (dokładne słowa,
nazwy własne, numery), połączone metodą Reciprocal Rank Fusion. RRF nie wymaga
kalibrowania skal i ratuje sytuację, w której jedna z metod kompletnie nie trafia.
Pamięć trwała ma lekką premię w rankingu (`procedural` 1.15, `semantic` 1.1, `episodic` 1.0).

Do promptu trafia `recall_top_k` (domyślnie 8) najlepszych wspomnień plus ostatnie
`history_turns` wiadomości bieżącego epizodu. **Panel „Przywołana pamięć" pokazuje na żywo,
co dokładnie zobaczył model** — bez tego nie da się debugować „dlaczego mi to odpisał".

## 5. Pętla jednej tury (`backend/assistant.py`)

1. jeśli w poprzedniej turze zadaliśmy pytanie → ta wypowiedź jest na nie odpowiedzią;
2. zapis wypowiedzi użytkownika (pamięć epizodyczna + indeks);
3. przywołanie pamięci hybrydowym wyszukiwaniem;
4. wybór jednego pytania o lukę w wiedzy (jeśli włączone);
5. budowa promptu: persona + blok `PAMIĘĆ` + historia epizodu + pytanie do zadania;
6. wywołanie modelu, zapis odpowiedzi, odnotowanie użycia wspomnień;
7. ekstrakcja nowej wiedzy i ewentualna konsolidacja epizodu.

## 6. Modele: lokalne i przez llmproxy

Wszystkie trzy tryby to ten sam klient, różnią się `base_url`, kluczem i nazwą modelu:

| Tryb | `base_url` | Zastosowanie |
|---|---|---|
| `lmstudio` | `http://127.0.0.1:1234/v1` | LM Studio — dane nie wychodzą z komputera |
| `local` | `http://127.0.0.1:11434/v1` | Ollama / llama.cpp — jw. |
| `proxy` | np. `http://127.0.0.1:4000/v1` | llmproxy / LiteLLM / OpenRouter — duże modele, jeden klucz |
| `offline` | — | bez modelu: odpowiedzi z pamięci, embeddingi hashowane (demo i testy) |

Konfiguracja lokalnego serwera ma trzy klasyczne pułapki i każda ma tu obsługę:

- **inny port niż się wydaje** — presety wpisują właściwy adres, a błąd połączenia mówi
  wprost, którego serwera brakuje („Uruchom serwer w LM Studio: Developer → Start Server");
- **nieznana nazwa modelu** — puste pole *Model czatu* oznacza „pierwszy załadowany",
  a test połączenia wypisuje identyfikatory z `GET /v1/models` i podpowiada je w formularzu;
- **wymiar embeddingu** — zapisany w bazie (`meta.embed_dim`); przycisk **Wykryj wymiar
  i przelicz** pyta model o próbny wektor, zapisuje wymiar i przebudowuje indeks.

Dodatkowo: serwery odrzucające `response_format` dostają automatyczną ponowną próbę bez
tego pola, więc ekstrakcja wiedzy działa też na modelach bez trybu JSON. Klucz API nigdy
nie wraca do UI w jawnej postaci (`***`).

## 7. Panele

| Panel | Zawartość |
|---|---|
| **Rozmowa** | czat + boczna kolumna: co przywołano z pamięci i co zapamiętano w tej turze |
| **Oś czasu** | epizody: tytuł, podsumowanie, liczba wiadomości, status |
| **Wiedza** | fakty semantyczne, ręczne dodawanie i usuwanie |
| **Zasady** | pamięć proceduralna z licznikiem użyć |
| **Pytania** | luki w wiedzy: odpowiedz / odrzuć |
| **Ustawienia** | provider, endpoint, klucz, modele, parametry pamięci, test połączenia, reindeksacja |

## 8. API

```
GET    /api/health                     status + statystyki pamięci
GET    /api/config      PUT /api/config      konfiguracja (klucz maskowany)
GET    /api/provider/status            test połączenia z modelem
POST   /api/reindex                    przeliczenie embeddingów
POST   /api/chat                       jedna tura rozmowy
GET    /api/search?q=                  wyszukiwanie w całej pamięci
GET    /api/episodes  ·  /api/episodes/{id}  ·  POST /api/episodes/{id}/close
GET    /api/facts       POST /api/facts        DELETE /api/facts/{id}
GET    /api/procedures  POST /api/procedures   DELETE /api/procedures/{id}
GET    /api/questions   POST /api/questions/{id}/answer|dismiss
```

## 9. Etapy

**Etap 1 — zrobione (ten katalog):** schemat pamięci, hybrydowe wyszukiwanie, ekstrakcja
faktów/zasad/pytań, konsolidacja epizodów, warstwa modeli (local/proxy/offline), REST API,
sześć paneli UI, powłoka Electron, 15 testów.

**Etap 2 — najbliższe kroki:**
- pamięć proceduralna wpływająca na styl odpowiedzi silniej niż przez sam prompt
  (osobna sekcja systemowa + walidacja po odpowiedzi);
- strumieniowanie odpowiedzi (SSE) zamiast czekania na całość;
- ręczna edycja faktów i zasad w panelach (dziś: dodawanie i usuwanie);
- eksport/import pamięci do JSON.

**Etap 3 — kandydaci (poza MVP):**
- przypomnienia i powiadomienia systemowe (odłożone — fragment promptu o „notification"
  był nieczytelny, wróćmy do tego);
- import notatek i plików (Markdown, PDF) jako źródło pamięci semantycznej;
- graf encji zamiast płaskiej listy faktów;
- szyfrowanie bazy (SQLCipher), jeśli pamięć ma trzymać dane wrażliwe.

## 10. Ryzyka i decyzje do podjęcia

| Ryzyko | Reakcja |
|---|---|
| Model wyciąga śmieciowe „fakty" | próg pewności, panel Wiedza do przeglądu, dedupe i `superseded` |
| Pamięć puchnie i zaśmieca prompt | konsolidacja epizodów, `recall_top_k`, licznik użyć jako sygnał do czyszczenia |
| Słabe embeddingi lokalne dla polszczyzny | FTS5 ratuje trafienia po słowach; docelowo model wielojęzyczny (np. `bge-m3`) |
| Zmiana modelu embeddingów psuje indeks | wymiar w `meta`, flaga `needs_reindex`, przycisk reindeksacji |
| Wrażliwe dane w bazie | domyślnie tryb `local`, plik w katalogu domowym; szyfrowanie w Etapie 3 |

Otwarte pytania: docelowy model lokalny do embeddingów, czy pamięć ma obejmować też
notatki z dysku, oraz czy wracamy do przypomnień/powiadomień z Etapu 3.
