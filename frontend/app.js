const API_BASE_URL = "https://api-crawler.kruxios.com";

const I18N = {
  pt: {
    subtitle: "Auditoria de assets, vídeos do YouTube e palavras-chave em lote",
    modeLabel: "Tipo de busca",
    modes: {
      Asset: "1 - Asset (arquivo)",
      YouTube: "2 - Vídeo do YouTube",
      Keyword: "3 - Palavra-chave",
    },
    queryLabels: {
      Asset: "Nome do arquivo (ex.: itau.png)",
      YouTube: "ID ou URL do vídeo",
      Keyword: "Palavra ou expressão",
    },
    queryPlaceholders: {
      Asset: "itau.png",
      YouTube: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
      Keyword: "cartão de crédito",
    },
    chromeLabel: "Buscar em menus, cabeçalhos, rodapés",
    urlsLabel: "URLs (uma por linha ou separadas por espaço)",
    submit: "Iniciar busca",
    running: "Analisando páginas ({done}/{total})...",
    starting: "Iniciando análise...",
    done: "Busca concluída.",
    resultsTitle: "Resultados",
    exportTxt: "Gerar .txt",
    exportJson: "Gerar .json",
    errorPrefix: "Erro: ",
  },
  en: {
    subtitle: "Batch audit for assets, YouTube videos, and keywords",
    modeLabel: "Search type",
    modes: {
      Asset: "1 - Asset (file)",
      YouTube: "2 - YouTube video",
      Keyword: "3 - Keyword",
    },
    queryLabels: {
      Asset: "File name (e.g. itau.png)",
      YouTube: "Video ID or URL",
      Keyword: "Word or phrase",
    },
    queryPlaceholders: {
      Asset: "itau.png",
      YouTube: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
      Keyword: "credit card",
    },
    chromeLabel: "Search in menus, headers, footers",
    urlsLabel: "URLs (one per line or separated by spaces)",
    submit: "Start search",
    running: "Analyzing pages ({done}/{total})...",
    starting: "Starting analysis...",
    done: "Search completed.",
    resultsTitle: "Results",
    exportTxt: "Generate .txt",
    exportJson: "Generate .json",
    errorPrefix: "Error: ",
  },
};

let currentLang = "pt";
let lastJobData = null;

const el = {
  langBtns: document.querySelectorAll(".lang-btn"),
  subtitle: document.getElementById("app-subtitle"),
  labelMode: document.getElementById("label-mode"),
  mode: document.getElementById("mode"),
  labelQuery: document.getElementById("label-query"),
  query: document.getElementById("query"),
  chromeWrapper: document.getElementById("chrome-wrapper"),
  includeChrome: document.getElementById("include-chrome"),
  labelChrome: document.getElementById("label-chrome"),
  labelUrls: document.getElementById("label-urls"),
  urls: document.getElementById("urls"),
  form: document.getElementById("scan-form"),
  submitBtn: document.getElementById("submit-btn"),
  statusText: document.getElementById("status-text"),
  resultsSection: document.getElementById("results-section"),
  resultsTitle: document.getElementById("results-title"),
  summaryGrid: document.getElementById("summary-grid"),
  outputLines: document.getElementById("output-lines"),
  exportTxtBtn: document.getElementById("export-txt-btn"),
  exportJsonBtn: document.getElementById("export-json-btn"),
};

function updateLanguageUI() {
  const t = I18N[currentLang];
  const selectedMode = el.mode.value;

  document.documentElement.lang = currentLang === "pt" ? "pt-BR" : "en";
  el.subtitle.textContent = t.subtitle;
  el.labelMode.textContent = t.modeLabel;

  Array.from(el.mode.options).forEach((opt) => {
    opt.textContent = t.modes[opt.value];
  });

  el.labelQuery.textContent = t.queryLabels[selectedMode];
  el.query.placeholder = t.queryPlaceholders[selectedMode];
  el.labelChrome.textContent = t.chromeLabel;
  el.labelUrls.textContent = t.urlsLabel;
  el.submitBtn.textContent = t.submit;
  el.resultsTitle.textContent = t.resultsTitle;
  el.exportTxtBtn.textContent = t.exportTxt;
  el.exportJsonBtn.textContent = t.exportJson;

  el.chromeWrapper.classList.toggle("hidden", selectedMode !== "Keyword");
}

