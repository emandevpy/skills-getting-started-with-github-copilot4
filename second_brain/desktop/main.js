/*
 * Powłoka desktopowa: uruchamia lokalny backend (Python) i pokazuje panele.
 * Okno ładuje wyłącznie http://127.0.0.1:<port> – nic nie wychodzi na zewnątrz
 * poza wywołaniami modelu, które robi backend.
 */

const { app, BrowserWindow, shell } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");
const fs = require("node:fs");

const HOST = process.env.SECOND_BRAIN_HOST || "127.0.0.1";
const PORT = Number(process.env.SECOND_BRAIN_PORT || 8765);
const BASE_URL = `http://${HOST}:${PORT}`;
const PROJECT_ROOT = path.join(__dirname, "..");

let backend = null;
let mainWindow = null;

function resolvePython() {
  if (process.env.SECOND_BRAIN_PYTHON) return process.env.SECOND_BRAIN_PYTHON;
  const venv = process.platform === "win32"
    ? path.join(PROJECT_ROOT, "..", ".venv", "Scripts", "python.exe")
    : path.join(PROJECT_ROOT, "..", ".venv", "bin", "python");
  return fs.existsSync(venv) ? venv : (process.platform === "win32" ? "python" : "python3");
}

function startBackend() {
  // SECOND_BRAIN_EXTERNAL_BACKEND=1 -> backend odpalony ręcznie (tryb dev)
  if (process.env.SECOND_BRAIN_EXTERNAL_BACKEND === "1") return;

  backend = spawn(resolvePython(), ["-m", "backend.app"], {
    cwd: PROJECT_ROOT,
    env: { ...process.env, SECOND_BRAIN_HOST: HOST, SECOND_BRAIN_PORT: String(PORT) },
    stdio: ["ignore", "pipe", "pipe"],
  });
  backend.stdout.on("data", (data) => process.stdout.write(`[backend] ${data}`));
  backend.stderr.on("data", (data) => process.stderr.write(`[backend] ${data}`));
  backend.on("exit", (code) => console.log(`[backend] zakończony (kod ${code})`));
}

async function waitForBackend(timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(`${BASE_URL}/api/health`);
      if (response.ok) return true;
    } catch {
      /* backend jeszcze wstaje */
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  return false;
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1180,
    height: 780,
    minWidth: 900,
    title: "Second Brain",
    backgroundColor: "#0f1115",
    webPreferences: { contextIsolation: true, nodeIntegration: false },
  });

  // linki zewnętrzne otwieramy w przeglądarce, nie w oknie aplikacji
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });

  mainWindow.loadURL(BASE_URL);
  mainWindow.on("closed", () => { mainWindow = null; });
}

app.whenReady().then(async () => {
  startBackend();
  const ready = await waitForBackend();
  if (!ready) {
    console.error(`Backend nie odpowiedział na ${BASE_URL}/api/health`);
  }
  createWindow();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

function stopBackend() {
  if (backend && !backend.killed) {
    backend.kill();
    backend = null;
  }
}

app.on("window-all-closed", () => {
  stopBackend();
  if (process.platform !== "darwin") app.quit();
});
app.on("before-quit", stopBackend);
process.on("exit", stopBackend);
