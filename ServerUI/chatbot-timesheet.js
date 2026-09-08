;(function () {
  const ASSISTANT_TABLE_MAX_ROWS = 20
  const DEFAULT_INITIAL_DISPLAY_LIMIT = 10
  const DEFAULT_LOAD_MORE_STEP = 10

  function toText(value) {
    if (value == null) return "-"
    const text = String(value).trim()
    return text || "-"
  }

  function toNumberLikeText(value) {
    if (value == null) return "-"
    const text = String(value).trim()
    return text || "-"
  }

  function reportTitle(kind) {
    if (kind === "pto_user_wise") return "PTO Report"
    if (kind === "weekly_user_wise") return "Weekly User Wise Timesheet"
    if (kind === "weekly_project_wise") return "Weekly Project Wise Timesheet"
    return "Timesheet Report"
  }

  function valueForColumn(row, col) {
    const raw = row && row[col]
    if (
      col === "Reg" ||
      col === "OT" ||
      col === "DT" ||
      col === "TT" ||
      col === "Holiday" ||
      col === "PTO" ||
      col === "Total Hours" ||
      col === "PTO Allowed" ||
      col === "PTO Taken" ||
      col === "PTO Balance" ||
      col === "Holidays"
    ) {
      return toNumberLikeText(raw)
    }
    return toText(raw)
  }

  function defaultWidthsForColumn(col) {
    if (col === "Project No:Project Name") return 190
    if (col === "Employee Name" || col === "User" || col === "Customer") return 140
    if (col === "Week") return 170
    if (col === "From Date" || col === "To Date" || col === "Joining Date") return 110
    if (col === "Status") return 100
    return 96
  }

  function effectiveWidths(columns, details) {
    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.buildEffectiveColumnWidths === "function") {
      const baseWidths = {}
      columns.forEach(function (col) {
        baseWidths[col] = defaultWidthsForColumn(col)
      })
      return window.ChatbotTableUi.buildEffectiveColumnWidths(columns, {
        baseWidths: baseWidths,
        headerMinWidths: baseWidths,
        fullDisplayColumns: new Set(["Project No:Project Name"]),
        labelForColumn: function (col) {
          return col
        },
        details: details,
        getValue: valueForColumn,
      })
    }
    const out = {}
    columns.forEach(function (col) {
      out[col] = defaultWidthsForColumn(col)
    })
    return out
  }

  function renderTimesheetTable(container, payload) {
    if (!container || !payload || typeof payload !== "object") return

    const columns = Array.isArray(payload.columns) ? payload.columns.filter(Boolean) : []
    const detailsInitial = Array.isArray(payload.rows) ? payload.rows : []
    const detailsAll = Array.isArray(payload.rows_all) ? payload.rows_all : []
    const details = detailsAll.length ? detailsAll : detailsInitial
    const kind = String(payload.kind || "").trim()

    if (!columns.length || !details.length) {
      const emptyWrap = document.createElement("div")
      emptyWrap.className = "answer-section project-list-holder"
      const heading = document.createElement("h3")
      heading.textContent = reportTitle(kind)
      const emptyText = document.createElement("div")
      emptyText.className = "project-list-empty"
      emptyText.textContent = "No records found."
      emptyWrap.appendChild(heading)
      emptyWrap.appendChild(emptyText)
      container.appendChild(emptyWrap)
      return
    }

    const totalRecords = Number(payload.totalRecords)
    const totalIsFinite = Number.isFinite(totalRecords) && totalRecords >= 0
    const displayRecords = Number(payload.displayRecords)
    const safeDisplayRecords = Number.isFinite(displayRecords) && displayRecords > 0
      ? Math.floor(displayRecords)
      : DEFAULT_INITIAL_DISPLAY_LIMIT
    const initialDisplayLimitRaw = Number(payload.initial_display_limit)
    const initialDisplayLimit = Number.isFinite(initialDisplayLimitRaw) && initialDisplayLimitRaw > 0
      ? Math.floor(initialDisplayLimitRaw)
      : safeDisplayRecords
    const loadMoreStepRaw = Number(payload.load_more_step)
    const loadMoreStep = Number.isFinite(loadMoreStepRaw) && loadMoreStepRaw > 0
      ? Math.floor(loadMoreStepRaw)
      : DEFAULT_LOAD_MORE_STEP

    const widths = effectiveWidths(columns, details)
    const gridTemplate =
      window.ChatbotTableUi && typeof window.ChatbotTableUi.buildFixedGridTemplate === "function"
        ? window.ChatbotTableUi.buildFixedGridTemplate(columns, widths, 96)
        : columns.map(function (col) { return (widths[col] || 96) + "px" }).join(" ")
    const tableMinWidthPx =
      window.ChatbotTableUi && typeof window.ChatbotTableUi.tableMinWidthPx === "function"
        ? window.ChatbotTableUi.tableMinWidthPx(columns, widths, 96, 6)
        : columns.reduce(function (sum, col) { return sum + (widths[col] || 96) }, 0)

    const wrap = document.createElement("div")
    wrap.className = "answer-section project-list-holder po-list-holder"

    const heading = document.createElement("h3")
    heading.textContent = reportTitle(kind)
    wrap.appendChild(heading)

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
        const csvRows = details.map(function (row) {
          return columns.map(function (col) {
            return valueForColumn(row, col)
          })
        })
        if (window.ChatbotTableUi && typeof window.ChatbotTableUi.downloadCsv === "function") {
          window.ChatbotTableUi.downloadCsv("timesheet-report.csv", columns, csvRows)
        }
      } catch (err) {
        console.error("Timesheet CSV export failed", err)
      }
    })
    toolbar.appendChild(exportCsvBtn)
    wrap.appendChild(toolbar)

    if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendScrollHint === "function") {
      window.ChatbotTableUi.appendScrollHint(wrap)
    }

    const scroll = document.createElement("div")
    scroll.className = "project-list-scroll"

    const table = document.createElement("div")
    table.className = "project-list-table po-list-table"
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
    columns.forEach(function (col) {
      if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendHeaderCell === "function") {
        window.ChatbotTableUi.appendHeaderCell(headerRow, col, {
          label: col,
          isStatus: col === "Status",
        })
      } else {
        const headCell = document.createElement("div")
        headCell.className = "project-list-cell-head" + (col === "Status" ? " project-list-cell-head--status" : "")
        headCell.textContent = col
        headerRow.appendChild(headCell)
      }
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

    const rowCap = Math.min(ASSISTANT_TABLE_MAX_ROWS, details.length)
    let visibleCount = Math.min(initialDisplayLimit, safeDisplayRecords, rowCap)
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
        const rowData = details[i] || {}
        const row = document.createElement("div")
        row.className = "project-list-row po-list-row"
        if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
          window.ChatbotTableUi.markRowGroup(row)
        } else {
          row.style.display = "contents"
        }
        columns.forEach(function (col) {
          const cell = document.createElement("div")
          const isStatus = col === "Status"
          cell.className =
            "project-list-cell" +
            (i % 2 === 1 ? " project-list-cell--zebra" : "") +
            (isStatus ? " project-list-cell--status" : "")
          const value = valueForColumn(rowData, col)
          if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillReportCell === "function") {
            window.ChatbotTableUi.fillReportCell(cell, value, col, new Set(["Project No:Project Name"]))
          } else if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillCell === "function") {
            window.ChatbotTableUi.fillCell(cell, value, col)
          } else {
            cell.textContent = value
          }
          row.appendChild(cell)
        })
        rowsHost.appendChild(row)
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
        const totalForCounter = totalIsFinite ? totalRecords : details.length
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

  window.ChatbotTimesheet = Object.assign({}, window.ChatbotTimesheet || {}, {
    renderTimesheetTable,
  })
})()