el.langBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    currentLang = btn.dataset.lang;
    el.langBtns.forEach((b) => b.classList.toggle("active", b === btn));
    updateLanguageUI();
  });
});

el.mode.addEventListener("change", updateLanguageUI);

function renderSummary(summary) {
  if (!summary) {
    el.summaryGrid.innerHTML = "";
    return;
  }

  const items = [
    { label: summary.labels.total, value: summary.total },
    { label: summary.labels.found, value: summary.found },
    { label: summary.labels.absent, value: summary.absent },
    { label: summary.labels.redirected, value: summary.redirected },
    { label: summary.labels.not_found, value: summary.not_found },
    { label: summary.labels.errors, value: summary.errors },
  ];

  el.summaryGrid.innerHTML = items
    .map(
      (item) => `
        <div class="stat-card">
          <span class="stat-label">${item.label}</span>
          <span class="stat-value">${item.value}</span>
        </div>
      `
    )
    .join("");
}

async function pollJob(jobId) {
  const t = I18N[currentLang];

  while (true) {
    const res = await fetch(`${API_BASE_URL}/api/jobs/${jobId}`);
    const data = await res.json();

    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }

    if (data.status === "failed") {
      throw new Error(data.error || "Job failed");
    }

    if (data.status === "completed") {
      return data;
    }

    el.statusText.textContent = t.running
      .replace("{done}", data.completed_urls ?? 0)
      .replace("{total}", data.total_urls ?? 0);

    await new Promise((resolve) => setTimeout(resolve, 1500));
  }
}

el.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const t = I18N[currentLang];

  el.submitBtn.disabled = true;
  el.statusText.textContent = t.starting;
  el.resultsSection.classList.add("hidden");
  lastJobData = null;

  try {
    const payload = {
      language: currentLang,
      mode: el.mode.value,
      query: el.query.value.trim(),
      include_chrome: el.mode.value === "Keyword" ? el.includeChrome.checked : true,
      urls: el.urls.value,
    };

    const createRes = await fetch(`${API_BASE_URL}/api/scan`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    const created = await createRes.json();
    if (!createRes.ok) {
      const detail = Array.isArray(created.detail)
        ? created.detail.map((d) => d.msg).join("; ")
        : created.detail;
      throw new Error(detail || `HTTP ${createRes.status}`);
    }

    const finished = await pollJob(created.job_id);
    lastJobData = finished;

    renderSummary(finished.summary);
    el.outputLines.textContent = (finished.lines || []).join("\n");
    el.resultsSection.classList.remove("hidden");
    el.statusText.textContent = t.done;
  } catch (err) {
    el.statusText.textContent = `${t.errorPrefix}${err.message}`;
  } finally {
    el.submitBtn.disabled = false;
  }
});

async function downloadExport(format) {
  if (!lastJobData) return;

  const res = await fetch(`${API_BASE_URL}/api/export?download=true`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      format,
      job_id: lastJobData.job_id,
      language: lastJobData.language,
      mode: lastJobData.mode,
      query: lastJobData.query,
      include_chrome: lastJobData.include_chrome,
      lines: lastJobData.lines,
      records: lastJobData.records,
    }),
  });

  if (!res.ok) return;

  const blob = await res.blob();
  const disposition = res.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="([^"]+)"/);
  const filename = match ? match[1] : `resultados.${format}`;

  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

el.exportTxtBtn.addEventListener("click", () => downloadExport("txt"));
el.exportJsonBtn.addEventListener("click", () => downloadExport("json"));

updateLanguageUI();
