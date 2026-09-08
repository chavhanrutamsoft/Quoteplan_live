// /* ================================================================
//    QUOTEPLAN AI ASSISTANT - CREATE PO INLINE UI
//    Standalone module: detection, CTA, form, parsing & summary.
//    Keeps existing chatbot behaviour untouched.
//    ================================================================ */

// ;(function () {
//   const KEYWORDS = [
//     "purchase order",
//     "purchase-order",
//     "raise po",
//     "create po",
//     "po creation",
//     "po request",
//     "purchase req",
//     "purchase requisition",
//   ]

//   function textFromData(data) {
//     if (!data || typeof data !== "object") return ""
//     const parts = []
//     if (data.answer) parts.push(String(data.answer))
//     if (data.short) parts.push(String(data.short))
//     if (Array.isArray(data.steps)) parts.push(data.steps.join(" "))
//     if (data.follow_up) parts.push(String(data.follow_up))
//     return parts.join(" ").toLowerCase()
//   }

//   function isPurchaseOrderReply(data) {
//     const txt = textFromData(data)
//     if (!txt) return false

//     // Quick keyword scan
//     for (let i = 0; i < KEYWORDS.length; i++) {
//       if (txt.indexOf(KEYWORDS[i]) !== -1) return true
//     }

//     // Generic PO detection with simple guard against "po box"
//     if (/\bpo\b/.test(txt) || /\bpo\s*#\s*\d+/i.test(txt)) {
//       if (txt.indexOf("po box") !== -1 || txt.indexOf("post office box") !== -1) {
//         return false
//       }
//       return true
//     }

//     return false
//   }

//   function parseCommaSeparatedValues(str) {
//     if (!str || typeof str !== "string") return []
//     return str
//       .split(",")
//       .map((s) => s.trim())
//       .filter((s) => s.length > 0)
//   }

//   function buildPoPayloadFromForm(form) {
//     const errors = []
//     const projectNo = (form.querySelector('[name="projectNo"]')?.value || "").trim()
//     const catalogRaw = form.querySelector('[name="catalog"]')?.value || ""
//     const qtyRaw = form.querySelector('[name="qty"]')?.value || ""
//     const unitPriceRaw = form.querySelector('[name="unitPrice"]')?.value || ""
//     const supplier = (form.querySelector('[name="supplier"]')?.value || "").trim()
//     const expectedDate = (form.querySelector('[name="expectedDate"]')?.value || "").trim()

//     const catalogs = parseCommaSeparatedValues(catalogRaw)
//     const qtys = parseCommaSeparatedValues(qtyRaw)
//     const prices = parseCommaSeparatedValues(unitPriceRaw)

//     const maxLen = Math.max(catalogs.length, qtys.length, prices.length)

//     if (!projectNo) {
//       errors.push("Enter Project No.")
//     }
//     if (!supplier) {
//       errors.push("Enter Supplier.")
//     }

//     if (maxLen === 0) {
//       errors.push("Enter at least one Catalog / Qty / Unit Price line.")
//     }

//     if (!(catalogs.length === qtys.length && qtys.length === prices.length)) {
//       errors.push("Catalog, Qty and Unit Price counts must match (same number of comma-separated values).")
//     }

//     const items = []
//     for (let i = 0; i < maxLen; i++) {
//       const cat = catalogs[i] || ""
//       const qRaw = qtys[i]
//       const pRaw = prices[i]

//       const qtyNum = qRaw != null && qRaw !== "" ? Number(qRaw) : NaN
//       const priceNum = pRaw != null && pRaw !== "" ? Number(pRaw) : NaN

//       if (!cat) {
//         errors.push("Catalog is required for line " + (i + 1) + ".")
//       }
//       if (!Number.isFinite(qtyNum)) {
//         errors.push("Qty must be numeric for line " + (i + 1) + ".")
//       }
//       if (!Number.isFinite(priceNum)) {
//         errors.push("Unit Price must be numeric for line " + (i + 1) + ".")
//       }

