/* Panele Second Brain – czysty JS, bez zależności. Cała logika siedzi w backendzie. */

const API = window.SECOND_BRAIN_API || "";
let currentEpisodeId = null;

const $ = (sel) => document.querySelector(sel);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

async function api(path, options = {}) {
  const response = await fetch(API + path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || `HTTP ${response.status}`);
  }
  return response.json();
}

/* --------------------------------------------------------------- nawigacja */
const LOADERS = {
  timeline: loadEpisodes,
  knowledge: loadFacts,
  rules: loadProcedures,
  questions: loadQuestions,
  settings: loadSettings,
};

document.querySelectorAll(".nav-item").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
    button.classList.add("active");
    $(`#panel-${button.dataset.panel}`).classList.add("active");
    LOADERS[button.dataset.panel]?.();
  });
});

/* -------------------------------------------------------------------- czat */
function addMessage(role, text) {
  const node = el("div", `msg ${role}`, text);
  $("#messages").append(node);
  node.scrollIntoView({ behavior: "smooth", block: "end" });
}

function renderChips(container, items, empty) {
  container.replaceChildren();
  if (!items.length) {
    container.append(el("p", "muted", empty));
    return;
  }
  for (const item of items) {
    const chip = el("div", `chip ${item.kind || "semantic"}`);
    chip.append(el("span", "kind", item.kind || "zapisane"));
    chip.append(document.createTextNode(item.text || item.question));
    container.append(chip);
  }
}

$("#chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("#chat-input");
  const message = input.value.trim();
  if (!message) return;

  addMessage("user", message);
  input.value = "";
  input.disabled = true;

  try {
    const body = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({ message, episode_id: currentEpisodeId }),
    });
    currentEpisodeId = body.episode_consolidated ? null : body.episode_id;
    addMessage("assistant", body.reply);
    renderChips($("#recall-list"), body.recalled, "Nic nie pasowało do tego tematu.");
    renderChips(
      $("#learned-list"),
      [
        ...body.learned.facts.map((f) => ({ kind: "semantic", text: f.text })),
        ...body.learned.procedures.map((p) => ({ kind: "procedural", text: p.text })),
        ...body.learned.questions.map((q) => ({ kind: "episodic", text: `pytanie: ${q.question}` })),
      ],
      "Nic nowego do zapamiętania."
    );
    refreshStatus();
  } catch (error) {
    addMessage("assistant", `⚠️ ${error.message}`);
  } finally {
    input.disabled = false;
    input.focus();
  }
});

$("#chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("#chat-form").requestSubmit();
  }
});

$("#btn-close-episode").addEventListener("click", async () => {
  if (!currentEpisodeId) return;
  const result = await api(`/api/episodes/${currentEpisodeId}/close`, { method: "POST" });
  addMessage("assistant", `📌 Epizod zamknięty: ${result.title}\n${result.summary}`);
  currentEpisodeId = null;
  refreshStatus();
});

/* -------------------------------------------------------------- oś czasu */
async function loadEpisodes() {
  const { episodes } = await api("/api/episodes");
  const container = $("#episodes");
  container.replaceChildren();
  for (const episode of episodes) {
    const card = el("div", "card episodic");
    const body = el("div", "body");
    body.append(el("div", "title", episode.title || "(bez tytułu)"));
    if (episode.summary) body.append(el("div", "", episode.summary));
    body.append(el("div", "meta",
      `${episode.started_at} · ${episode.message_count} wiadomości · ${episode.ended_at ? "zamknięty" : "otwarty"}`));
    card.append(body);
    container.append(card);
  }
}

/* ---------------------------------------------------------------- wiedza */
async function loadFacts() {
  const { facts } = await api("/api/facts");
  const container = $("#facts");
  container.replaceChildren();
  for (const fact of facts) {
    const card = el("div", "card semantic");
    const body = el("div", "body");
    body.append(el("div", "title", fact.text));
    body.append(el("div", "meta",
      `${fact.subject} · ${fact.predicate} · pewność ${fact.confidence} · ${fact.updated_at}`));
    card.append(body);
    const remove = el("button", "link", "usuń");
    remove.addEventListener("click", async () => {
      await api(`/api/facts/${fact.id}`, { method: "DELETE" });
      loadFacts();
      refreshStatus();
    });
    card.append(remove);
    container.append(card);
  }
}

$("#fact-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  await api("/api/facts", {
    method: "POST",
    body: JSON.stringify({ predicate: form.get("predicate"), object: form.get("object") }),
  });
  event.target.reset();
  loadFacts();
  refreshStatus();
});

/* ---------------------------------------------------------------- zasady */
async function loadProcedures() {
  const { procedures } = await api("/api/procedures");
  const container = $("#procedures");
  container.replaceChildren();
  for (const procedure of procedures) {
    const card = el("div", "card procedural");
    const body = el("div", "body");
    body.append(el("div", "title", procedure.name));
    body.append(el("div", "", procedure.text));
    if (procedure.steps?.length) body.append(el("div", "meta", procedure.steps.join(" → ")));
    body.append(el("div", "meta",
      `${procedure.kind} · użyto ${procedure.usage_count}× ${procedure.trigger ? "· gdy: " + procedure.trigger : ""}`));
    card.append(body);
    const remove = el("button", "link", "usuń");
    remove.addEventListener("click", async () => {
      await api(`/api/procedures/${procedure.id}`, { method: "DELETE" });
      loadProcedures();
      refreshStatus();
    });
    card.append(remove);
    container.append(card);
  }
}

