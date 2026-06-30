/* QuotePlan chatbot — BOM catalog item → projects table. */
;(function () {
  function tableText(value) {
    if (value === null || value === undefined) return "-"
    const s = String(value).trim()
    if (!s) return "-"
    const lowered = s.toLowerCase()
    if (lowered === "null" || lowered === "undefined") return "-"
    if (s === "0000-00-00" || lowered === "0000-00-00") return "-"
    return s
  }

  function tableDate(value) {
    const s = tableText(value)
    if (s === "-") return "-"
    const iso = s.length >= 10 ? s.slice(0, 10) : s
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
    if (!m) return s
    const y = Number(m[1])
    const mo = Number(m[2])
    const d = Number(m[3])
    if (!Number.isFinite(y) || !Number.isFinite(mo) || !Number.isFinite(d)) return s
    const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return d + " " + MONTHS[mo - 1] + " " + y
  }

  function csvEscape(text) {
    const t = text == null ? "" : String(text)
    if (/[",\n\r]/.test(t)) return "\"" + t.replace(/"/g, "\"\"") + "\""
    return t
  }

  function downloadCsv(filename, headers, rows) {
    const safeHeaders = Array.isArray(headers) ? headers : []
    const safeRows = Array.isArray(rows) ? rows : []
    const lines = []
    if (safeHeaders.length) lines.push(safeHeaders.map(csvEscape).join(","))
    for (let i = 0; i < safeRows.length; i++) {
      const cols = Array.isArray(safeRows[i]) ? safeRows[i] : []
      lines.push(cols.map(csvEscape).join(","))
    }
    const csv = lines.join("\n")
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" })
    const url = URL.createObjectURL(blob)
    const a = document.createElement("a")
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(function () {
      URL.revokeObjectURL(url)
    }, 0)
  }

  const ASSISTANT_TABLE_MAX_ROWS = 20
  const DEFAULT_INITIAL_DISPLAY_LIMIT = 10
  const DEFAULT_LOAD_MORE_STEP = 10

  const IC_BASE_COLUMNS = [
    "Proj No",
    "Name",
    "Customer",
    "Quote",
    "Date",
    "BOM Net Qty",
    "BOM Price",
  ]

  const IC_COLUMN_WIDTHS = {
    Catalog: 96,
    "Proj No": 100,
    Name: 170,
    Customer: 140,
    Quote: 96,
    Date: 100,
    "BOM Net Qty": 80,
    "BOM Price": 96,
  }

  const IC_COLUMN_LABELS = {
    Catalog: "Catalog No",
    "Proj No": "Project No",
    Name: "Project Name",
    Customer: "Customer",
    Quote: "Quotation No",
    Date: "Date Created",
    "BOM Net Qty": "BOM Net Qty",
    "BOM Price": "BOM Price",
  }

  const IC_FULL_DISPLAY_COLUMNS = new Set([
    "Catalog",
    "Proj No",
    "Name",
    "Customer",
    "Quote",
  ])

  function icColumnLabel(col) {
    return IC_COLUMN_LABELS[col] || col
  }

  function buildGridForColumns(columns, rows, getValue) {
    const effectiveWidths =
      window.ChatbotTableUi && typeof window.ChatbotTableUi.buildEffectiveColumnWidths === "function"
        ? window.ChatbotTableUi.buildEffectiveColumnWidths(columns, {
            baseWidths: IC_COLUMN_WIDTHS,
            headerMinWidths: {
              Catalog: 110,
              "Proj No": 100,
              Name: 120,
              Customer: 120,
              Quote: 120,
              Date: 110,
              "BOM Net Qty": 100,
              "BOM Price": 96,
            },
            fullDisplayMinWidths: {
              Catalog: 140,
              "Proj No": 130,
              Name: 170,
              Customer: 160,
              Quote: 120,
            },
            fullDisplayColumns: IC_FULL_DISPLAY_COLUMNS,
            labelForColumn: icColumnLabel,
            details: rows,
            getValue: getValue,
          })
        : null
    if (effectiveWidths && window.ChatbotTableUi.buildFixedGridTemplate) {
      return {
        gridTemplate: window.ChatbotTableUi.buildFixedGridTemplate(columns, effectiveWidths, 96),
        tableMinWidthPx: window.ChatbotTableUi.tableMinWidthPx(columns, effectiveWidths, 96, 6),
      }
    }
    return {
      gridTemplate: columns
        .map(function (col) {
          return (IC_COLUMN_WIDTHS[col] || 96) + "px"
        })
        .join(" "),
      tableMinWidthPx: columns.reduce(function (sum, col) {
        return sum + (IC_COLUMN_WIDTHS[col] || 96)
      }, 0),
    }
  }

  function appendIcHeaderCell(parent, col) {
    const isAmount = col === "BOM Price"
    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendHeaderCell === "function") {
      window.ChatbotTableUi.appendHeaderCell(parent, col, {
        label: icColumnLabel(col),
        isQuoted: isAmount,
      })
      return
    }
    const cell = document.createElement("div")
    cell.className = "project-list-cell-head" + (isAmount ? " project-list-cell-head--quoted" : "")
    cell.textContent = icColumnLabel(col)
    parent.appendChild(cell)
  }

  function valueForColumn(row, col) {
    const r = row || {}
    if (col === "Catalog") return tableText(r.catalog_no || r.catalogNo)
    if (col === "Proj No") return tableText(r.project_no || r.projectNo)
    if (col === "Name") return tableText(r.name || r.project_name)
    if (col === "Customer") return tableText(r.customer_name || r.customerName)
    if (col === "Quote") return tableText(r.quotation_number || r.quotationNo || r.quotation_no)
    if (col === "Date") return tableDate(r.date_created || r.dateCreated)
    if (col === "BOM Net Qty") return tableText(r.bom_net_qty)
    if (col === "BOM Price") return tableText(r.bom_disc_price)
    return "-"
  }

  function renderItemCatalogTable(container, payload) {
    if (!container || !payload || typeof payload !== "object") return
    const rows = Array.isArray(payload.rows) ? payload.rows : []
    const catalogNos = Array.isArray(payload.catalog_nos) ? payload.catalog_nos : []
    const multiCat = catalogNos.length > 1
    const catalogNo = String(payload.catalog_no || "").trim() || "—"
    const totalRecords = Number(payload.totalRecords)
    const totalIsFinite = Number.isFinite(totalRecords) && totalRecords >= 0
    const initialDisplayLimitRaw = Number(payload.initial_display_limit)
    const loadMoreStepRaw = Number(payload.load_more_step)
    const initialDisplayLimit =
      Number.isFinite(initialDisplayLimitRaw) && initialDisplayLimitRaw > 0
        ? Math.floor(initialDisplayLimitRaw)
        : DEFAULT_INITIAL_DISPLAY_LIMIT
    const loadMoreStep =
      Number.isFinite(loadMoreStepRaw) && loadMoreStepRaw > 0
        ? Math.floor(loadMoreStepRaw)
        : DEFAULT_LOAD_MORE_STEP

    const visibleColumns = multiCat ? ["Catalog"].concat(IC_BASE_COLUMNS) : IC_BASE_COLUMNS.slice()
    const gridInfo = buildGridForColumns(visibleColumns, rows, valueForColumn)
    const gridTemplate = gridInfo.gridTemplate
    const tableMinWidthPx = gridInfo.tableMinWidthPx

    const wrap = document.createElement("div")
    wrap.className = "answer-section item-catalog-projects-holder po-list-holder"

    const heading = document.createElement("h3")
    heading.textContent = multiCat ? "Projects using catalog items" : "Projects using catalog item"
    wrap.appendChild(heading)

    if (!rows.length) {
      const summaryEl = document.createElement("div")
      summaryEl.className = "project-list-summary"
      summaryEl.textContent = "Catalog " + catalogNo + ": no matching project rows in QuotePlan."
      wrap.appendChild(summaryEl)
      container.appendChild(wrap)
      return
    }

    const toolbar = document.createElement("div")
    toolbar.className = "chatbot-table-toolbar"

    const exportCsvBtn = document.createElement("button")
    exportCsvBtn.type = "button"
    exportCsvBtn.className = "chatbot-btn-export-csv"
    exportCsvBtn.textContent = "Export CSV"
    exportCsvBtn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
      try {
        const csvRows = rows.map(function (r) {
          return visibleColumns.map(function (col) {
            return valueForColumn(r, col)
          })
        })
        const csvHeaders = visibleColumns.map(icColumnLabel)
        if (window.ChatbotTableUi && typeof window.ChatbotTableUi.downloadCsv === "function") {
          window.ChatbotTableUi.downloadCsv("item-catalog-projects.csv", csvHeaders, csvRows)
        } else {
          downloadCsv("item-catalog-projects.csv", csvHeaders, csvRows)
        }
      } catch (err) {
        console.error("Item catalog CSV export failed", err)
      }
    })

    toolbar.appendChild(exportCsvBtn)
    wrap.appendChild(toolbar)

    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendScrollHint === "function") {
      window.ChatbotTableUi.appendScrollHint(wrap)
    }

    const scroll = document.createElement("div")
    scroll.className = "item-catalog-projects-scroll project-list-scroll"

    const table = document.createElement("div")
    table.className = "project-list-table po-list-table item-catalog-projects-table"
    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.setupDataTableGrid === "function") {
      window.ChatbotTableUi.setupDataTableGrid(table, gridTemplate, tableMinWidthPx)
    } else {
      table.style.display = "grid"
      table.style.gridTemplateColumns = gridTemplate
      table.style.minWidth = tableMinWidthPx + "px"
      table.style.width = tableMinWidthPx + "px"
    }

    const headerRow = document.createElement("div")
    headerRow.className = "project-list-row project-list-row-head po-list-row"
    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
      window.ChatbotTableUi.markRowGroup(headerRow)
    } else {
      headerRow.style.display = "contents"
    }
    headerRow.innerHTML = ""
    visibleColumns.forEach(function (col) {
      appendIcHeaderCell(headerRow, col)
    })
    table.appendChild(headerRow)

    const rowsHost = document.createElement("div")
    rowsHost.className = "project-list-rows-host"
    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
      window.ChatbotTableUi.markRowGroup(rowsHost)
    } else {
      rowsHost.style.display = "contents"
    }
    table.appendChild(rowsHost)

    const rowCap = Math.min(ASSISTANT_TABLE_MAX_ROWS, rows.length)
    let visibleCount = Math.min(initialDisplayLimit, rowCap)

    function syncScrollMode() {
      if (visibleCount > 10) {
        scroll.classList.add("project-list-scroll--many-rows")
      } else {
        scroll.classList.remove("project-list-scroll--many-rows")
      }
    }

    function renderRows() {
      rowsHost.innerHTML = ""
      for (let i = 0; i < visibleCount; i++) {
        const r = rows[i] || {}
        const bodyRow = document.createElement("div")
        bodyRow.className = "project-list-row po-list-row"
        if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
          window.ChatbotTableUi.markRowGroup(bodyRow)
        } else {
          bodyRow.style.display = "contents"
        }
        const values = visibleColumns.map(function (col) {
          return valueForColumn(r, col)
        })
        const zebraSuffix = i % 2 === 1 ? " project-list-cell--zebra" : ""
        values.forEach(function (v, idx) {
          const cell = document.createElement("div")
          const colName = visibleColumns[idx]
          const isAmount = colName === "BOM Price"
          cell.className = "project-list-cell" + zebraSuffix + (isAmount ? " project-list-cell--quoted" : "")
          if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillReportCell === "function") {
            window.ChatbotTableUi.fillReportCell(cell, v, colName, IC_FULL_DISPLAY_COLUMNS)
          } else if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillCell === "function") {
            window.ChatbotTableUi.fillCell(cell, v, colName)
          } else {
            cell.textContent = v
          }
          bodyRow.appendChild(cell)
        })
        rowsHost.appendChild(bodyRow)
      }
    }

    renderRows()
    syncScrollMode()

    scroll.appendChild(table)
    wrap.appendChild(scroll)

    if (visibleCount < rowCap) {
      const loadMoreWrap = document.createElement("div")
      loadMoreWrap.className = "project-list-load-more-wrap"
      const counterEl = document.createElement("span")
      counterEl.className = "project-list-load-more-counter"
      const loadMoreBtn = document.createElement("button")
      loadMoreBtn.type = "button"
      loadMoreBtn.className = "project-list-load-more-btn"
      function refreshLoadMoreLabel() {
        const remainingInCap = Math.max(0, rowCap - visibleCount)
        const nextBatch = Math.min(loadMoreStep, remainingInCap)
        const totalForCounter = totalIsFinite ? totalRecords : rows.length
        counterEl.textContent = "Showing " + visibleCount + "/" + totalForCounter
        loadMoreBtn.textContent = "Load more (" + nextBatch + " more)"
      }
      refreshLoadMoreLabel()
      loadMoreBtn.onclick = function () {
        visibleCount = Math.min(visibleCount + loadMoreStep, rowCap)
        renderRows()
        syncScrollMode()
        loadMoreWrap.remove()
      }
      loadMoreWrap.appendChild(counterEl)
      loadMoreWrap.appendChild(loadMoreBtn)
      wrap.appendChild(loadMoreWrap)
    }

    container.appendChild(wrap)
  }

  window.ChatbotItemCatalog = {
    renderItemCatalogTable: renderItemCatalogTable,
  }
})()