//       items.push({
//         catalog: cat,
//         qty: qtyNum,
//         unit_price: priceNum,
//       })
//     }

//     if (errors.length) {
//       return { ok: false, errors }
//     }

//     return {
//       ok: true,
//       po: {
//         project_no: projectNo,
//         supplier: supplier,
//         expected_delivery_date: expectedDate,
//         items,
//       },
//     }
//   }

//   function renderPoSummary(container, po) {
//     if (!container || !po) return
//     container.innerHTML = ""

//     const wrap = document.createElement("div")
//     wrap.className = "answer-section po-summary"

//     const title = document.createElement("h3")
//     title.textContent = "PO details (review)"
//     wrap.appendChild(title)

//     const header = document.createElement("div")
//     header.className = "po-summary-header"
//     header.innerHTML =
//       '<div><span class="po-label">Project No:</span><span class="po-value">' +
//       po.project_no +
//       '</span></div>' +
//       '<div><span class="po-label">Supplier:</span><span class="po-value">' +
//       po.supplier +
//       '</span></div>' +
//       (po.expected_delivery_date
//         ? '<div><span class="po-label">Expected Delivery:</span><span class="po-value">' +
//           po.expected_delivery_date +
//           "</span></div>"
//         : "")
//     wrap.appendChild(header)

//     const table = document.createElement("div")
//     table.className = "po-summary-table"

//     const headerRow = document.createElement("div")
//     headerRow.className = "po-summary-row po-summary-row-head"
//     headerRow.innerHTML =
//       '<div>Catalog</div><div>Qty</div><div>Unit Price</div><div>Line Total</div>'
//     table.appendChild(headerRow)

//     let grandTotal = 0
//     po.items.forEach((item) => {
//       const lineTotal = (item.qty || 0) * (item.unit_price || 0)
//       grandTotal += lineTotal
//       const row = document.createElement("div")
//       row.className = "po-summary-row"
//       row.innerHTML =
//         "<div>" +
//         item.catalog +
//         "</div><div>" +
//         item.qty +
//         "</div><div>" +
//         item.unit_price +
//         "</div><div>" +
//         (Number.isFinite(lineTotal) ? lineTotal.toFixed(2) : "-") +
//         "</div>"
//       table.appendChild(row)
//     })

//     const totalRow = document.createElement("div")
//     totalRow.className = "po-summary-row po-summary-row-total"
//     totalRow.innerHTML =
//       '<div colspan="3">Total</div><div>' +
//       (Number.isFinite(grandTotal) ? grandTotal.toFixed(2) : "-") +
//       "</div>"
//     table.appendChild(totalRow)

//     wrap.appendChild(table)
//     container.appendChild(wrap)
//   }

//   function renderPoForm(container) {
//     if (!container) return

//     const formWrap = document.createElement("div")
//     formWrap.className = "answer-section po-form"

//     const title = document.createElement("h3")
//     title.textContent = "Create Purchase Order"
//     formWrap.appendChild(title)

//     const intro = document.createElement("p")
//     intro.className = "po-form-intro"
//     intro.textContent =
//       "Fill the details below. You can use commas to enter multiple Catalog / Qty / Unit Price values."
//     formWrap.appendChild(intro)

//     const form = document.createElement("form")
//     form.setAttribute("novalidate", "novalidate")

