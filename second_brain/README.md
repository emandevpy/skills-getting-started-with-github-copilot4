# Second Brain 🧠

Osobisty asystent z pamięcią **epizodyczną**, **semantyczną** i **proceduralną**.
Pamięta rozmowy, przypomina je na żądanie i sam dopytuje, gdy czegoś nie wie.
Działa na modelach lokalnych i na dużych modelach przez llmproxy.

Pełny opis architektury i decyzji: [PLAN.md](PLAN.md).

## Szybki start

```bash
# 1. środowisko (z katalogu głównego repozytorium)
python3 -m venv .venv
.venv/bin/pip install -r second_brain/requirements.txt

# 2. backend + panele w przeglądarce
cd second_brain
../.venv/bin/python -m backend.app     # http://127.0.0.1:8765

# 3. (opcjonalnie) okno desktopowe
cd desktop && npm install && npm start
```

Bez żadnej konfiguracji aplikacja startuje w trybie `offline`: pamięć działa w pełni,
odpowiedzi są budowane z przywołanych wspomnień. Model podłączasz w panelu **Ustawienia**.

## Podłączenie modelu

| Tryb | Endpoint | Uwagi |
|---|---|---|
| `lmstudio` | `http://127.0.0.1:1234/v1` | LM Studio — włącz serwer: zakładka **Developer → Start Server** |
| `local` | `http://127.0.0.1:11434/v1` | Ollama: `ollama pull llama3.1 && ollama pull nomic-embed-text` |
| `proxy` | `http://127.0.0.1:4000/v1` | llmproxy / LiteLLM / OpenRouter + klucz API |

**LM Studio krok po kroku:** załaduj model czatu i model embeddingów (np.
`text-embedding-nomic-embed-text-v1.5`), włącz serwer, w panelu **Ustawienia** wybierz
providera `LM Studio` i zapisz. Potem **Testuj połączenie** — wypisze nazwy załadowanych
modeli i podpowie je w polach. Na koniec **Wykryj wymiar i przelicz**.

Pole *Model czatu* możesz zostawić puste — aplikacja weźmie pierwszy załadowany model.

Wymiar wektora różni się między modelami embeddingów (768 dla `nomic-embed-text`, 1536 dla
`text-embedding-3-small`), a baza musi go znać. Zamiast szukać go w dokumentacji, kliknij
**Wykryj wymiar i przelicz** — aplikacja zapyta model o próbny wektor, zapisze wymiar
i przebuduje indeks.

Konfigurację można też podać zmiennymi środowiskowymi, np.:

```bash
export SECOND_BRAIN_PROVIDER=proxy
export SECOND_BRAIN_BASE_URL=http://127.0.0.1:4000/v1
export SECOND_BRAIN_API_KEY=sk-...
export SECOND_BRAIN_CHAT_MODEL=gpt-4o-mini
export SECOND_BRAIN_EMBED_MODEL=text-embedding-3-small
export SECOND_BRAIN_EMBED_DIM=1536
```

Dane trzymane są w `~/.second-brain/` (`memory.db` + `config.json`); katalog zmienisz
przez `SECOND_BRAIN_HOME`, samą bazę przez `SECOND_BRAIN_DB`.

## Testy

```bash
.venv/bin/python -m pytest second_brain/tests -q
```

Testy działają w trybie `offline` — nie wymagają żadnego modelu ani sieci.

## Struktura

```
second_brain/
├── PLAN.md              plan i architektura
├── backend/
│   ├── app.py           REST API (FastAPI)
│   ├── assistant.py     pętla jednej tury rozmowy
│   ├── config.py        konfiguracja (plik + env)
│   ├── db.py            SQLite + sqlite-vec
│   ├── llm.py           local | proxy | offline
│   ├── schema.sql       schemat trzech rodzajów pamięci
│   └── memory/
│       ├── store.py     zapis i indeksowanie
│       ├── retrieval.py wyszukiwanie hybrydowe (wektory + FTS5)
│       └── extract.py   rozmowa → fakty, zasady, pytania
├── ui/                  panele (HTML/CSS/JS, bez zależności)
├── desktop/             powłoka Electron
└── tests/
```