$("#procedure-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  await api("/api/procedures", {
    method: "POST",
    body: JSON.stringify({ name: form.get("name"), text: form.get("text") }),
  });
  event.target.reset();
  loadProcedures();
  refreshStatus();
});

/* --------------------------------------------------------------- pytania */
async function loadQuestions() {
  const { questions } = await api("/api/questions");
  const container = $("#questions");
  container.replaceChildren();
  for (const question of questions) {
    const card = el("div", "card");
    const body = el("div", "body");
    body.append(el("div", "title", question.question));
    body.append(el("div", "meta",
      `${question.status} · zadane ${question.asked_count}× ${question.reason ? "· " + question.reason : ""}`));
    if (question.answer) body.append(el("div", "", `Odpowiedź: ${question.answer}`));
    card.append(body);

    if (question.status === "open" || question.status === "asked") {
      const answer = el("button", "link", "odpowiedz");
      answer.addEventListener("click", async () => {
        const text = prompt(question.question);
        if (!text) return;
        await api(`/api/questions/${question.id}/answer`, {
          method: "POST", body: JSON.stringify({ answer: text }),
        });
        loadQuestions();
        refreshStatus();
      });
      const dismiss = el("button", "link", "odrzuć");
      dismiss.addEventListener("click", async () => {
        await api(`/api/questions/${question.id}/dismiss`, { method: "POST" });
        loadQuestions();
        refreshStatus();
      });
      card.append(answer, dismiss);
    }
    container.append(card);
  }
}

/* ------------------------------------------------------------ ustawienia */
async function loadSettings() {
  const config = await api("/api/config");
  const form = $("#settings-form");
  for (const [key, value] of Object.entries(config)) {
    const field = form.elements[key];
    if (!field) continue;
    if (field.type === "checkbox") field.checked = Boolean(value);
    else field.value = value;
  }
  $("#settings-info").textContent = `Baza: ${config.db_path}`;
}

$("#settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const updates = {};
  for (const field of form.elements) {
    if (!field.name) continue;
    if (field.type === "checkbox") updates[field.name] = field.checked;
    else if (field.value !== "") updates[field.name] = field.value;
  }
  await api("/api/config", { method: "PUT", body: JSON.stringify(updates) });
  $("#settings-info").textContent = "Zapisano.";
  loadSettings();
  refreshStatus();
});

$("#btn-test").addEventListener("click", async () => {
  $("#settings-info").textContent = "Sprawdzam połączenie…";
  const status = await api("/api/provider/status");
  $("#settings-info").textContent = `${status.ok ? "✅" : "❌"} ${status.provider}: ${status.detail}`;

  // wykryte modele podpowiadamy w polach "Model czatu" i "Model embeddingów"
  const datalist = $("#model-list");
  datalist.replaceChildren();
  for (const id of status.models || []) {
    const option = document.createElement("option");
    option.value = id;
    datalist.append(option);
  }
  if (status.models?.length) {
    $("#settings-info").textContent += ` — ${status.models.join(", ")}`;
  }
});

$("#btn-detect-dim").addEventListener("click", async () => {
  $("#settings-info").textContent = "Pytam model o wymiar wektora…";
  try {
    const result = await api("/api/embed-dim/detect", { method: "POST" });
    $("#settings-info").textContent = result.changed
      ? `Wymiar embeddingu: ${result.embed_dim}. Przeliczono ${result.reindexed} wpisów.`
      : `Wymiar embeddingu już poprawny (${result.embed_dim}).`;
    loadSettings();
  } catch (error) {
    $("#settings-info").textContent = `❌ ${error.message}`;
  }
});

$("#btn-reindex").addEventListener("click", async () => {
  $("#settings-info").textContent = "Przeliczam embeddingi…";
  const result = await api("/api/reindex", { method: "POST" });
  $("#settings-info").textContent = `Przeliczono ${result.reindexed} wpisów.`;
});

/* ---------------------------------------------------------------- status */
async function refreshStatus() {
  try {
    const health = await api("/api/health");
    const { stats } = health;
    $("#badge-episodes").textContent = stats.episodes;
    $("#badge-facts").textContent = stats.facts;
    $("#badge-procedures").textContent = stats.procedures;
    $("#badge-questions").textContent = stats.open_questions;
    $("#status").className = "status";
    $("#status").textContent = `${health.provider} · ${health.chat_model}` +
      (health.needs_reindex ? " · wymaga reindeksacji" : "");
  } catch (error) {
    $("#status").className = "status error";
    $("#status").textContent = `backend niedostępny: ${error.message}`;
  }
}

refreshStatus();
setInterval(refreshStatus, 30000);
$("#chat-input").focus();