//     form.innerHTML =
//       '<div class="po-row">' +
//       '  <label class="po-label">Project No</label>' +
//       '  <input type="text" name="projectNo" class="po-input" placeholder="PR/112" />' +
//       "</div>" +
//       '<div class="po-row">' +
//       '  <label class="po-label">Catalog <span class="po-label-helper">(comma separated)</span></label>' +
//       '  <input type="text" name="catalog" class="po-input" placeholder="cat1, cat2" />' +
//       "</div>" +
//       '<div class="po-row po-row-inline">' +
//       '  <div class="po-col">' +
//       '    <label class="po-label">Qty <span class="po-label-helper">(comma separated)</span></label>' +
//       '    <input type="text" name="qty" class="po-input" placeholder="1, 2" />' +
//       "  </div>" +
//       '  <div class="po-col">' +
//       '    <label class="po-label">Unit Price <span class="po-label-helper">(comma separated)</span></label>' +
//       '    <input type="text" name="unitPrice" class="po-input" placeholder="12, 22" />' +
//       "  </div>" +
//       "</div>" +
//       '<div class="po-row">' +
//       '  <label class="po-label">Supplier</label>' +
//       '  <input type="text" name="supplier" class="po-input" placeholder="Pramod" />' +
//       "</div>" +
//       '<div class="po-row">' +
//       '  <label class="po-label">Expected Delivery Date</label>' +
//       '  <input type="date" name="expectedDate" class="po-input po-input-date" />' +
//       "</div>" +
//       '<div class="po-actions">' +
//       '  <button type="submit" class="po-submit-btn">Submit</button>' +
//       '  <button type="button" class="po-cancel-btn">Cancel</button>' +
//       "</div>" +
//       '<div class="po-error" aria-live="polite"></div>'

//     formWrap.appendChild(form)

//     const summaryHolder = document.createElement("div")
//     summaryHolder.className = "po-summary-holder"
//     formWrap.appendChild(summaryHolder)

//     container.appendChild(formWrap)

//     const errorEl = form.querySelector(".po-error")
//     const cancelBtn = form.querySelector(".po-cancel-btn")

//     function showErrors(list) {
//       if (!errorEl) return
//       if (!list || !list.length) {
//         errorEl.textContent = ""
//         errorEl.style.display = "none"
//         return
//       }
//       errorEl.innerHTML = list.map((e) => "<div>" + e + "</div>").join("")
//       errorEl.style.display = "block"
//     }

//     form.addEventListener("submit", function (e) {
//       e.preventDefault()
//       e.stopPropagation()

//       const result = buildPoPayloadFromForm(form)
//       if (!result.ok) {
//         showErrors(result.errors || ["Please correct the highlighted issues."])
//         summaryHolder.innerHTML = ""
//         return
//       }

//       showErrors([])

//       if (typeof console !== "undefined" && console.log) {
//         console.log("Create PO payload from chatbot:", result.po)
//       }

//       renderPoSummary(summaryHolder, result.po)
//     })

//     if (cancelBtn) {
//       cancelBtn.addEventListener("click", function () {
//         formWrap.remove()
//       })
//     }

//     return formWrap
//   }

//   function attachCreatePoCta(parentElement, data) {
//     if (!parentElement) return
//     if (!isPurchaseOrderReply(data)) return

//     // Avoid adding multiple CTAs for the same message
//     if (parentElement.querySelector(".po-cta")) return

//     const cta = document.createElement("div")
//     cta.className = "answer-section po-cta"

//     const text = document.createElement("p")
//     text.className = "po-cta-text"
//     text.textContent = "If you want to create a PO from here, click the button below."

//     const btn = document.createElement("button")
//     btn.type = "button"
//     btn.className = "po-cta-button"
//     btn.textContent = "Create PO"

//     const formHolder = document.createElement("div")
//     formHolder.className = "po-form-holder"

//     btn.addEventListener("click", function () {
//       if (formHolder.childElementCount > 0) {
//         formHolder.innerHTML = ""
//       } else {
//         renderPoForm(formHolder)
//       }
//     })

//     cta.appendChild(text)
//     cta.appendChild(btn)
//     cta.appendChild(formHolder)
//     parentElement.appendChild(cta)
//   }

//   function maybeAttachCreatePoCta(parentElement, data) {
//     try {
//       attachCreatePoCta(parentElement, data)
//     } catch (err) {
//       if (typeof console !== "undefined" && console.error) {
//         console.error("Create PO CTA error:", err)
//       }
//     }
//   }

//   window.ChatbotPO = {
//     isPurchaseOrderReply,
//     parseCommaSeparatedValues,
//     buildPoPayloadFromForm,
//     attachCreatePoCta,
//     maybeAttachCreatePoCta,
//   }
// })()

