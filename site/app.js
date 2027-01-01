(function () {
  "use strict";

  const DATA_URL = "./data.json";
  const PAGE_SIZE = 50;
  const SEARCH_DEBOUNCE_MS = 150;
  const NULL_UF_VALUE = "__NULL__";

  const STATUS_ORDER = ["active", "updated", "removed"];
  const STATUS_LABELS = Object.freeze({
    active: "Ativo",
    updated: "Atualizado",
    removed: "Removido",
  });

  const DEFAULT_MODALIDADES = [
    "PREGAO_ELETRONICO",
    "CONCORRENCIA",
    "DISPENSA",
    "INEXIGIBILIDADE",
  ];

  const MODALIDADE_LABELS = Object.freeze({
    PREGAO_ELETRONICO: "Pregão Eletrônico",
    CONCORRENCIA: "Concorrência",
    DISPENSA: "Dispensa",
    INEXIGIBILIDADE: "Inexigibilidade",
  });

  const CSV_HEADERS = [
    "Chave PNCP",
    "Status",
    "UF",
    "Modalidade",
    "Órgão",
    "Objeto",
    "Valor Estimado (BRL)",
    "Situação",
    "Data Publicação",
    "Data Encerramento",
    "Link Oficial",
    "Atualizado Em",
  ];

  const state = {
    loaded: false,
    allRecords: [],
    filteredRecords: [],
    currentPage: 1,
    debounceTimer: null,
  };

  const els = {
    lastUpdatedBadge: document.getElementById("last-updated-badge"),
    partialRunBanner: document.getElementById("partial-run-banner"),
    countTotal: document.getElementById("count-total"),
    countActive: document.getElementById("count-active"),
    countUpdated: document.getElementById("count-updated"),
    countRemoved: document.getElementById("count-removed"),
    filtersForm: document.getElementById("filters-form"),
    filterKeyword: document.getElementById("filter-keyword"),
    filterUf: document.getElementById("filter-uf"),
    filterModalidade: document.getElementById("filter-modalidade"),
    filterStatus: document.getElementById("filter-status"),
    resultsMeta: document.getElementById("results-meta"),
    btnClear: document.getElementById("btn-clear"),
    btnExportCsv: document.getElementById("btn-export-csv"),
    stateMessage: document.getElementById("state-message"),
    tableWrapper: document.getElementById("table-wrapper"),
    tbody: document.getElementById("editais-tbody"),
    pagination: document.getElementById("pagination"),
    btnPrev: document.getElementById("btn-prev"),
    btnNext: document.getElementById("btn-next"),
    paginationInfo: document.getElementById("pagination-info"),
  };

  const brDateTimeFormatter = new Intl.DateTimeFormat("pt-BR", {
    timeZone: "America/Sao_Paulo",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

  const brCurrencyFormatter = new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
  });

  const brIntegerFormatter = new Intl.NumberFormat("pt-BR");

  function normalizeText(value) {
    return String(value == null ? "" : value)
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .trim();
  }

  function isSafeHttpUrl(raw) {
    if (typeof raw !== "string") {
      return null;
    }
    const trimmed = raw.trim();
    if (!trimmed) {
      return null;
    }
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
      return null;
    } catch (_) {
      return null;
    }
  }

  function formatBrasiliaDateTime(isoString) {
    if (typeof isoString !== "string" || !isoString.trim()) {
      return "Indisponível";
    }
    const date = new Date(isoString);
    if (Number.isNaN(date.getTime())) {
      return "Indisponível";
    }
    return brDateTimeFormatter.format(date).replace(",", "") + " (Horário de Brasília)";
  }

  function formatDateBr(dateStr) {
    if (typeof dateStr !== "string" || !dateStr.trim()) {
      return "";
    }
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(dateStr.trim());
    if (match) {
      return match[3] + "/" + match[2] + "/" + match[1];
    }
    return dateStr.trim();
  }

  function getNumericValue(record) {
    if (typeof record.valor_estimado === "number" && Number.isFinite(record.valor_estimado)) {
      return record.valor_estimado;
    }
    if (
      typeof record.valor_estimado_cents === "number" &&
      Number.isFinite(record.valor_estimado_cents)
    ) {
      return record.valor_estimado_cents / 100;
    }
    return null;
  }

  function formatCurrency(record) {
    const numeric = getNumericValue(record);
    if (numeric === null) {
      return "Não informado";
    }
    return brCurrencyFormatter.format(numeric);
  }

  function formatCurrencyCsv(record) {
    const numeric = getNumericValue(record);
    if (numeric === null) {
      return "";
    }
    return numeric.toFixed(2).replace(".", ",");
  }

  function formatModalidade(code) {
    if (typeof code !== "string" || !code.trim()) {
      return "Não informada";
    }
    const key = code.trim();
    if (Object.prototype.hasOwnProperty.call(MODALIDADE_LABELS, key)) {
      return MODALIDADE_LABELS[key];
    }
    return key.replace(/_/g, " ");
  }

  function getStatusKey(record) {
    const raw = typeof record.status === "string" ? record.status.trim().toLowerCase() : "";
    if (Object.prototype.hasOwnProperty.call(STATUS_LABELS, raw)) {
      return raw;
    }
    return "active";
  }

  function sanitizeCsvCell(value) {
    let text = value == null ? "" : String(value);
    if (/^[\t\r\n]|^\s*[=+\-@]/.test(text)) {
      text = "'" + text;
    }
    if (/[;"\r\n]/.test(text)) {
      text = '"' + text.replace(/"/g, '""') + '"';
    }
    return text;
  }

  function buildCsvContent(records) {
    const lines = [CSV_HEADERS.map(sanitizeCsvCell).join(";")];
    for (let i = 0; i < records.length; i += 1) {
      const rec = records[i];
      const statusKey = getStatusKey(rec);
      const safeUrl = isSafeHttpUrl(rec.link_oficial);
      const row = [
        rec.natural_key || "",
        STATUS_LABELS[statusKey] || statusKey,
        rec.uf || "",
        formatModalidade(rec.modalidade),
        rec.orgao || "",
        rec.objeto || "",
        formatCurrencyCsv(rec),
        rec.situacao || "",
        rec.data_publicacao || "",
        rec.data_encerramento || "",
        safeUrl || "",
        rec.updated_at || "",
      ];
      lines.push(row.map(sanitizeCsvCell).join(";"));
    }
    return "\uFEFF" + lines.join("\r\n");
  }

  function getTodayBrasiliaIsoDate() {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "America/Sao_Paulo",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(new Date());
    const map = {};
    for (let i = 0; i < parts.length; i += 1) {
      map[parts[i].type] = parts[i].value;
    }
    return map.year + "-" + map.month + "-" + map.day;
  }

  function downloadFilteredCsv() {
    if (!state.loaded || state.filteredRecords.length === 0) {
      return;
    }
    const csv = buildCsvContent(state.filteredRecords);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "editais-pncp-" + getTodayBrasiliaIsoDate() + ".csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1000);
  }

  function setSelectOptions(selectEl, options) {
    const currentValue = selectEl.value;
    selectEl.textContent = "";
    for (let i = 0; i < options.length; i += 1) {
      const opt = document.createElement("option");
      opt.value = options[i].value;
      opt.textContent = options[i].label;
      selectEl.appendChild(opt);
    }
    const stillExists = options.some(function (o) {
      return o.value === currentValue;
    });
    selectEl.value = stillExists ? currentValue : "";
  }

  function populateFacets(data) {
    const records = data.records;
    const facets = data.facets && typeof data.facets === "object" ? data.facets : {};

    const ufSet = new Set();
    let hasNullUf = false;
    if (Array.isArray(facets.ufs)) {
      for (let i = 0; i < facets.ufs.length; i += 1) {
        const uf = facets.ufs[i];
        if (typeof uf === "string" && uf.trim()) {
          ufSet.add(uf.trim().toUpperCase());
        }
      }
    }
    for (let i = 0; i < records.length; i += 1) {
      const uf = records[i].uf;
      if (typeof uf === "string" && uf.trim()) {
        ufSet.add(uf.trim().toUpperCase());
      } else {
        hasNullUf = true;
      }
    }

    const ufOptions = [{ value: "", label: "Todas" }];
    Array.from(ufSet)
      .sort()
      .forEach(function (uf) {
        ufOptions.push({ value: uf, label: uf });
      });
    if (hasNullUf) {
      ufOptions.push({ value: NULL_UF_VALUE, label: "Não informada" });
    }
    setSelectOptions(els.filterUf, ufOptions);

    const modalidadeSet = new Set(DEFAULT_MODALIDADES);
    if (Array.isArray(facets.modalidades)) {
      for (let i = 0; i < facets.modalidades.length; i += 1) {
        const mod = facets.modalidades[i];
        if (typeof mod === "string" && mod.trim()) {
          modalidadeSet.add(mod.trim());
        }
      }
    }
    for (let i = 0; i < records.length; i += 1) {
      const mod = records[i].modalidade;
      if (typeof mod === "string" && mod.trim()) {
        modalidadeSet.add(mod.trim());
      }
    }

    const modalidadeOptions = [{ value: "", label: "Todas" }];
    Array.from(modalidadeSet).forEach(function (mod) {
      modalidadeOptions.push({ value: mod, label: formatModalidade(mod) });
    });
    setSelectOptions(els.filterModalidade, modalidadeOptions);

    const statusOptions = [{ value: "", label: "Todos" }];
    STATUS_ORDER.forEach(function (statusKey) {
      statusOptions.push({ value: statusKey, label: STATUS_LABELS[statusKey] });
    });
    setSelectOptions(els.filterStatus, statusOptions);
  }

  function showStateMessage(text, isError) {
    els.stateMessage.textContent = text;
    els.stateMessage.classList.toggle("state-card--error", Boolean(isError));
    els.stateMessage.hidden = false;
    els.tableWrapper.hidden = true;
    els.pagination.hidden = true;
  }

  function updateSummary(records) {
    let active = 0;
    let updated = 0;
    let removed = 0;
    for (let i = 0; i < records.length; i += 1) {
      const status = getStatusKey(records[i]);
      if (status === "removed") {
        removed += 1;
      } else if (status === "updated") {
        updated += 1;
      } else {
        active += 1;
      }
    }
    els.countTotal.textContent = brIntegerFormatter.format(records.length);
    els.countActive.textContent = brIntegerFormatter.format(active);
    els.countUpdated.textContent = brIntegerFormatter.format(updated);
    els.countRemoved.textContent = brIntegerFormatter.format(removed);
  }

  function createCell(label, className) {
    const td = document.createElement("td");
    td.setAttribute("data-label", label);
    if (className) {
      td.className = className;
    }
    return td;
  }

  function renderTablePage() {
    const total = state.filteredRecords.length;
    if (state.allRecords.length === 0) {
      els.resultsMeta.textContent = "0 editais na base atual.";
      els.btnExportCsv.disabled = true;
      showStateMessage(
        "Nenhum edital disponível na base atual. Aguarde a próxima coleta automatizada.",
        false
      );
      return;
    }

    if (total === 0) {
      els.resultsMeta.textContent =
        "0 de " + brIntegerFormatter.format(state.allRecords.length) + " editais correspondem aos filtros.";
      els.btnExportCsv.disabled = true;
      showStateMessage(
        "Nenhum edital encontrado para os filtros aplicados. Tente ajustar ou limpar os filtros.",
        false
      );
      return;
    }

    const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (state.currentPage > totalPages) {
      state.currentPage = totalPages;
    }
    const start = (state.currentPage - 1) * PAGE_SIZE;
    const end = Math.min(start + PAGE_SIZE, total);
    const slice = state.filteredRecords.slice(start, end);

    const fragment = document.createDocumentFragment();
    for (let i = 0; i < slice.length; i += 1) {
      const rec = slice[i];
      const tr = document.createElement("tr");

      // UF
      const tdUf = createCell("UF", "col-uf");
      if (typeof rec.uf === "string" && rec.uf.trim()) {
        const ufSpan = document.createElement("span");
        ufSpan.className = "uf-pill";
        ufSpan.textContent = rec.uf.trim().toUpperCase();
        tdUf.appendChild(ufSpan);
      } else {
        const naSpan = document.createElement("span");
        naSpan.className = "muted-text";
        naSpan.textContent = "—";
        tdUf.appendChild(naSpan);
      }
      tr.appendChild(tdUf);

      // Modalidade
      const tdMod = createCell("Modalidade", "col-modalidade");
      const modText = document.createElement("div");
      modText.className = "cell-primary";
      modText.textContent = formatModalidade(rec.modalidade);
      tdMod.appendChild(modText);
      if (rec.situacao) {
        const sitText = document.createElement("div");
        sitText.className = "cell-secondary";
        sitText.textContent = String(rec.situacao);
        tdMod.appendChild(sitText);
      }
      tr.appendChild(tdMod);

      // Órgão
      const tdOrgao = createCell("Órgão", "col-orgao");
      const orgaoText = document.createElement("div");
      orgaoText.className = "cell-primary";
      orgaoText.textContent = rec.orgao ? String(rec.orgao) : "Não informado";
      tdOrgao.appendChild(orgaoText);
      if (rec.natural_key) {
        const keyText = document.createElement("div");
        keyText.className = "cell-secondary";
        keyText.textContent = String(rec.natural_key);
        tdOrgao.appendChild(keyText);
      }
      tr.appendChild(tdOrgao);

      // Objeto
      const tdObj = createCell("Objeto", "col-objeto");
      const objText = document.createElement("div");
      objText.className = "cell-primary";
      objText.textContent = rec.objeto ? String(rec.objeto) : "Sem descrição";
      tdObj.appendChild(objText);

      const datesParts = [];
      const pub = formatDateBr(rec.data_publicacao);
      const enc = formatDateBr(rec.data_encerramento);
      if (pub) {
        datesParts.push("Pub.: " + pub);
      }
      if (enc) {
        datesParts.push("Enc.: " + enc);
      }
      if (datesParts.length > 0) {
        const datesText = document.createElement("div");
        datesText.className = "cell-secondary";
        datesText.textContent = datesParts.join(" • ");
        tdObj.appendChild(datesText);
      }
      tr.appendChild(tdObj);

      // Valor
      const tdValor = createCell("Valor", "col-valor");
      tdValor.textContent = formatCurrency(rec);
      tr.appendChild(tdValor);

      // Status
      const tdStatus = createCell("Status", "col-status");
      const statusKey = getStatusKey(rec);
      const statusBadge = document.createElement("span");
      statusBadge.className = "status-badge status-badge--" + statusKey;
      statusBadge.textContent = STATUS_LABELS[statusKey] || statusKey;
      tdStatus.appendChild(statusBadge);
      tr.appendChild(tdStatus);

      // Link oficial
      const tdLink = createCell("Link oficial", "col-link");
      const safeHref = isSafeHttpUrl(rec.link_oficial);
      if (safeHref) {
        const anchor = document.createElement("a");
        anchor.href = safeHref;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        anchor.className = "official-link";
        anchor.textContent = "Abrir no PNCP";
        tdLink.appendChild(anchor);
      } else {
        const noLink = document.createElement("span");
        noLink.className = "muted-text";
        noLink.textContent = "Indisponível";
        tdLink.appendChild(noLink);
      }
      tr.appendChild(tdLink);

      fragment.appendChild(tr);
    }

    els.tbody.textContent = "";
    els.tbody.appendChild(fragment);
    els.stateMessage.hidden = true;
    els.tableWrapper.hidden = false;
    els.btnExportCsv.disabled = false;

    const totalFormatted = brIntegerFormatter.format(total);
    const allFormatted = brIntegerFormatter.format(state.allRecords.length);
    const rangeText =
      "Exibindo " +
      brIntegerFormatter.format(start + 1) +
      "–" +
      brIntegerFormatter.format(end) +
      " de " +
      totalFormatted +
      " editais";
    els.resultsMeta.textContent =
      total < state.allRecords.length
        ? rangeText + " (total na base: " + allFormatted + ")"
        : rangeText;

    if (totalPages > 1) {
      els.pagination.hidden = false;
      els.paginationInfo.textContent = "Página " + state.currentPage + " de " + totalPages;
      els.btnPrev.disabled = state.currentPage <= 1;
      els.btnNext.disabled = state.currentPage >= totalPages;
    } else {
      els.pagination.hidden = true;
    }
  }

  function applyFilters() {
    if (!state.loaded) {
      return;
    }

    const keyword = normalizeText(els.filterKeyword.value);
    const selectedUf = els.filterUf.value;
    const selectedModalidade = els.filterModalidade.value;
    const selectedStatus = els.filterStatus.value;

    const filtered = state.allRecords.filter(function (rec) {
      if (selectedUf) {
        const recUf = typeof rec.uf === "string" && rec.uf.trim() ? rec.uf.trim().toUpperCase() : "";
        if (selectedUf === NULL_UF_VALUE) {
          if (recUf !== "") {
            return false;
          }
        } else if (recUf !== selectedUf) {
          return false;
        }
      }

      if (selectedModalidade) {
        const recMod = typeof rec.modalidade === "string" ? rec.modalidade.trim() : "";
        if (recMod !== selectedModalidade) {
          return false;
        }
      }

      if (selectedStatus && getStatusKey(rec) !== selectedStatus) {
        return false;
      }

      if (keyword) {
        const searchIndex = rec._searchIndex || "";
        if (searchIndex.indexOf(keyword) === -1) {
          return false;
        }
      }

      return true;
    });

    state.filteredRecords = filtered;
    state.currentPage = 1;
    updateSummary(filtered);
    renderTablePage();
  }

  function clearFilters() {
    els.filterKeyword.value = "";
    els.filterUf.value = "";
    els.filterModalidade.value = "";
    els.filterStatus.value = "";
    applyFilters();
  }

  function prepareRecords(rawRecords) {
    const normalized = [];
    for (let i = 0; i < rawRecords.length; i += 1) {
      const item = rawRecords[i];
      if (!item || typeof item !== "object") {
        continue;
      }
      const copy = Object.assign({}, item);
      copy._searchIndex = normalizeText(
        [copy.objeto, copy.orgao, copy.natural_key, copy.situacao].join(" ")
      );
      normalized.push(copy);
    }
    return normalized;
  }

  async function loadData() {
    try {
      const response = await fetch(DATA_URL, { cache: "no-store" });
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
      const data = await response.json();
      if (!data || typeof data !== "object" || !Array.isArray(data.records)) {
        throw new Error("Formato inválido de data.json");
      }

      state.allRecords = prepareRecords(data.records);
      state.loaded = true;

      const updatedIso = data.last_updated_at || data.generated_at || "";
      els.lastUpdatedBadge.textContent =
        "Última atualização: " + formatBrasiliaDateTime(updatedIso);

      const gateClosed =
        data.last_run &&
        typeof data.last_run === "object" &&
        data.last_run.removal_gate_ok === false;
      els.partialRunBanner.hidden = !gateClosed;

      populateFacets(data);
      applyFilters();
    } catch (_) {
      state.loaded = false;
      els.lastUpdatedBadge.textContent = "Última atualização: indisponível";
      els.resultsMeta.textContent = "Não foi possível carregar os dados.";
      els.btnExportCsv.disabled = true;
      showStateMessage(
        "Erro ao carregar os editais (data.json). Tente recarregar a página mais tarde.",
        true
      );
    }
  }

  function bindEvents() {
    els.filtersForm.addEventListener("submit", function (event) {
      event.preventDefault();
      applyFilters();
    });

    els.filterKeyword.addEventListener("input", function () {
      if (state.debounceTimer !== null) {
        window.clearTimeout(state.debounceTimer);
      }
      state.debounceTimer = window.setTimeout(function () {
        state.debounceTimer = null;
        applyFilters();
      }, SEARCH_DEBOUNCE_MS);
    });

    els.filterUf.addEventListener("change", applyFilters);
    els.filterModalidade.addEventListener("change", applyFilters);
    els.filterStatus.addEventListener("change", applyFilters);

    els.btnClear.addEventListener("click", clearFilters);
    els.btnExportCsv.addEventListener("click", downloadFilteredCsv);

    els.btnPrev.addEventListener("click", function () {
      if (state.currentPage > 1) {
        state.currentPage -= 1;
        renderTablePage();
      }
    });

    els.btnNext.addEventListener("click", function () {
      const totalPages = Math.max(1, Math.ceil(state.filteredRecords.length / PAGE_SIZE));
      if (state.currentPage < totalPages) {
        state.currentPage += 1;
        renderTablePage();
      }
    });
  }

  bindEvents();
  loadData();
})();