;(function () {
  const ASSISTANT_TABLE_MAX_ROWS = 20
  const DEFAULT_INITIAL_DISPLAY_LIMIT = 10
  const DEFAULT_LOAD_MORE_STEP = 10
  const PO_COLUMN_LABELS = {
    "PO Pending Report Item ID": "Item ID",
    "Catalog No": "Catalog No",
    "PO No": "PO No",
    Supplier: "Supplier",
    "Expected Delivery Date": "Expected Delivery Date",
    "Vendor Confirmation Data": "Vendor Confirmation Data",
    "Pending Qty": "Pending Qty",
    "PO Status": "PO Status",
    "Project Status": "Project Status",
    "Project Name": "Project Name",
    Description: "Description",
  }

  function poColumnLabel(col) {
    return PO_COLUMN_LABELS[col] || col
  }

  function poColumnHeaderText(col) {
    return poColumnLabel(col)
  }

  const PO_PENDING_FULL_DISPLAY_COLUMNS = new Set([
    "PO Pending Report Item ID",
    "Catalog No",
    "PO No",
    "Supplier",
    "Expected Delivery Date",
    "Make",
  ])

  const PO_PENDING_ELLIPSIS_HOVER_COLUMNS = new Set([
    "Description",
    "Project Name",
  ])

  const PO_PENDING_COLUMN_MIN_WIDTHS = {
    "PO Pending Report Item ID": 130,
    "Catalog No": 160,
    "PO No": 130,
    Supplier: 200,
    "Expected Delivery Date": 150,
    Make: 120,
    Description: 220,
    "Project Name": 220,
  }

  function poMeasureTextWidthPx(text) {
    const s = String(text == null ? "" : text)
    if (!s || s === "-") return 0
    return Math.min(380, Math.max(52, Math.ceil(s.length * 6.8) + 22))
  }

  function fillPoPendingEllipsisCell(cell, text) {
    const str = text == null ? "" : String(text)
    const trimmed = str.trim()
    const display = trimmed || "-"
    cell.classList.add("project-list-cell--po-ellipsis")
    cell.textContent = display
    cell.removeAttribute("title")
    if (trimmed && trimmed !== "-") {
      cell.title = trimmed
    }
  }

  function poGridWidthsForColumns(columns, details, getValue) {
    const PO_COLUMN_WIDTHS = {
      "PO Pending Report Item ID": 130,
      "Catalog No": 160,
      Description: 260,
      Make: 130,
      "Pending Qty": 76,
      "Due Date": 96,
      "Vendor Confirmation Data": 200,
      "PO No": 130,
      "PO Date": 96,
      "PO Status": 96,
      "PO Qty": 76,
      Supplier: 200,
      "Project No": 100,
      "Project Name": 260,
      "Project Status": 100,
      "PO Amount": 96,
      "Value ($)": 96,
      Status: 88,
      "Expected Delivery Date": 150,
    }
    const PO_HEADER_MIN_WIDTHS = {
      "PO Pending Report Item ID": 110,
      "Catalog No": 120,
      "PO No": 100,
      Supplier: 120,
      "Expected Delivery Date": 170,
      "Vendor Confirmation Data": 200,
      Description: 200,
      Make: 100,
      "Project Name": 200,
      "Project Status": 130,
      "Pending Qty": 110,
    }
    const out = {}
    columns.forEach(function (col) {
      const dataW = PO_COLUMN_WIDTHS[col] || 96
      const headW = PO_HEADER_MIN_WIDTHS[col] || 0
      const pendingMin = PO_PENDING_COLUMN_MIN_WIDTHS[col] || 0
      const headerW = poMeasureTextWidthPx(poColumnHeaderText(col))
      let w = Math.max(dataW, headW, pendingMin, headerW)
      if (PO_PENDING_FULL_DISPLAY_COLUMNS.has(col)) {
        if (Array.isArray(details) && typeof getValue === "function") {
          for (let i = 0; i < details.length; i++) {
            const measured = poMeasureTextWidthPx(getValue(details[i], col))
            if (measured > w) w = measured
          }
        }
      }
      out[col] = w
    })
    return out
  }

  function appendPoHeaderCell(parent, col, vendorConfirmCol) {
    const isAmount = col === "PO Amount" || col === "Value ($)"
    const isStatus = col === "Status"
    const isVendorConfirm = col === vendorConfirmCol
    const cell = document.createElement("div")
    let cls = "project-list-cell-head"
    if (isAmount) cls += " project-list-cell-head--quoted"
    if (isStatus) cls += " project-list-cell-head--status"
    if (isVendorConfirm) cls += " project-list-cell-head--vendor-confirm"
    cell.className = cls
    cell.textContent = poColumnHeaderText(col)
    parent.appendChild(cell)
  }

  function toText(value) {
    if (value === null || value === undefined) return "-"
    const s = String(value).trim()
    return s ? s : "-"
  }

  function toDate(value) {
    const s = toText(value)
    if (!s || s === "-") return "-"
    const m = s.match(/^(\d{4})-(\d{2})-(\d{2})/)
    if (m) {
      const y = Number(m[1])
      const mm = Number(m[2])
      const dd = Number(m[3])
      const dt = new Date(y, mm - 1, dd)
      if (!Number.isNaN(dt.getTime())) {
        return dt.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })
      }
    }
    const dt = new Date(s)
    if (!Number.isNaN(dt.getTime())) {
      return dt.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })
    }
    return s
  }

  function toCost(value) {
    if (value === null || value === undefined || value === "") return "-"
    const n = Number(String(value).replace(/,/g, "").replace(/^\$/, ""))
    if (!Number.isFinite(n)) return toText(value)
    const formatted = Number.isInteger(n)
      ? n.toLocaleString("en-US")
      : n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    return "$" + formatted
  }

  function parsePoAmount(value) {
    if (value == null) return null
    const n = Number(String(value).replace(/,/g, "").replace(/^\$/, "").trim())
    return Number.isFinite(n) ? n : null
  }

  function computePoUnitPrice(row) {
    if (!row || typeof row !== "object") return null
    const amount = parsePoAmount(row["PO Amount"])
    const qty = parsePoAmount(row["PO Qty"])
    if (amount == null || qty == null || qty === 0) return null
    return amount / qty
  }

  function formatVendorConfirmationData(value, row) {
    const unitPrice = computePoUnitPrice(row)
    const priceStr = unitPrice != null ? toCost(unitPrice) : null
    if (value === null || value === undefined) return "-"
    if (typeof value === "object") {
      const dates = Array.isArray(value.date)
        ? value.date
        : value.date != null
          ? [value.date]
          : []
      const qtys = Array.isArray(value.qty)
        ? value.qty
        : value.qty != null
          ? [value.qty]
          : []
      if (!dates.length && !qtys.length) return "-"
      const parts = []
      const count = Math.max(dates.length, qtys.length)
      for (let i = 0; i < count; i++) {
        const dateVal = i < dates.length ? dates[i] : null
        const qtyVal = i < qtys.length ? qtys[i] : null
        const dateStr = dateVal != null ? toDate(dateVal) : "-"
        const qtyStr = qtyVal != null ? String(qtyVal).trim() : ""
        if (dateStr !== "-" && qtyStr) {
          let part = dateStr + " (Qty: " + qtyStr
          if (priceStr) part += ", Price: " + priceStr
          parts.push(part + ")")
        } else if (dateStr !== "-") {
          parts.push(priceStr ? dateStr + " (Price: " + priceStr + ")" : dateStr)
        } else if (qtyStr) {
          parts.push(priceStr ? "Qty: " + qtyStr + " (Price: " + priceStr + ")" : "Qty: " + qtyStr)
        }
      }
      return parts.length ? parts.join("; ") : "-"
    }
    return toText(value)
  }

  function csvEscape(value) {
    const text = value == null ? "" : String(value)
    if (/[",\n\r]/.test(text)) {
      return "\"" + text.replace(/"/g, "\"\"") + "\""
    }
    return text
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
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8" })
    const url = URL.createObjectURL(blob)
    const a = document.createElement("a")
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }

  function renderPoListTable(container, poList) {
    if (!container || !poList || typeof poList !== "object") return

    const detailsInitial = Array.isArray(poList.poDetails) ? poList.poDetails : []
    const detailsAll = Array.isArray(poList.poDetailsAll) ? poList.poDetailsAll : []
    const details = detailsAll.length ? detailsAll : detailsInitial
    if (!details.length) {
      const emptyWrap = document.createElement("div")
      emptyWrap.className = "answer-section project-list-holder"
      const heading = document.createElement("h3")
      heading.textContent = "PO Records"
      const emptyText = document.createElement("div")
      emptyText.className = "project-list-empty"
      emptyText.textContent = "No PO records found."
      emptyWrap.appendChild(heading)
      emptyWrap.appendChild(emptyText)
      container.appendChild(emptyWrap)
      return
    }

    const totalRecords = Number(poList.totalRecords)
    const totalIsFinite = Number.isFinite(totalRecords) && totalRecords >= 0
    const displayRecords = Number(poList.displayRecords)
    const safeDisplayRecords = Number.isFinite(displayRecords) && displayRecords > 0
      ? Math.floor(displayRecords)
      : DEFAULT_INITIAL_DISPLAY_LIMIT
    const initialDisplayLimit = Math.max(1, Math.min(details.length, safeDisplayRecords, DEFAULT_INITIAL_DISPLAY_LIMIT))
    const loadMoreStepRaw = Number(poList.load_more_step)
    const loadMoreStep = Number.isFinite(loadMoreStepRaw) && loadMoreStepRaw > 0
      ? Math.floor(loadMoreStepRaw)
      : DEFAULT_LOAD_MORE_STEP

    const hiddenColumns = new Set(["Projects (No : Name)", "Projects"])
    const preferredColumns = [
      "PO Pending Report Item ID",
      "Catalog No",
      "Description",
      "Make",
      "Pending Qty",
      "Due Date",
      "Vendor Confirmation Data",
      "PO No",
      "PO Date",
      "PO Status",
      "PO Qty",
      "Supplier",
      "Project No",
      "Project Name",
      "Project Status",
      "PO Amount",
      "Value ($)",
      "Status",
      "Expected Delivery Date",
    ]
    const columnSet = new Set()
    for (let i = 0; i < details.length; i++) {
      const row = details[i]
      if (!row || typeof row !== "object") continue
      Object.keys(row).forEach((k) => {
        if (!hiddenColumns.has(k)) columnSet.add(k)
      })
    }
    // Always show Vendor Confirmation Data (maps from API vendor_ack_data), even when all null.
    columnSet.add("Vendor Confirmation Data")
    const columns = preferredColumns.filter((k) => columnSet.has(k))
    const remainingColumns = Array.from(columnSet).filter((k) => columns.indexOf(k) === -1)
    columns.push.apply(columns, remainingColumns)
    function poAmountColumnHasData(col) {
      if (col !== "PO Amount" && col !== "Value ($)") return true
      return details.some(function (row) {
        const v = row && row[col]
        return v != null && String(v).trim() !== "" && String(v).trim() !== "-"
      })
    }
    const visibleColumns = columns.filter(poAmountColumnHasData)
    const vendorConfirmCol = "Vendor Confirmation Data"

    function valueForColumn(row, col) {
      if (col === "PO Date" || col === "Due Date" || col === "Expected Delivery Date") return toDate(row && row[col])
      if (col === "PO Amount" || col === "Value ($)") return toCost(row && row[col])
      if (col === "Vendor Confirmation Data") return formatVendorConfirmationData(row && row[col], row)
      return toText(row && row[col])
    }

    const effectiveWidths = poGridWidthsForColumns(visibleColumns, details, valueForColumn)
    const gridTemplate = window.ChatbotTableUi && typeof window.ChatbotTableUi.buildFixedGridTemplate === "function"
      ? window.ChatbotTableUi.buildFixedGridTemplate(visibleColumns, effectiveWidths, 96)
      : visibleColumns.map(function (col) {
          return (effectiveWidths[col] || 96) + "px"
        }).join(" ")
    const tableMinWidthPx = window.ChatbotTableUi && typeof window.ChatbotTableUi.tableMinWidthPx === "function"
      ? window.ChatbotTableUi.tableMinWidthPx(visibleColumns, effectiveWidths, 96, 6)
      : visibleColumns.reduce(function (sum, col) {
          return sum + (effectiveWidths[col] || 96)
        }, 0)

    const wrap = document.createElement("div")
    wrap.className = "answer-section project-list-holder po-list-holder"

    const heading = document.createElement("h3")
    heading.textContent = "PO Records"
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
        const csvRows = details.map((r) => visibleColumns.map((col) => valueForColumn(r, col)))
        const headers = visibleColumns.map(poColumnLabel)
        if (window.ChatbotTableUi && typeof window.ChatbotTableUi.downloadCsv === "function") {
          window.ChatbotTableUi.downloadCsv("po-records.csv", headers, csvRows)
        } else {
          downloadCsv("po-records.csv", headers, csvRows)
        }
      } catch (err) {
        console.error("PO CSV export failed", err)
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
    headerRow.innerHTML = ""
    visibleColumns.forEach(function (col) {
      appendPoHeaderCell(headerRow, col, vendorConfirmCol)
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
    let visibleCount = Math.min(initialDisplayLimit, rowCap)
    function syncPoListScrollMode() {
      if (visibleCount > 10) {
        scroll.classList.add("project-list-scroll--many-rows")
      } else {
        scroll.classList.remove("project-list-scroll--many-rows")
      }
    }
    function renderRows() {
      rowsHost.innerHTML = ""
      for (let i = 0; i < visibleCount; i++) {
        const r = details[i] || {}
        const row = document.createElement("div")
        row.className = "project-list-row po-list-row"
        if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
          window.ChatbotTableUi.markRowGroup(row)
        } else {
          row.style.display = "contents"
        }
        const values = visibleColumns.map((col) => valueForColumn(r, col))
        const zebraSuffix = i % 2 === 1 ? " project-list-cell--zebra" : ""
        values.forEach((v, idx) => {
          const cell = document.createElement("div")
          const colName = visibleColumns[idx]
          const isAmount = colName === "PO Amount" || colName === "Value ($)"
          const isStatus = colName === "Status"
          const isVendorConfirm = colName === vendorConfirmCol
          cell.className = "project-list-cell" + zebraSuffix
            + (isAmount ? " project-list-cell--quoted" : "")
            + (isStatus ? " project-list-cell--status" : "")
            + (isVendorConfirm ? " project-list-cell--vendor-confirm" : "")
            + (PO_PENDING_FULL_DISPLAY_COLUMNS.has(colName) ? " project-list-cell--po-full" : "")
          if (PO_PENDING_FULL_DISPLAY_COLUMNS.has(colName)) {
            cell.textContent = v
          } else if (PO_PENDING_ELLIPSIS_HOVER_COLUMNS.has(colName)) {
            fillPoPendingEllipsisCell(cell, v)
          } else if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillCell === "function") {
            window.ChatbotTableUi.fillCell(cell, v, colName)
          } else {
            cell.textContent = v
          }
          row.appendChild(cell)
        })
        rowsHost.appendChild(row)
      }
    }
    renderRows()
    syncPoListScrollMode()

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
        syncPoListScrollMode()
        loadMoreWrap.remove()
      }
      loadMoreWrap.appendChild(counterEl)
      loadMoreWrap.appendChild(loadMoreBtn)
      wrap.appendChild(loadMoreWrap)
    }

    container.appendChild(wrap)
  }

  function maybeAttachCreatePoCta() {
    return
  }

  window.ChatbotPO = Object.assign({}, window.ChatbotPO || {}, {
    renderPoListTable,
    maybeAttachCreatePoCta,
  })
})()
