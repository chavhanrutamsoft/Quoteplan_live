    /* ================================================================
      QUOTEPLAN AI ASSISTANT - CREATE PROJECT INLINE UI
      Separate module: detection, CTA, form, payload & API call.
      ================================================================ */

      ;(function () {
        // Temporarily disabled on live until QuotePlan copy API is ready.
        const COPY_PROJECT_ENABLED = false
        const COPY_PROJECT_UNAVAILABLE_MESSAGE =
          "Copy and Create Project is coming soon! We are finishing the final setup for this feature on your instance. " +
          "For now, you can create a new project from scratch — say \"create project\" or choose Create Project from the menu."

        function isCopyProjectEnabled() {
          return COPY_PROJECT_ENABLED
        }

        function getCopyProjectUnavailableMessage() {
          return COPY_PROJECT_UNAVAILABLE_MESSAGE
        }

        function collectTextFromData(data) {
          if (!data || typeof data !== "object") return ""
          const parts = []
          if (data.answer) parts.push(String(data.answer))
          if (data.short) parts.push(String(data.short))
          if (Array.isArray(data.steps)) parts.push(data.steps.join(" "))
          if (data.follow_up) parts.push(String(data.follow_up))
          return parts.join(" ").toLowerCase()
        }
    
        function isProjectCreateReply(data) {
          const txt = collectTextFromData(data)
          if (!txt) return false
          const KEYWORDS = [
            "create project",
            "new project",
            "project creation",
            "how to create project",
            "create a project",
          ]
          return KEYWORDS.some((k) => txt.indexOf(k) !== -1)
        }
    
        function normalizeCustomerName(value) {
          const raw = String(value || "").trim()
          if (!raw) return ""
          // Convert "Customer Name (1234)" to "Customer Name" before API submit.
          return raw.replace(/\s+\(([A-Za-z0-9_-]+)\)\s*$/, "").trim()
        }

        const CHATBOT_LAST_PROJECT_NO_KEY = "quoteplan_chatbot_last_project_no"

        function readLastChatbotProjectNo() {
          try {
            return String(localStorage.getItem(CHATBOT_LAST_PROJECT_NO_KEY) || "").trim()
          } catch (_) {
            return ""
          }
        }

        function saveLastChatbotProjectNo(projectNo) {
          const value = String(projectNo || "").trim()
          if (!value) return
          try {
            localStorage.setItem(CHATBOT_LAST_PROJECT_NO_KEY, value)
          } catch (_) {}
        }

        function generateChatbotProjectNo() {
          const prev = readLastChatbotProjectNo()
          const m = /^([A-Za-z]{1,12})-(\d+)-(\d+)$/.exec(prev)
          const prefix = "AI"
          const ts = Math.floor(Date.now() / 1000)
          let suffix = Math.floor(1000 + Math.random() * 9000)
          if (m && String(m[1]).toUpperCase() === prefix) {
            const lastSuffix = parseInt(m[3], 10)
            if (Number.isFinite(lastSuffix)) {
              suffix = lastSuffix + 1
              if (suffix > 9999) suffix = 1000
              if (suffix < 1000) suffix = 1000
            }
          }
          return prefix + "-" + ts + "-" + suffix
        }
    
        function buildProjectPayloadFromForm(form) {
          const errors = []
          const name = (form.querySelector('[name="name"]')?.value || "").trim()
          const customerName = normalizeCustomerName(
            (form.querySelector('[name="customer_name"]')?.value || "").trim()
          )
          const domainEl = document.getElementById("domain_chatbot")
          const domain_chatbot =
            (domainEl && domainEl.value) ||
            (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) ||
            ""
          const apiKeyEl = document.getElementById("api_key_chatbot")
          const api_key_chatbot =
            (apiKeyEl && apiKeyEl.value) ||
            (typeof window !== "undefined" && window.QUOTEPLAN_API_KEY_CHATBOT) ||
            ""
          // Get username from same source as main chatbot (username_chatbot field / global)
          const userEl = document.getElementById("username_chatbot")
          const username_chatbot =
            (userEl && userEl.value) ||
            (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) ||
            ""
    
          if (!name) errors.push("Project Name is required.")
          if (!customerName) errors.push("Customer Name is required.")
    
          if (errors.length) {
            return { ok: false, errors }
          }
    
          const payload = {
            name: name,
            customer_name: customerName,
            project_no: generateChatbotProjectNo(),
            domain_chatbot: (domain_chatbot || "").trim(),
            // Pass through user name from widget so backend can forward to QuotePlan
            user_name: (username_chatbot || "").trim(),
            username_chatbot: (username_chatbot || "").trim(),
            api_key_chatbot: (api_key_chatbot || "").trim(),
            // Additional fields may be added later if backend requires them
          }
    
          return { ok: true, payload }
        }
    
        function resolveApiBaseUrl() {
          // Prefer the API host used by the main chatbot (set in chatbot_view.php / index.html).
          // This avoids accidentally calling the PHP site at quoteplan.net/Chatbot/* for /api/*.
          try {
            if (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_API_URL) {
              return new URL(String(window.QUOTEPLAN_CHATBOT_API_URL)).origin
            }
          } catch (_) {}
          return (typeof window !== "undefined" && window.location && window.location.origin) ? window.location.origin : ""
        }
    
        const API_BASE_URL = resolveApiBaseUrl()
        const BACKEND_PROJECT_API_URL = API_BASE_URL + "/api/project"
        const BACKEND_PROJECT_COPY_API_URL = API_BASE_URL + "/api/project/copy"
        const BACKEND_CUSTOMERS_API_URL = API_BASE_URL + "/api/customers"
        const BACKEND_PROJECTS_API_URL = API_BASE_URL + "/api/projects"
        const BACKEND_PROJECT_GRAPHS_API_URL = API_BASE_URL + "/api/project/graphs"
        const PROJECT_GRAPH_STATUSES = [
          "active",
          "quotation",
          "complete",
          "lost_order",
          "hold",
          "cancelled",
          "enquiry",
        ]
    
        // Some QuotePlan pages (project/BOM) load `project.js` which defines `saveNOpenBOM`.
        // When chatbot widget runs on a page where `project.js` is not already loaded,
        // we dynamically load it from a few likely locations, then open the BOM.
        let _quoteplanProjectJsLoadPromise = null
        function _getBomOpenState() {
          if (typeof window === "undefined") {
            return {
              inProgress: false,
              lastProjectId: 0,
              lastOpenedAt: 0,
              activePromise: null,
            }
          }
          if (!window.__chatbotBomOpenState || typeof window.__chatbotBomOpenState !== "object") {
            window.__chatbotBomOpenState = {
              inProgress: false,
              lastProjectId: 0,
              lastOpenedAt: 0,
              activePromise: null,
            }
          }
          return window.__chatbotBomOpenState
        }
    
        function getChatbotAuthQueryString() {
          const domain =
            (document.getElementById("domain_chatbot") &&
              document.getElementById("domain_chatbot").value) ||
            (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) ||
            ""
          const username =
            (document.getElementById("username_chatbot") &&
              document.getElementById("username_chatbot").value) ||
            (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) ||
            ""
          const apiKey =
            (document.getElementById("api_key_chatbot") &&
              document.getElementById("api_key_chatbot").value) ||
            (typeof window !== "undefined" && window.QUOTEPLAN_API_KEY_CHATBOT) ||
            ""
          const params = new URLSearchParams()
          if (domain) params.set("domain_chatbot", domain)
          if (username) params.set("username_chatbot", username)
          if (apiKey) params.set("api_key_chatbot", apiKey)
          const qs = params.toString()
          return qs ? ("?" + qs) : ""
        }
    
        function _getQuoteplanInstanceLikeFolder() {
          try {
            const raw =
              (typeof window !== "undefined" && (window.QUOTEPLAN_DOMAIN_CHATBOT || window.QUOTEPLAN_DOMAIN)) ||
              ""
            const s = String(raw).trim()
            // We only accept folder-like values to avoid treating hostnames as instance folders.
            return /^[A-Za-z0-9_-]+$/.test(s) ? s : ""
          } catch (_) {
            return ""
          }
        }
    
        function _quoteplanBaseUrls() {
          const urls = []
          const primary = String(
            (typeof window !== "undefined" && window.QUOTEPLAN_BASE_URL) ||
              (window.CHATBOT_ENV && window.CHATBOT_ENV.quoteplan_base_url) ||
              ""
          ).replace(/\/$/, "")
          if (primary) urls.push(primary)
          const fallbacks = Array.isArray(window.QUOTEPLAN_FALLBACK_URLS)
            ? window.QUOTEPLAN_FALLBACK_URLS
            : (window.CHATBOT_ENV && window.CHATBOT_ENV.quoteplan_fallback_urls) || []
          fallbacks.forEach((u) => {
            const x = String(u || "").replace(/\/$/, "")
            if (x && !urls.includes(x)) urls.push(x)
          })
          if (!urls.length) urls.push("https://quoteplan.net")
          return urls
        }
    
        function _candidateQuoteplanProjectJsUrls() {
          const inst = _getQuoteplanInstanceLikeFolder()
          // Candidate locations for QuotePlan `project.js` (defines `saveNOpenBOM`).
          // Preferred path is `/js/do_not_upload/project.js`.
          const candidates = []
          for (const base of _quoteplanBaseUrls()) {
            if (inst) {
              candidates.push(`${base}/${inst}/js/do_not_upload/project.js`)
              candidates.push(`${base}/${inst}/quoteplan/js/do_not_upload/project.js`)
            }
            candidates.push(`${base}/js/do_not_upload/project.js`)
            candidates.push(`${base}/quoteplan/js/do_not_upload/project.js`)
          }
    
          // De-duplicate while preserving order.
          const seen = new Set()
          return candidates.filter((u) => {
            if (!u) return false
            if (seen.has(u)) return false
            seen.add(u)
            return true
          })
        }
    
        function _loadScriptOnce(src) {
          return new Promise((resolve, reject) => {
            try {
              if (!src) return resolve(false)
    
              // If script tag already exists with same src, assume it's loading/loaded.
              const existing = document.querySelector(`script[src="${src}"]`)
              if (existing) {
                // Give a brief moment for the script to finish evaluating.
                setTimeout(() => resolve(true), 250)
                return
              }
    
              const s = document.createElement("script")
              s.type = "text/javascript"
              s.src = src
              s.async = false
              s.onload = function () {
                resolve(true)
              }
              s.onerror = function () {
                reject(new Error(`Failed to load: ${src}`))
              }
              document.head.appendChild(s)
            } catch (e) {
              reject(e)
            }
          })
        }
    
        async function ensureQuoteplanProjectJsLoaded() {
          // We will call `window.loadSpreadsheetBOM` directly to open the BOM.
          const hasLoadSpreadsheetBOM =
            typeof window !== "undefined" && typeof window.loadSpreadsheetBOM === "function"
          if (hasLoadSpreadsheetBOM) return true
    
          if (_quoteplanProjectJsLoadPromise) return _quoteplanProjectJsLoadPromise
    
          _quoteplanProjectJsLoadPromise = (async function () {
            const urls = _candidateQuoteplanProjectJsUrls()
            for (let i = 0; i < urls.length; i++) {
              if (
                typeof window !== "undefined" &&
                typeof window.loadSpreadsheetBOM === "function"
              )
                return true
              try {
                await _loadScriptOnce(urls[i])
              } catch (_) {
                // keep trying next candidate
              }
            }
    
            return (
              typeof window !== "undefined" &&
              typeof window.loadSpreadsheetBOM === "function"
            )
          })()
    
          return _quoteplanProjectJsLoadPromise
        }

        function openCopiedProjectBomSafely(projectId, copiedProjectName, copyFromProjectId) {
          if (!Number.isFinite(projectId) || projectId <= 0) {
            throw new Error("Invalid project id for BOM open.")
          }

          const state = _getBomOpenState()

          // Ignore accidental duplicate opens for the same project within a short window.
          const now = Date.now()
          if (
            state.inProgress ||
            (state.lastProjectId === projectId && now - state.lastOpenedAt < 8000)
          ) {
            if (state.activePromise) return state.activePromise
            return Promise.resolve(false)
          }

          state.inProgress = true
          state.lastProjectId = projectId
          state.lastOpenedAt = now

          function _safeDisposeBomUi() {
            try {
              if (typeof window !== "undefined") {
                if (window.designer && typeof window.designer.dispose === "function") {
                  try { window.designer.dispose() } catch (_) {}
                }
                if (window.spreadDesigner && typeof window.spreadDesigner.dispose === "function") {
                  try { window.spreadDesigner.dispose() } catch (_) {}
                }
                if (window.spread && typeof window.spread.destroy === "function") {
                  try { window.spread.destroy() } catch (_) {}
                }
              }
            } catch (_) {}
          }

          state.activePromise = Promise.resolve().then(function () {
            if (Number.isFinite(copyFromProjectId) && copyFromProjectId > 0) {
              let copiedProjectNode = document.getElementById("copied-project-id")
              if (!copiedProjectNode) {
                copiedProjectNode = document.createElement("span")
                copiedProjectNode.id = "copied-project-id"
                copiedProjectNode.style.display = "none"
                document.body.appendChild(copiedProjectNode)
              }
              copiedProjectNode.textContent = String(copyFromProjectId)
            }

            if (typeof window.project_bom_copy === "function") {
              window.project_bom_copy(projectId, copiedProjectName || "")
            }

            // This flow already copied server-side via chatbot API.
            // Open BOM in normal mode instead of triggering legacy "copybomFromProject"
            // path, which can cause invalid-format loops in designer init.
            if (typeof window.loadSpreadsheetBOM === "function") {
              _safeDisposeBomUi()
              window.loadSpreadsheetBOM(projectId, "BOM")
            } else if (typeof window.saveNOpenBOM === "function") {
              window.saveNOpenBOM(projectId)
            } else {
              throw new Error("BOM loader not available")
            }
            return true
          }).finally(function () {
            setTimeout(function () {
              state.inProgress = false
              state.activePromise = null
            }, 2500)
          })

          return state.activePromise
        }
    
        async function createProjectViaApi(payload) {
          const res = await fetch(BACKEND_PROJECT_API_URL, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          })
    
          if (!res.ok) {
            let msg = ""
            try {
              msg = await res.text()
            } catch (_) {
              msg = ""
            }
            throw new Error(msg || "Project create API failed.")
          }
    
          let data = null
          try {
            data = await res.json()
          } catch (_) {
            data = null
          }
          return data
        }
    
        async function copyProjectViaApi(payload) {
          if (!COPY_PROJECT_ENABLED) {
            throw new Error(COPY_PROJECT_UNAVAILABLE_MESSAGE)
          }
          const res = await fetch(BACKEND_PROJECT_COPY_API_URL, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          })
    
          if (!res.ok) {
            let msg = ""
            try {
              msg = await res.text()
            } catch (_) {
              msg = ""
            }
            throw new Error(msg || "Copy and Create Project API failed.")
          }
    
          let data = null
          try {
            data = await res.json()
          } catch (_) {
            data = null
          }
          return data
        }
    
        async function fetchCustomersViaApi() {
          const res = await fetch(BACKEND_CUSTOMERS_API_URL + getChatbotAuthQueryString(), { method: "GET" })
          if (!res.ok) {
            let msg = ""
            try {
              msg = await res.text()
            } catch (_) {
              msg = ""
            }
            // Try to surface {"detail":"..."} from FastAPI
            let detail = ""
            try {
              const parsed = msg ? JSON.parse(msg) : null
              detail = (parsed && (parsed.detail || parsed.message)) || ""
            } catch (_) {
              detail = ""
            }
            const errText = (detail || msg || "").toString().trim()
            throw new Error(errText || "Customer list API failed.")
          }
          let data = null
          try {
            data = await res.json()
          } catch (_) {
            data = null
          }
          const customers = (data && data.customers) || []
          if (!Array.isArray(customers)) return []
          return customers
        }
    
        async function fetchProjectsViaApi() {
          const res = await fetch(BACKEND_PROJECTS_API_URL + getChatbotAuthQueryString(), { method: "GET" })
          if (!res.ok) {
            let msg = ""
            try {
              msg = await res.text()
            } catch (_) {
              msg = ""
            }
            let detail = ""
            try {
              const parsed = msg ? JSON.parse(msg) : null
              detail = (parsed && (parsed.detail || parsed.message)) || ""
            } catch (_) {
              detail = ""
            }
            const errText = (detail || msg || "").toString().trim()
            throw new Error(errText || "Project list API failed.")
          }
          let data = null
          try {
            data = await res.json()
          } catch (_) {
            data = null
          }
          const projects = (data && data.projects) || []
          if (!Array.isArray(projects)) return []
          return projects
        }
    
        async function fetchProjectGraphsViaApi(payload) {
          const res = await fetch(BACKEND_PROJECT_GRAPHS_API_URL, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          })
          if (!res.ok) {
            let msg = ""
            try {
              msg = await res.text()
            } catch (_) {
              msg = ""
            }
            let detail = ""
            try {
              const parsed = msg ? JSON.parse(msg) : null
              detail = (parsed && (parsed.detail || parsed.message)) || ""
            } catch (_) {
              detail = ""
            }
            const errText = (detail || msg || "").toString().trim()
            throw new Error(errText || "Project Graphs API failed.")
          }
          let data = null
          try {
            data = await res.json()
          } catch (_) {
            data = null
          }
          return data
        }
    
        const PIE_STATUS_COLORS = {
          active: "#22c55e",
          quotation: "#0ea5e9",
          complete: "#6366f1",
          lost_order: "#64748b",
          hold: "#f59e0b",
          cancelled: "#ef4444",
          enquiry: "#a855f7",
        }
    
        function labelToStatusKey(label) {
          const raw = String(label || "").trim().toLowerCase()
          if (!raw) return null
          const underscored = raw.replace(/\s+/g, "_")
          if (PROJECT_GRAPH_STATUSES.indexOf(underscored) !== -1) return underscored
          for (let i = 0; i < PROJECT_GRAPH_STATUSES.length; i++) {
            const s = PROJECT_GRAPH_STATUSES[i]
            const pretty = s.replace(/_/g, " ")
            if (raw === pretty) return s
          }
          return null
        }
    
        function roundPct(n) {
          const x = Number(n)
          if (!Number.isFinite(x)) return 0
          return Math.round(x * 100) / 100
        }
    
        function prettyStatusFromKey(key) {
          const k = String(key || "").trim().toLowerCase().replace(/_/g, " ")
          if (!k) return ""
          return k.charAt(0).toUpperCase() + k.slice(1)
        }
    
        /**
         * Donut pie (all statuses) + legend with counts and % of total.
         * Uses API fields total_projects, status_percentages, requested_status_percentage when present.
         */
        function renderProjectPieChart(container, data, opts) {
          opts = opts || {}
          if (!container) return
          container.innerHTML = ""
    
          const root = document.createElement("div")
          root.className = "project-pie-chart"
    
          const series = (data && Array.isArray(data.series)) ? data.series : []
          const safeSeries = series
            .map((it) => {
              const label = (it && it.label ? String(it.label) : "").trim()
              const value = Number(it && it.value)
              if (!label || !Number.isFinite(value) || value < 0) return null
              return { label, value }
            })
            .filter(Boolean)
    
          const sumSeries = safeSeries.reduce((acc, it) => acc + it.value, 0)
          const totalFromApi = Number(data && data.total_projects)
          const totalProjects =
            Number.isFinite(totalFromApi) && totalFromApi >= 0 ? Math.floor(totalFromApi) : sumSeries
    
          const selectedKey = String(
            (data && data.status) || opts.selectedStatus || "",
          )
            .trim()
            .toLowerCase()
    
          const selectedCountRaw = Number(data && data.count)
          let selectedCount = Number.isFinite(selectedCountRaw) && selectedCountRaw >= 0 ? Math.floor(selectedCountRaw) : 0
          if (selectedKey && selectedCount <= 0 && safeSeries.length) {
            const selectedSeries = safeSeries.find((it) => (labelToStatusKey(it.label) || "") === selectedKey)
            if (selectedSeries && Number.isFinite(selectedSeries.value) && selectedSeries.value >= 0) {
              selectedCount = Math.floor(selectedSeries.value)
            }
          }
          const centerCount = selectedKey ? selectedCount : totalProjects
          const remainingCount = Math.max(0, totalProjects - selectedCount)
          const pieSlices = selectedKey
            ? [
                { key: selectedKey, label: prettyStatusFromKey(selectedKey), value: selectedCount },
                { key: "remaining", label: "Remaining", value: remainingCount },
              ].filter((it) => it.value > 0)
            : safeSeries
                .map((it) => ({ key: labelToStatusKey(it.label) || "", label: it.label, value: it.value }))
                .filter((it) => it.value > 0)
          let cumulative = 0
          const gradientParts = []
          pieSlices.forEach((it) => {
            const key = it.key || ""
            const color = key === "remaining" ? "#cbd5e1" : (PIE_STATUS_COLORS[key] || "#94a3b8")
            const slicePct = totalProjects > 0 ? (it.value / totalProjects) * 100 : 0
            const start = cumulative
            cumulative += slicePct
            gradientParts.push(`${color} ${start.toFixed(4)}% ${cumulative.toFixed(4)}%`)
          })
    
          const layout = document.createElement("div")
          layout.className = "project-pie-layout"
    
          const pieWrap = document.createElement("div")
          pieWrap.className = "project-pie-wrap"
    
          const ring = document.createElement("div")
          ring.className = "project-pie-ring"
          ring.setAttribute("role", "img")
          ring.setAttribute("aria-label", "Project counts by status")
          if (gradientParts.length && totalProjects > 0) {
            ring.style.background = "conic-gradient(" + gradientParts.join(", ") + ")"
          } else {
            ring.style.background = "#e2e8f0"
          }
    
          const hole = document.createElement("div")
          hole.className = "project-pie-hole"
          const selectedLabelEl = document.createElement("span")
          selectedLabelEl.className = "project-pie-total-label"
          selectedLabelEl.textContent = selectedKey ? prettyStatusFromKey(selectedKey) : "Projects"
          const selectedValEl = document.createElement("span")
          selectedValEl.className = "project-pie-total-value"
          selectedValEl.textContent = String(centerCount)
          hole.appendChild(selectedLabelEl)
          hole.appendChild(selectedValEl)
    
          pieWrap.appendChild(ring)
          pieWrap.appendChild(hole)
    
          const legend = document.createElement("ul")
          legend.className = "project-pie-legend"
    
          let legendRows = []
          if (selectedKey) {
            legendRows = [
              {
                status: selectedKey,
                label: prettyStatusFromKey(selectedKey),
                count: selectedCount,
                percentage: roundPct(totalProjects > 0 ? (selectedCount / totalProjects) * 100 : 0),
              },
            ]
          } else {
            legendRows = safeSeries.map((it) => {
              const st = labelToStatusKey(it.label) || ""
              return {
                status: st,
                label: it.label,
                count: it.value,
                percentage: roundPct(totalProjects > 0 ? (it.value / totalProjects) * 100 : 0),
              }
            })
          }
    
          legendRows.forEach((row) => {
            const li = document.createElement("li")
            li.className = "project-pie-legend-item"
            if (row.status && row.status === selectedKey) {
              li.classList.add("is-selected")
            }
            const swatch = document.createElement("span")
            swatch.className = "project-pie-swatch"
            swatch.style.background = PIE_STATUS_COLORS[row.status] || "#94a3b8"
            const text = document.createElement("span")
            text.className = "project-pie-legend-text"
            text.textContent = row.label + ": " + row.count + " (" + row.percentage + "%)"
            li.appendChild(swatch)
            li.appendChild(text)
            legend.appendChild(li)
          })
    
          layout.appendChild(pieWrap)
          layout.appendChild(legend)
          root.appendChild(layout)
    
          if (selectedKey) {
            const hl = document.createElement("div")
            hl.className = "project-pie-highlight"
            let pctOfTotal = roundPct(data && data.requested_status_percentage)
            if (!Number.isFinite(pctOfTotal) && totalProjects > 0) {
              pctOfTotal = roundPct((selectedCount / totalProjects) * 100)
            }
            const prettySel = prettyStatusFromKey(selectedKey)
            hl.textContent =
              prettySel +
              ": " +
              selectedCount +
              " project" +
              (selectedCount === 1 ? "" : "s") +
              (Number.isFinite(pctOfTotal) ? " — " + pctOfTotal + "% of total" : "")
            root.appendChild(hl)
          }
    
          container.appendChild(root)
        }
    
        function renderProjectGraphsForm(container) {
          if (!container) return
          const existing = container.querySelector(".project-graphs-form")
          if (existing) return existing
    
          const wrap = document.createElement("div")
          wrap.className = "answer-section project-graphs-form"
    
          const title = document.createElement("h3")
          title.textContent = "Project Graphs"
          wrap.appendChild(title)
    
          const intro = document.createElement("p")
          intro.className = "project-form-intro"
          intro.textContent = "Select status and optional date range to view project count and graph."
          wrap.appendChild(intro)
    
          const form = document.createElement("form")
          form.setAttribute("novalidate", "novalidate")
          const optionsHtml = PROJECT_GRAPH_STATUSES
            .map((s) => `<option value="${s}">${s}</option>`)
            .join("")
          form.innerHTML =
            '<div class="project-row">' +
            '  <label class="project-label">Status <span class="project-required">*</span></label>' +
            '  <select name="status" class="project-input">' + optionsHtml + "</select>" +
            "</div>" +
            '<div class="project-row project-row-inline">' +
            '  <div class="project-col">' +
            '    <label class="project-label">From Date</label>' +
            '    <input type="date" name="date_from" class="project-input" />' +
            "  </div>" +
            '  <div class="project-col">' +
            '    <label class="project-label">To Date</label>' +
            '    <input type="date" name="date_to" class="project-input" />' +
            "  </div>" +
            "</div>" +
            '<div class="project-actions">' +
            '  <button type="submit" class="project-submit-btn">Show Graph</button>' +
            '  <button type="button" class="project-cancel-btn">Cancel</button>' +
            "</div>" +
            '<div class="project-error" aria-live="polite"></div>' +
            '<div class="project-result project-graph-result project-result--answer-match" aria-live="polite"></div>' +
            '<div class="project-graph-canvas" aria-live="polite"></div>'
          wrap.appendChild(form)
          container.appendChild(wrap)
    
          const errorEl = form.querySelector(".project-error")
          const resultEl = form.querySelector(".project-result")
          const graphEl = form.querySelector(".project-graph-canvas")
          const cancelBtn = form.querySelector(".project-cancel-btn")
          const submitBtn = form.querySelector(".project-submit-btn")
    
          function showError(msg) {
            if (!errorEl) return
            if (!msg) {
              errorEl.textContent = ""
              errorEl.style.display = "none"
              return
            }
            errorEl.textContent = msg
            errorEl.style.display = "block"
          }
    
          function showResult(msg) {
            if (!resultEl) return
            if (!msg) {
              resultEl.textContent = ""
              resultEl.style.display = "none"
              return
            }
            resultEl.textContent = msg
            resultEl.style.display = "block"
          }
    
          form.addEventListener("submit", async function (e) {
            e.preventDefault()
            showError("")
            showResult("")
            if (graphEl) graphEl.innerHTML = ""
    
            const status = (form.querySelector('[name="status"]')?.value || "").trim()
            const dateFrom = (form.querySelector('[name="date_from"]')?.value || "").trim()
            const dateTo = (form.querySelector('[name="date_to"]')?.value || "").trim()
    
            if (!status) {
              showError("Status is required.")
              return
            }
            if ((dateFrom && !dateTo) || (!dateFrom && dateTo)) {
              showError("Please provide both From Date and To Date.")
              return
            }
            if (dateFrom && dateTo && dateFrom > dateTo) {
              showError("From Date cannot be greater than To Date.")
              return
            } 
    
            const payload = {
              status: status,
              date_from: dateFrom || null,
              date_to: dateTo || null,
              domain_chatbot:
                (document.getElementById("domain_chatbot") &&
                  document.getElementById("domain_chatbot").value) ||
                (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) ||
                "",
              username_chatbot:
                (document.getElementById("username_chatbot") &&
                  document.getElementById("username_chatbot").value) ||
                (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) ||
                "",
              api_key_chatbot:
                (document.getElementById("api_key_chatbot") &&
                  document.getElementById("api_key_chatbot").value) ||
                (typeof window !== "undefined" && window.QUOTEPLAN_API_KEY_CHATBOT) ||
                "",
            }
    
            const oldBtnLabel = submitBtn ? submitBtn.textContent : ""
            if (submitBtn) {
              submitBtn.disabled = true
              submitBtn.textContent = "Loading..."
            }
    
            try {
              const data = await fetchProjectGraphsViaApi(payload)
              const count = Number(data && data.count)
              const safeCount = Number.isFinite(count) && count >= 0 ? count : 0
              const normalizedStatus = String(status || "").trim().replace(/_/g, " ")
              const prettyStatus = normalizedStatus
                ? normalizedStatus.charAt(0).toUpperCase() + normalizedStatus.slice(1)
                : "Projects"
              const dateInfo = data && data.date_from && data.date_to
                ? " between " + data.date_from + " and " + data.date_to
                : ""
              // If backend provided a natural-language answer, show that.
              const answerText =
                (data && typeof data.answer === "string" && data.answer.trim()) || null
              showResult(answerText || safeCount + " " + prettyStatus + " projects" + dateInfo + ".")
              const graphPayload =
                data ||
                {
                  series: [{ label: status.replace(/_/g, " "), value: safeCount }],
                  status: status,
                  count: safeCount,
                  total_projects: safeCount,
                  requested_status_percentage: safeCount > 0 ? 100 : 0,
                }
              renderProjectPieChart(graphEl, graphPayload, { selectedStatus: status })
            } catch (err) {
              showError((err && err.message) || "Could not load project graph.")
            } finally {
              if (submitBtn) {
                submitBtn.disabled = false
                submitBtn.textContent = oldBtnLabel || "Show Graph"
              }
            }
          })
    
          if (cancelBtn) {
            cancelBtn.addEventListener("click", function () {
              wrap.remove()
            })
          }
    
          return wrap
        }
    
        function renderProjectCountsChart(container, projectCounts) {
          if (!container || !projectCounts || typeof projectCounts !== "object") return
          function _downloadTextFile(filename, content, mimeType) {
            const blob = new Blob([content], { type: mimeType || "text/plain;charset=utf-8" })
            const url = URL.createObjectURL(blob)
            const a = document.createElement("a")
            a.href = url
            a.download = filename
            document.body.appendChild(a)
            a.click()
            a.remove()
            URL.revokeObjectURL(url)
          }
          function _downloadCanvasPng(filename, drawRows, colorMode) {
            const rows = Array.isArray(drawRows) ? drawRows : []
            if (!rows.length) return
            const W = 980
            const rowH = 34
            const topPad = 70
            const bottomPad = 24
            const H = topPad + bottomPad + (rows.length * rowH)
            const canvas = document.createElement("canvas")
            canvas.width = W
            canvas.height = H
            const ctx = canvas.getContext("2d")
            if (!ctx) return
            ctx.fillStyle = "#ffffff"
            ctx.fillRect(0, 0, W, H)
            ctx.fillStyle = "#0f172a"
            ctx.font = "600 20px Arial"
            ctx.fillText("Month-wise Project Trend", 24, 36)
            const barX = 210
            const barW = 660
            const labelX = 24
            const valueX = 900
            const max = rows.reduce((m, it) => Math.max(m, Number(it.total || 0)), 0) || 1
            rows.forEach((r, idx) => {
              const y = topPad + idx * rowH
              ctx.fillStyle = "#334155"
              ctx.font = "600 13px Arial"
              ctx.fillText(String(r.label || ""), labelX, y + 14)
              ctx.fillStyle = "#e2e8f0"
              ctx.fillRect(barX, y + 3, barW, 14)
              if (colorMode === "stacked" && r.parts && Array.isArray(r.parts)) {
                let x = barX
                r.parts.forEach((p) => {
                  const pw = Math.max(0, Math.round((Number(p.value || 0) / max) * barW))
                  if (pw <= 0) return
                  ctx.fillStyle = p.color || "#2563eb"
                  ctx.fillRect(x, y + 3, pw, 14)
                  x += pw
                })
              } else {
                const w = Math.max(4, Math.round((Number(r.total || 0) / max) * barW))
                ctx.fillStyle = "#2563eb"
                ctx.fillRect(barX, y + 3, w, 14)
              }
              ctx.fillStyle = "#0f172a"
              ctx.font = "700 12px Arial"
              ctx.textAlign = "right"
              ctx.fillText(String(r.total || 0), valueX, y + 14)
              ctx.textAlign = "left"
            })
            const a = document.createElement("a")
            a.href = canvas.toDataURL("image/png")
            a.download = filename
            document.body.appendChild(a)
            a.click()
            a.remove()
          }
    
          const kind = String(projectCounts.kind || "").trim().toLowerCase()
          if (kind === "project_monthly_stacked_counts" || kind === "project_monthly_counts") {
            const monthItems = Array.isArray(projectCounts.month_items) ? projectCounts.month_items : []
            if (!monthItems.length) return
            const chartWrap = document.createElement("div")
            chartWrap.className = "answer-section project-graphs-form project-inline-count-graph"
            const heading = document.createElement("h3")
            heading.textContent = kind === "project_monthly_stacked_counts"
              ? "Month-wise Status Trend (Stacked)"
              : "Month-wise Project Trend"
            chartWrap.appendChild(heading)
            const actions = document.createElement("div")
            actions.className = "project-graph-export-actions"
            const exportPngBtn = document.createElement("button")
            exportPngBtn.type = "button"
            exportPngBtn.className = "btn btn-secondary"
            exportPngBtn.textContent = "Export PNG"
            const exportCsvBtn = document.createElement("button")
            exportCsvBtn.type = "button"
            exportCsvBtn.className = "chatbot-btn-export-csv"
            exportCsvBtn.textContent = "Export CSV"
            actions.appendChild(exportPngBtn)
            actions.appendChild(exportCsvBtn)
            chartWrap.appendChild(actions)
            const STATUS_COLORS = {
              active: "#2563eb",
              quotation: "#0ea5e9",
              hold: "#f59e0b",
              complete: "#10b981",
              cancelled: "#ef4444",
              enquiry: "#8b5cf6",
              lost_order: "#64748b",
            }
            const graphCanvas = document.createElement("div")
            graphCanvas.className = "project-graph-canvas"
            graphCanvas.style.display = "grid"
            graphCanvas.style.gap = "8px"
            graphCanvas.style.padding = "8px 4px"
            if (kind === "project_monthly_stacked_counts") {
              const legend = document.createElement("div")
              legend.style.display = "flex"
              legend.style.flexWrap = "wrap"
              legend.style.gap = "10px"
              legend.style.marginBottom = "6px"
              const legendStatuses = Array.isArray(projectCounts.statuses) ? projectCounts.statuses : []
              legendStatuses.forEach((s) => {
                const key = String(s || "").trim().toLowerCase()
                if (!key) return
                const chip = document.createElement("span")
                chip.style.display = "inline-flex"
                chip.style.alignItems = "center"
                chip.style.gap = "6px"
                chip.style.fontSize = "12px"
                chip.style.color = "#334155"
                const dot = document.createElement("span")
                dot.style.display = "inline-block"
                dot.style.width = "10px"
                dot.style.height = "10px"
                dot.style.borderRadius = "999px"
                dot.style.background = (STATUS_COLORS[key] || "#94a3b8")
                const txt = document.createElement("span")
                txt.textContent = key.replace(/_/g, " ").replace(/\b\w/g, (m) => m.toUpperCase())
                chip.appendChild(dot)
                chip.appendChild(txt)
                legend.appendChild(chip)
              })
              chartWrap.appendChild(legend)
            }
            chartWrap.appendChild(graphCanvas)
            container.appendChild(chartWrap)
    
            const safeRows = monthItems
              .map((it) => {
                const label = String((it && it.label) || "").trim()
                const total = Number(it && it.count)
                const statusCounts = (it && typeof it.status_counts === "object" && it.status_counts) ? it.status_counts : {}
                if (!label || !Number.isFinite(total) || total < 0) return null
                const parts = Object.keys(statusCounts).map((k) => ({
                  status: String(k || "").trim().toLowerCase(),
                  value: Math.max(0, Math.floor(Number(statusCounts[k] || 0))),
                  color: STATUS_COLORS[String(k || "").trim().toLowerCase()] || "#94a3b8",
                })).filter((p) => p.value > 0)
                return { label, total: Math.floor(total), parts }
              })
              .filter(Boolean)
            if (!safeRows.length) return
            const max = safeRows.reduce((m, it) => Math.max(m, it.total), 0) || 1
    
            safeRows.forEach((row) => {
              const line = document.createElement("div")
              line.style.display = "grid"
              line.style.gridTemplateColumns = "90px 1fr 44px"
              line.style.alignItems = "center"
              line.style.gap = "8px"
              const month = document.createElement("span")
              month.textContent = row.label
              month.style.fontSize = "12px"
              month.style.color = "#334155"
              month.style.fontWeight = "600"
              const host = document.createElement("span")
              host.style.display = "flex"
              host.style.width = "100%"
              host.style.height = "14px"
              host.style.background = "#e2e8f0"
              host.style.borderRadius = "8px"
              host.style.overflow = "hidden"
              if (kind === "project_monthly_stacked_counts" && row.parts.length) {
                row.parts.forEach((p) => {
                  const seg = document.createElement("span")
                  const segPct = Math.max(1, Math.round((p.value / max) * 100))
                  seg.style.display = "flex"
                  seg.style.alignItems = "center"
                  seg.style.justifyContent = "center"
                  seg.style.height = "100%"
                  seg.style.width = segPct + "%"
                  seg.style.minWidth = "20px"
                  seg.style.background = p.color
                  seg.style.fontSize = "9px"
                  seg.style.fontWeight = "700"
                  seg.style.color = "#ffffff"
                  seg.style.lineHeight = "1"
                  seg.style.whiteSpace = "nowrap"
                  seg.style.overflow = "hidden"
                  seg.style.textOverflow = "clip"
                  seg.style.padding = "0 2px"
                  seg.textContent = String(p.value)
                  seg.title = `${p.status.replace(/_/g, " ")}: ${p.value}`
                  host.appendChild(seg)
                })
              } else {
                const bar = document.createElement("span")
                bar.style.display = "flex"
                bar.style.alignItems = "center"
                bar.style.justifyContent = "center"
                bar.style.height = "100%"
                bar.style.width = Math.max(4, Math.round((row.total / max) * 100)) + "%"
                bar.style.background = "linear-gradient(90deg, #2563eb 0%, #0ea5e9 100%)"
                bar.style.color = "#ffffff"
                bar.style.fontSize = "10px"
                bar.style.fontWeight = "700"
                bar.style.padding = "0 2px"
                bar.style.whiteSpace = "nowrap"
                bar.style.overflow = "hidden"
                bar.textContent = String(row.total)
                host.appendChild(bar)
              }
              const val = document.createElement("span")
              val.textContent = String(row.total)
              val.style.fontSize = "12px"
              val.style.fontWeight = "700"
              val.style.color = "#0f172a"
              val.style.textAlign = "right"
              line.appendChild(month)
              line.appendChild(host)
              line.appendChild(val)
              graphCanvas.appendChild(line)
            })
    
            exportCsvBtn.addEventListener("click", function () {
              if (kind === "project_monthly_stacked_counts") {
                const allStatuses = new Set()
                safeRows.forEach((r) => r.parts.forEach((p) => allStatuses.add(p.status)))
                const headers = ["Month", ...Array.from(allStatuses), "Total"]
                const lines = [headers.join(",")]
                safeRows.forEach((r) => {
                  const map = {}
                  r.parts.forEach((p) => { map[p.status] = p.value })
                  const cols = [r.label]
                  Array.from(allStatuses).forEach((s) => cols.push(String(map[s] || 0)))
                  cols.push(String(r.total))
                  lines.push(cols.join(","))
                })
                _downloadTextFile("project-monthly-stacked.csv", lines.join("\n"), "text/csv;charset=utf-8")
              } else {
                const lines = ["Month,Count"]
                safeRows.forEach((r) => lines.push(`${r.label},${r.total}`))
                _downloadTextFile("project-monthly-counts.csv", lines.join("\n"), "text/csv;charset=utf-8")
              }
            })
            exportPngBtn.addEventListener("click", function () {
              _downloadCanvasPng(
                kind === "project_monthly_stacked_counts" ? "project-monthly-stacked.png" : "project-monthly-counts.png",
                safeRows,
                kind === "project_monthly_stacked_counts" ? "stacked" : "single",
              )
            })
            return
          }
          const items = Array.isArray(projectCounts.items) ? projectCounts.items : []
          const showChart = Boolean(projectCounts.show_chart)
          const chartStyle = String(projectCounts.chart_style || "").trim().toLowerCase()
          const statusPercentages = Array.isArray(projectCounts.status_percentages)
            ? projectCounts.status_percentages
            : []
          const apiSeries = Array.isArray(projectCounts.series) ? projectCounts.series : []
          const singleStatusSlice = Boolean(
            (showChart || chartStyle === "pie_focus") &&
            items.length === 1 &&
            (projectCounts.status || (items[0] && items[0].status)) &&
            (projectCounts.count != null || projectCounts.total_projects != null)
          )
          const wantsChart = Boolean(
            showChart ||
            chartStyle === "pie_focus" ||
            (chartStyle === "distribution" && items.length >= 2) ||
            singleStatusSlice
          )
          if (!wantsChart && items.length < 2 && statusPercentages.length < 2 && apiSeries.length < 2) return
          const totalRaw = Number(projectCounts.total_projects)
          const total = Number.isFinite(totalRaw) && totalRaw >= 0
            ? Math.floor(totalRaw)
            : items.reduce((acc, it) => {
                const n = Number(it && it.count)
                return acc + (Number.isFinite(n) && n >= 0 ? Math.floor(n) : 0)
              }, 0)
    
          const chartWrap = document.createElement("div")
          chartWrap.className = "answer-section project-graphs-form project-inline-count-graph"
          const heading = document.createElement("h3")
          heading.textContent = chartStyle === "pie_focus" ? "Project Pie Chart" : "Project Graph"
          chartWrap.appendChild(heading)
          const graphCanvas = document.createElement("div")
          graphCanvas.className = "project-graph-canvas"
          chartWrap.appendChild(graphCanvas)
          container.appendChild(chartWrap)
    
          let series = items
            .map((it) => {
              const label = String((it && (it.label || it.status)) || "").trim()
              const value = Number(it && it.count)
              if (!label || !Number.isFinite(value) || value < 0) return null
              return { label, value: Math.floor(value) }
            })
            .filter(Boolean)
          if (series.length < 2 && apiSeries.length) {
            series = apiSeries
              .map((it) => {
                const label = String((it && it.label) || "").trim()
                const value = Number(it && it.value)
                if (!label || !Number.isFinite(value) || value < 0) return null
                return { label, value: Math.floor(value) }
              })
              .filter(Boolean)
          } else if (series.length < 2 && statusPercentages.length) {
            series = statusPercentages
              .map((it) => {
                const label = String((it && (it.label || it.status)) || "").trim()
                const value = Number(it && it.count)
                if (!label || !Number.isFinite(value) || value < 0) return null
                return { label, value: Math.floor(value) }
              })
              .filter((it) => it && it.value > 0)
          }
          if (!series.length) return
    
          const selectedStatus =
            chartStyle === "pie_focus" || singleStatusSlice
              ? String(projectCounts.status || (items[0] && items[0].status) || "").trim().toLowerCase()
              : ""
          const selectedCountRaw = Number(projectCounts.count)
          const selectedCount =
            Number.isFinite(selectedCountRaw) && selectedCountRaw >= 0
              ? Math.floor(selectedCountRaw)
              : (items[0] && Number.isFinite(Number(items[0].count)) ? Math.floor(Number(items[0].count)) : 0)
    
          renderProjectPieChart(
            graphCanvas,
            {
              total_projects: total,
              series: series,
              status: selectedStatus || undefined,
              count: selectedCount,
              requested_status_percentage: projectCounts.requested_status_percentage,
              status_percentages: statusPercentages,
            },
            { selectedStatus: selectedStatus }
          )
        }
    
        function _qp_table_text(value) {
          if (value === null || value === undefined) return "-"
          const s = String(value).trim()
          if (!s) return "-"
          const lowered = s.toLowerCase()
          if (lowered === "null" || lowered === "undefined") return "-"
          if (s === "0000-00-00" || lowered === "0000-00-00") return "-"
          return s
        }
    
        function _qp_table_date(value) {
          const s = _qp_table_text(value)
          if (s === "-") return "-"
          // Normalize datetime (e.g. "2023-11-21 09:03:01") -> "2023-11-21"
          const iso = s.length >= 10 ? s.slice(0, 10) : s
          // Parse YYYY-MM-DD
          const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
          if (!m) return iso
          const y = Number(m[1])
          const mo = Number(m[2])
          const d = Number(m[3])
          if (!Number.isFinite(y) || !Number.isFinite(mo) || !Number.isFinite(d)) return iso
          if (mo < 1 || mo > 12 || d < 1 || d > 31) return iso
          const MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]
          return d + " " + MONTHS[mo - 1] + " " + y
        }
    
        /** Min/max date_created across rows actually sent for the table (not the API query window). */
        function _createdDateIsoRangeFromDetails(details) {
          const keys = ["date_created", "dateCreated", "created_at", "createdAt"]
          const isos = []
          const list = Array.isArray(details) ? details : []
          for (let i = 0; i < list.length; i++) {
            const r = list[i] || {}
            let raw = null
            for (let j = 0; j < keys.length; j++) {
              const v = r[keys[j]]
              if (v != null && String(v).trim() !== "") {
                raw = v
                break
              }
            }
            if (raw == null) continue
            const s = String(raw).trim()
            const iso = s.length >= 10 ? s.slice(0, 10) : ""
            if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) isos.push(iso)
          }
          if (!isos.length) return null
          isos.sort()
          return { minIso: isos[0], maxIso: isos[isos.length - 1] }
        }
    
        function _summaryDatePhraseForTableRows(details, fallbackFrom, fallbackTo, dateFilterField) {
          const filterByDue = String(dateFilterField || "").toLowerCase() === "due_date"
          const dateLabel = filterByDue ? "due date" : "date created"
          if (fallbackFrom && fallbackTo && fallbackFrom !== "-" && fallbackTo !== "-") {
            if (fallbackFrom === fallbackTo) {
              return dateLabel + " on " + fallbackFrom
            }
            return dateLabel + " between " + fallbackFrom + " and " + fallbackTo
          }
          const r = _createdDateIsoRangeFromDetails(details)
          if (r) {
            const lo = _qp_table_date(r.minIso)
            const hi = _qp_table_date(r.maxIso)
            if (lo !== "-" && hi !== "-" && lo === hi) {
              return dateLabel + " for rows below: " + lo
            }
            if (lo !== "-" && hi !== "-") {
              return dateLabel + " for rows below: " + lo + " – " + hi
            }
          }
          return ""
        }
    
      function _qp_table_cost(value) {
        if (value === null || value === undefined) return "-"
        if (typeof value === "number" && Number.isFinite(value)) {
          return Number.isInteger(value) ? String(value) : value.toFixed(2)
        }
        // If backend sends stringified number, try to format it.
        const n = Number(value)
        if (Number.isFinite(n)) {
          return Number.isInteger(n) ? String(n) : n.toFixed(2)
        }
        return _qp_table_text(value)
      }
    
      /** Quoted cost column: show $ prefix when value is numeric (header is "Quoted Cost ($)"). */
      function _qp_table_cost_usd(value) {
        const s = _qp_table_cost(value)
        if (s === "-") return "-"
        const t = String(s).trim()
        if (t.startsWith("$")) return t
        return "$" + t
      }
    
      function _qp_money_to_number(value) {
        if (value === null || value === undefined) return null
        const s = String(value).replace(/[^0-9.+-]/g, "").trim()
        if (!s) return null
        const n = Number(s)
        return Number.isFinite(n) ? n : null
      }
    
      function _qp_format_money_compact(value) {
        const n = Number(value)
        if (!Number.isFinite(n)) return "-"
        const abs = Math.abs(n)
        if (abs >= 1000000) {
          return "$" + (n / 1000000).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "M"
        }
        if (abs >= 10000) {
          return "$" + (n / 1000).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "K"
        }
        return "$" + n.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })
      }

      function _qp_nice_chart_max(value) {
        if (!(value > 0)) return 1
        const target = value * 1.08
        const magnitude = Math.pow(10, Math.floor(Math.log10(target)))
        const normalized = target / magnitude
        const niceSteps = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]
        for (let i = 0; i < niceSteps.length; i++) {
          if (normalized <= niceSteps[i]) {
            return niceSteps[i] * magnitude
          }
        }
        return 10 * magnitude
      }

      function _qp_format_money_bar_label(value) {
        const n = Number(value)
        if (!Number.isFinite(n) || n <= 0) return ""
        if (n >= 10000) return _qp_format_money_compact(n)
        return "$" + n.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })
      }

      function renderProjectPnlGroupedBarGraph(container, graph) {
        if (!container || !graph || typeof graph !== "object") return
        const categories = Array.isArray(graph.categories) ? graph.categories : []
        const seriesRaw = Array.isArray(graph.series) ? graph.series : []
        if (!categories.length || !seriesRaw.length) return

        const series = []
        let maxValue = 0
        for (let i = 0; i < seriesRaw.length; i++) {
          const s = seriesRaw[i] || {}
          const valuesRaw = Array.isArray(s.values) ? s.values : []
          const values = []
          for (let j = 0; j < categories.length; j++) {
            const n = _qp_money_to_number(valuesRaw[j])
            const v = Number.isFinite(n) ? Math.max(0, n) : 0
            values.push(v)
            if (v > maxValue) maxValue = v
          }
          series.push({ label: _qp_table_text(s.label), values: values })
        }
        if (!(maxValue > 0)) {
          const note = document.createElement("div")
          note.className = "project-pnl-multi-chart project-pnl-multi-chart--empty"
          note.textContent =
            "P&L graph: all amounts in this response are zero or N/A — nothing to plot. The table below still shows the breakdown if rows exist."
          container.appendChild(note)
          return
        }

        const seriesBarClasses = ["project-pnl-column-chart-bar--quoted", "project-pnl-column-chart-bar--current", "project-pnl-column-chart-bar--actual"]
        const seriesDotClasses = ["project-pnl-multi-chart-dot--quoted", "project-pnl-multi-chart-dot--current", "project-pnl-multi-chart-dot--actual"]
        const chartMax = _qp_nice_chart_max(maxValue)
        const rootWidget = container.closest ? container.closest(".chat-widget") : null
        const isFullscreen = !!(rootWidget && rootWidget.classList.contains("chat-widget-fullscreen"))
        const plotBarHeight = isFullscreen ? 230 : 190
        const yTicks = []
        for (let t = 4; t >= 0; t--) {
          yTicks.push((chartMax * t) / 4)
        }

        const chartWrap = document.createElement("div")
        chartWrap.className = "project-pnl-multi-chart"

        const header = document.createElement("div")
        header.className = "project-pnl-multi-chart-header"
        const title = document.createElement("div")
        title.className = "project-pnl-multi-chart-title"
        title.textContent = "P&L Comparison Chart"
        header.appendChild(title)
        const subtitle = document.createElement("div")
        subtitle.className = "project-pnl-multi-chart-subtitle"
        subtitle.textContent = "Quoted vs Current vs Actual across categories"
        header.appendChild(subtitle)
        chartWrap.appendChild(header)

        const legend = document.createElement("div")
        legend.className = "project-pnl-multi-chart-legend"
        legend.setAttribute("role", "list")
        for (let i = 0; i < series.length; i++) {
          const item = document.createElement("span")
          item.className = "project-pnl-multi-chart-legend-item"
          item.setAttribute("role", "listitem")
          item.innerHTML =
            '<span class="project-pnl-multi-chart-dot ' + seriesDotClasses[i % seriesDotClasses.length] + '"></span>' +
            "<span>" + _qp_table_text(series[i].label) + "</span>"
          legend.appendChild(item)
        }
        chartWrap.appendChild(legend)

        const columnChart = document.createElement("div")
        columnChart.className = "project-pnl-column-chart"
        columnChart.style.setProperty("--pnl-chart-plot-h", plotBarHeight + "px")

        const yAxis = document.createElement("div")
        yAxis.className = "project-pnl-column-chart-y-axis"
        yAxis.setAttribute("aria-hidden", "true")
        for (let t = 0; t < yTicks.length; t++) {
          const tick = document.createElement("span")
          tick.className = "project-pnl-column-chart-y-tick"
          tick.textContent = _qp_format_money_compact(yTicks[t])
          yAxis.appendChild(tick)
        }
        columnChart.appendChild(yAxis)

        const plot = document.createElement("div")
        plot.className = "project-pnl-column-chart-plot"

        const grid = document.createElement("div")
        grid.className = "project-pnl-column-chart-grid"
        grid.setAttribute("aria-hidden", "true")
        for (let t = 0; t < yTicks.length; t++) {
          const line = document.createElement("div")
          line.className = "project-pnl-column-chart-grid-line"
          grid.appendChild(line)
        }
        plot.appendChild(grid)

        const categoriesHost = document.createElement("div")
        categoriesHost.className = "project-pnl-column-chart-categories"
        categoriesHost.style.gridTemplateColumns = "repeat(" + categories.length + ", minmax(0, 1fr))"
        for (let c = 0; c < categories.length; c++) {
          const catCol = document.createElement("div")
          catCol.className = "project-pnl-column-chart-category"

          const barGroup = document.createElement("div")
          barGroup.className = "project-pnl-column-chart-bar-group"
          for (let s = 0; s < series.length; s++) {
            const val = series[s].values[c] || 0
            const barPx = chartMax > 0 && val > 0
              ? Math.max(8, Math.round((val / chartMax) * plotBarHeight))
              : 0
            const barWrap = document.createElement("div")
            barWrap.className = "project-pnl-column-chart-bar-wrap"
            barWrap.title =
              series[s].label + " · " + categories[c] + ": $" +
              val.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

            const barColumn = document.createElement("div")
            barColumn.className = "project-pnl-column-chart-bar-column"

            if (val > 0) {
              const barValue = document.createElement("span")
              barValue.className = "project-pnl-column-chart-bar-value"
              barValue.textContent = _qp_format_money_bar_label(val)
              barColumn.appendChild(barValue)

              const bar = document.createElement("div")
              bar.className = "project-pnl-column-chart-bar " + seriesBarClasses[s % seriesBarClasses.length]
              bar.style.height = barPx + "px"
              barColumn.appendChild(bar)
            } else {
              const dot = document.createElement("div")
              dot.className = "project-pnl-column-chart-bar-dot " + seriesBarClasses[s % seriesBarClasses.length]
              dot.setAttribute("aria-label", series[s].label + " " + categories[c] + ": $0")
              barColumn.appendChild(dot)
            }

            barWrap.appendChild(barColumn)
            barGroup.appendChild(barWrap)
          }
          catCol.appendChild(barGroup)

          const catLabel = document.createElement("div")
          catLabel.className = "project-pnl-column-chart-cat-label"
          catLabel.textContent = _qp_table_text(categories[c])
          catCol.appendChild(catLabel)

          categoriesHost.appendChild(catCol)
        }
        plot.appendChild(categoriesHost)
        columnChart.appendChild(plot)
        chartWrap.appendChild(columnChart)
        container.appendChild(chartWrap)
      }
    
      function _qp_csv_escape(value) {
        const text = value == null ? "" : String(value)
        if (/[",\n\r]/.test(text)) {
          return "\"" + text.replace(/"/g, "\"\"") + "\""
        }
        return text
      }
    
      function _qp_download_csv(filename, headers, rows) {
        const safeHeaders = Array.isArray(headers) ? headers : []
        const safeRows = Array.isArray(rows) ? rows : []
        const lines = []
        if (safeHeaders.length) lines.push(safeHeaders.map(_qp_csv_escape).join(","))
        for (let i = 0; i < safeRows.length; i++) {
          const cols = Array.isArray(safeRows[i]) ? safeRows[i] : []
          lines.push(cols.map(_qp_csv_escape).join(","))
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
        setTimeout(() => URL.revokeObjectURL(url), 0)
      }
    
        function renderProjectPnlTable(container, projectPnl) {
          if (!container || !projectPnl || typeof projectPnl !== "object") return
          const rows = Array.isArray(projectPnl.rows) ? projectPnl.rows : []
          if (!rows.length) return
    
          const projectRef = _qp_table_text(projectPnl.project_reference || projectPnl.project_no || projectPnl.projectNo)
          const totals = projectPnl.totals && typeof projectPnl.totals === "object" ? projectPnl.totals : {}
    
          const wrap = document.createElement("div")
          wrap.className = "answer-section project-pnl-holder po-list-holder"
    
          const heading = document.createElement("h3")
          heading.textContent = "Project P&L"
          wrap.appendChild(heading)
    
          const summaryEl = document.createElement("div")
          summaryEl.className = "project-pnl-summary"
          summaryEl.textContent = projectRef !== "-" ? ("Project: " + projectRef) : "Project P&L details"

          const toolbar = document.createElement("div")
          toolbar.className = "chatbot-table-toolbar chatbot-table-toolbar--with-summary"

          const exportCsvBtn = document.createElement("button")
          exportCsvBtn.type = "button"
          exportCsvBtn.className = "chatbot-btn-export-csv"
          exportCsvBtn.textContent = "Export CSV"
          exportCsvBtn.addEventListener("click", function (e) {
            e.preventDefault()
            e.stopPropagation()
            try {
              const csvRows = rows.map((r) => ([
                _qp_table_text(r && r.category),
                _qp_table_text(r && r.quoted_price),
                _qp_table_text(r && r.quoted_cost),
                _qp_table_text(r && r.current_price),
                _qp_table_text(r && r.current_cost),
                _qp_table_text(r && r.actual),
              ]))
              csvRows.push([
                "Total",
                _qp_table_text(totals.quoted_price),
                _qp_table_text(totals.quoted_cost),
                _qp_table_text(totals.current_price),
                _qp_table_text(totals.current_cost),
                _qp_table_text(totals.actual_cost),
              ])
              const headers = [
                "P & L",
                "Quoted Price",
                "Quoted Cost",
                "Current Price",
                "Current Cost",
                "Actual",
              ]
              if (window.ChatbotTableUi && typeof window.ChatbotTableUi.downloadCsv === "function") {
                window.ChatbotTableUi.downloadCsv("project-pnl-records.csv", headers, csvRows)
              } else {
                _qp_download_csv("project-pnl-records.csv", headers, csvRows)
              }
            } catch (err) {
              console.error("Project P&L CSV export failed", err)
            }
          })

          toolbar.appendChild(summaryEl)
          toolbar.appendChild(exportCsvBtn)
          wrap.appendChild(toolbar)
          renderProjectPnlGroupedBarGraph(wrap, projectPnl.graph)
    
          if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendScrollHint === "function") {
            window.ChatbotTableUi.appendScrollHint(wrap)
          }
    
          const scroll = document.createElement("div")
          scroll.className = "project-pnl-scroll project-list-scroll"
          if (rows.length > 6) {
            scroll.classList.add("project-pnl-scroll--scrollable")
          }

          const PNL_VISIBLE_COLUMNS = [
            "P & L",
            "Quoted $",
            "Quoted Cost",
            "Current $",
            "Current Cost",
            "Actual",
          ]
          function valueForPnlColumn(row, col) {
            const r = row || {}
            if (col === "P & L") return _qp_table_text(r.category)
            if (col === "Quoted $") return _qp_table_text(r.quoted_price)
            if (col === "Quoted Cost") return _qp_table_text(r.quoted_cost)
            if (col === "Current $") return _qp_table_text(r.current_price)
            if (col === "Current Cost") return _qp_table_text(r.current_cost)
            if (col === "Actual") return _qp_table_text(r.actual)
            return ""
          }
          const widthRows = rows.concat([
            {
              category: "Total",
              quoted_price: totals.quoted_price,
              quoted_cost: totals.quoted_cost,
              current_price: totals.current_price,
              current_cost: totals.current_cost,
              actual: totals.actual_cost,
            },
          ])
          const effectiveWidths =
            window.ChatbotTableUi && typeof window.ChatbotTableUi.buildEffectiveColumnWidths === "function"
              ? window.ChatbotTableUi.buildEffectiveColumnWidths(PNL_VISIBLE_COLUMNS, {
                  baseWidths: {
                    "P & L": 100,
                    "Quoted $": 96,
                    "Quoted Cost": 104,
                    "Current $": 96,
                    "Current Cost": 104,
                    Actual: 96,
                  },
                  headerMinWidths: {
                    "P & L": 72,
                    "Quoted $": 88,
                    "Quoted Cost": 96,
                    "Current $": 88,
                    "Current Cost": 96,
                    Actual: 72,
                  },
                  fullDisplayMinWidths: {
                    "P & L": 100,
                  },
                  fullDisplayColumns: new Set(["P & L"]),
                  labelForColumn: function (col) {
                    return col
                  },
                  details: widthRows,
                  getValue: valueForPnlColumn,
                })
              : null
          const gridTemplate = effectiveWidths
            ? window.ChatbotTableUi.buildFixedGridTemplate(PNL_VISIBLE_COLUMNS, effectiveWidths, 96)
            : PNL_VISIBLE_COLUMNS.map(function () {
                return "96px"
              }).join(" ")
          const tableMinWidthPx = effectiveWidths
            ? window.ChatbotTableUi.tableMinWidthPx(PNL_VISIBLE_COLUMNS, effectiveWidths, 96, 6)
            : PNL_VISIBLE_COLUMNS.length * 96

          const table = document.createElement("div")
          table.className = "project-list-table po-list-table project-pnl-table"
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
          PNL_VISIBLE_COLUMNS.forEach(function (col) {
            const isAmount = col !== "P & L"
            if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendHeaderCell === "function") {
              window.ChatbotTableUi.appendHeaderCell(headerRow, col, {
                label: col,
                isQuoted: isAmount,
              })
            } else {
              const headCell = document.createElement("div")
              headCell.className =
                "project-list-cell-head" + (isAmount ? " project-list-cell-head--quoted" : "")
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

          for (let i = 0; i < rows.length; i++) {
            const r = rows[i] || {}
            const bodyRow = document.createElement("div")
            bodyRow.className = "project-list-row po-list-row"
            if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
              window.ChatbotTableUi.markRowGroup(bodyRow)
            } else {
              bodyRow.style.display = "contents"
            }
            const zebraSuffix = i % 2 === 1 ? " project-list-cell--zebra" : ""
            PNL_VISIBLE_COLUMNS.forEach(function (col) {
              const cell = document.createElement("div")
              const isAmount = col !== "P & L"
              let cls = "project-list-cell" + zebraSuffix
              if (col === "P & L") cls += " project-list-cell--pnl-category"  
              if (isAmount) cls += " project-list-cell--quoted"
              cell.className = cls
              const v = valueForPnlColumn(r, col)
              if (col === "P & L") {
                cell.textContent = v
              } else if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillCell === "function") {
                window.ChatbotTableUi.fillCell(cell, v, col)
              } else {
                cell.textContent = v
              }
              bodyRow.appendChild(cell)
            })
            rowsHost.appendChild(bodyRow)
          }

          const totalRow = document.createElement("div")
          totalRow.className = "project-list-row po-list-row project-pnl-row-total"
          if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
            window.ChatbotTableUi.markRowGroup(totalRow)
          } else {
            totalRow.style.display = "contents"
          }
          const totalData = {
            category: "Total",
            quoted_price: totals.quoted_price,
            quoted_cost: totals.quoted_cost,
            current_price: totals.current_price,
            current_cost: totals.current_cost,
            actual: totals.actual_cost,
          }
          PNL_VISIBLE_COLUMNS.forEach(function (col) {
            const cell = document.createElement("div")
            const isAmount = col !== "P & L"
            let cls = "project-list-cell project-list-cell--pnl-total"
            if (col === "P & L") cls += " project-list-cell--pnl-category"
            if (isAmount) cls += " project-list-cell--quoted"
            cell.className = cls
            cell.textContent = valueForPnlColumn(totalData, col)
            totalRow.appendChild(cell)
          })
          table.appendChild(totalRow)
    
          scroll.appendChild(table)
          wrap.appendChild(scroll)
          container.appendChild(wrap)
        }
    
        function renderProjectListTable(container, projectList) {
          if (!container || !projectList || typeof projectList !== "object") return
          const details = Array.isArray(projectList.projectDetails) ? projectList.projectDetails : []
          const lookupRefRaw =
            projectList.lookup_reference != null && String(projectList.lookup_reference).trim() !== ""
              ? String(projectList.lookup_reference).trim()
              : ""
          if (!details.length) {
            const emptyWrap = document.createElement("div")
            emptyWrap.className = "answer-section project-list-holder"
            const msg = document.createElement("div")
            msg.className = "project-list-empty"
            msg.textContent = lookupRefRaw
              ? ("No project found matching " + lookupRefRaw + ".")
              : "No projects match these filters in the assistant view."
            emptyWrap.appendChild(msg)
            container.appendChild(emptyWrap)
            return
          }
    
          const totalRecords = Number(projectList.totalRecords)
          const totalIsFinite = Number.isFinite(totalRecords) && totalRecords >= 0
          const displayRecords = details.length
          const initialDisplayLimitRaw = Number(projectList.initial_display_limit)
          const loadMoreStepRaw = Number(projectList.load_more_step)
          const initialDisplayLimit = Number.isFinite(initialDisplayLimitRaw) && initialDisplayLimitRaw > 0 ? Math.floor(initialDisplayLimitRaw) : 10
          const loadMoreStep = Number.isFinite(loadMoreStepRaw) && loadMoreStepRaw > 0 ? Math.floor(loadMoreStepRaw) : 10
          const isAll = !!projectList.is_all_records
          const dateFrom = _qp_table_date(projectList.date_from)
          const dateTo = _qp_table_date(projectList.date_to)
          const requestedStatuses = Array.isArray(projectList.requested_statuses)
            ? projectList.requested_statuses
                .map((s) => String(s || "").trim())
                .filter((s) => !!s)
            : []
          const prettyStatuses = requestedStatuses.map((s) => prettyStatusFromKey(s))
          const statusSuffix = prettyStatuses.length
            ? (" (" + prettyStatuses.join(", ") + ")")
            : ""
    
          const headingText = lookupRefRaw
            ? "Project record"
            : isAll
              ? ("Project Records (All)" + statusSuffix)
              : ("Project Records " + statusSuffix)
          // Assistant table holds at most 20 rows (10 + Load more); "Showing" uses that cap vs total, not only first 10.
          const ASSISTANT_TABLE_MAX_ROWS = 20
    
          const wrap = document.createElement("div")
          wrap.className = "answer-section project-list-holder po-list-holder"
    
          const heading = document.createElement("h3")
          heading.textContent = headingText
          wrap.appendChild(heading)

          const visibleColumns = [
            "Project No",
            "Project Name",
            "Quotation No",
            "Customer",
            "Date Created",
            "Due Date",
            "Status",
          ]
          const PROJECT_FULL_DISPLAY_COLUMNS = new Set([
            "Project No",
            "Quotation No",
          ])
          function valueForProjectColumn(row, col) {
            if (col === "Project No") return _qp_table_text(row && (row.project_no || row.projectNo))
            if (col === "Project Name") return _qp_table_text(row && (row.name || row.project_name))
            if (col === "Quotation No") {
              return _qp_table_text(
                row && (row.quotation_number || row.quotationNumber || row.quotationNo || row.quotation_no)
              )
            }
            if (col === "Customer") return _qp_table_text(row && (row.customer_name || row.customerName))
            if (col === "Date Created") {
              return _qp_table_date(row && (row.date_created || row.dateCreated || row.created_at || row.createdAt))
            }
            if (col === "Due Date") return _qp_table_date(row && (row.due_date || row.dueDate))
            if (col === "Status") return _qp_table_text(row && row.status)
            return ""
          }
          const effectiveWidths =
            window.ChatbotTableUi && typeof window.ChatbotTableUi.buildEffectiveColumnWidths === "function"
              ? window.ChatbotTableUi.buildEffectiveColumnWidths(visibleColumns, {
                  baseWidths: {
                    "Project No": 100,
                    "Project Name": 170,
                    "Quotation No": 110,
                    Customer: 140,
                    "Date Created": 100,
                    "Due Date": 100,
                    Status: 88,
                  },
                  headerMinWidths: {
                    "Project No": 100,
                    "Project Name": 120,
                    "Quotation No": 110,
                    Customer: 120,
                    "Date Created": 110,
                    "Due Date": 100,
                    Status: 88,
                  },
                  fullDisplayMinWidths: {
                    "Project No": 130,
                    "Quotation No": 120,
                  },
                  fullDisplayColumns: PROJECT_FULL_DISPLAY_COLUMNS,
                  labelForColumn: function (col) {
                    return col
                  },
                  details: details,
                  getValue: valueForProjectColumn,
                })
              : null
          const gridTemplate = effectiveWidths
            ? window.ChatbotTableUi.buildFixedGridTemplate(visibleColumns, effectiveWidths, 96)
            : visibleColumns.map(function (col) {
                return "96px"
              }).join(" ")
          const tableMinWidthPx = effectiveWidths
            ? window.ChatbotTableUi.tableMinWidthPx(visibleColumns, effectiveWidths, 96, 6)
            : visibleColumns.length * 96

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
              const csvRows = details.map(function (r) {
                return visibleColumns.map(function (col) {
                  return valueForProjectColumn(r, col)
                })
              })
              if (window.ChatbotTableUi && typeof window.ChatbotTableUi.downloadCsv === "function") {
                window.ChatbotTableUi.downloadCsv("project-records.csv", visibleColumns, csvRows)
              } else {
                _qp_download_csv("project-records.csv", visibleColumns, csvRows)
              }
            } catch (err) {
              console.error("Project CSV export failed", err)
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
          visibleColumns.forEach(function (col) {
            if (window.ChatbotTableUi && typeof window.ChatbotTableUi.appendHeaderCell === "function") {
              window.ChatbotTableUi.appendHeaderCell(headerRow, col, {
                label: col,
                isStatus: col === "Status",
              })
            } else {
              const headCell = document.createElement("div")
              headCell.className =
                "project-list-cell-head" + (col === "Status" ? " project-list-cell-head--status" : "")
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

          // Assistant shows at most 20 rows: 10 first, then one "Load more" adds up to 10 more; then controls hide.
          const rowCap = Math.min(20, details.length)
          let visibleCount = Math.min(initialDisplayLimit, rowCap)
          function syncProjectListScrollMode() {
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
              const bodyRow = document.createElement("div")
              bodyRow.className = "project-list-row po-list-row"
              if (window.ChatbotTableUi && typeof window.ChatbotTableUi.markRowGroup === "function") {
                window.ChatbotTableUi.markRowGroup(bodyRow)
              } else {
                bodyRow.style.display = "contents"
              }
              const values = visibleColumns.map(function (col) {
                return valueForProjectColumn(r, col)
              })
              const zebraSuffix = i % 2 === 1 ? " project-list-cell--zebra" : ""
              values.forEach(function (v, idx) {
                const cell = document.createElement("div")
                const colName = visibleColumns[idx]
                const isStatus = colName === "Status"
                cell.className = "project-list-cell" + zebraSuffix + (isStatus ? " project-list-cell--status" : "")
                if (window.ChatbotTableUi && typeof window.ChatbotTableUi.fillReportCell === "function") {
                  window.ChatbotTableUi.fillReportCell(cell, v, colName, PROJECT_FULL_DISPLAY_COLUMNS)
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
          syncProjectListScrollMode()
    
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
              syncProjectListScrollMode()
              loadMoreWrap.remove()
            }
            loadMoreWrap.appendChild(counterEl)
            loadMoreWrap.appendChild(loadMoreBtn)
            wrap.appendChild(loadMoreWrap)
          }
    
          container.appendChild(wrap)
        }
    
        function escapeCustomerHtml(value) {
          return String(value || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
        }
    
        function highlightCustomerMatch(text, query) {
          const raw = String(text || "")
          const q = String(query || "").trim()
          if (!q) return escapeCustomerHtml(raw)
          const lower = raw.toLowerCase()
          const qLower = q.toLowerCase()
          const idx = lower.indexOf(qLower)
          if (idx < 0) return escapeCustomerHtml(raw)
          const before = raw.slice(0, idx)
          const match = raw.slice(idx, idx + q.length)
          const after = raw.slice(idx + q.length)
          return (
            escapeCustomerHtml(before) +
            '<mark class="project-customer-mark">' +
            escapeCustomerHtml(match) +
            "</mark>" +
            escapeCustomerHtml(after)
          )
        }
    
        function setupCustomerCombobox(opts) {
          const wrap = opts && opts.wrap
          const combobox = opts && opts.combobox
          const hiddenInput = opts && opts.hiddenInput
          const displayInput = opts && opts.displayInput
          const panel = opts && opts.panel
          const customers = Array.isArray(opts && opts.customers) ? opts.customers : []
          const placeholder = (opts && opts.placeholder) || "Select customer..."
    
          if (!wrap || !combobox || !hiddenInput || !displayInput || !panel) return null
    
          const all = customers
            .map((c) => {
              const name = (c && c.name ? String(c.name) : "").trim()
              const id = (c && (c.id || c.customer_id) ? String(c.id || c.customer_id) : "").trim()
              const entityType = (
                c && (c.entityType || c.entity_type) ? String(c.entityType || c.entity_type) : ""
              ).trim()
              return name ? { name, id, entityType } : null
            })
            .filter(Boolean)
    
          const byName = {}
          all.forEach((c) => {
            const key = String(c.name || "").trim().toLowerCase()
            if (key && !byName[key]) byName[key] = c
          })
    
          combobox.classList.add("project-customer-combobox--enhanced")
          displayInput.setAttribute("readonly", "readonly")
          displayInput.setAttribute("autocomplete", "off")
          displayInput.placeholder = placeholder
    
          if (!combobox.querySelector(".project-customer-chevron")) {
            const chevron = document.createElement("span")
            chevron.className = "project-customer-chevron"
            chevron.setAttribute("aria-hidden", "true")
            chevron.textContent = "▾"
            combobox.appendChild(chevron)
          }
    
          panel.classList.add("project-customer-panel--enhanced")
          panel.innerHTML =
            '<div class="project-customer-search-wrap">' +
            '  <input type="search" class="project-customer-search" placeholder="Search by name, ID or type..." autocomplete="off" />' +
            '  <span class="project-customer-search-icon" aria-hidden="true">' +
            '    <svg viewBox="0 0 20 20" width="16" height="16" fill="none" xmlns="http://www.w3.org/2000/svg">' +
            '      <path d="M9 3.5a5.5 5.5 0 1 1 0 11 5.5 5.5 0 0 1 0-11Z" stroke="currentColor" stroke-width="1.6"/>' +
            '      <path d="m13.5 13.5 3 3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>' +
            "    </svg>" +
            "  </span>" +
            "</div>" +
            '<div class="project-customer-count" aria-live="polite"></div>' +
            '<div class="project-customer-list" role="listbox" aria-label="Customers"></div>'
    
          const searchInput = panel.querySelector(".project-customer-search")
          const countEl = panel.querySelector(".project-customer-count")
          const listEl = panel.querySelector(".project-customer-list")
    
          let filterText = ""
          let rendered = 0
          const BATCH = 25
          let isOpen = false
          let appendedEndMarker = false
    
          function formatDisplay(c) {
            return c.id ? c.name + " (" + c.id + ")" : c.name
          }
    
          function setCustomerByName(name) {
            const clean = String(name || "").trim()
            hiddenInput.value = clean
            if (!clean) {
              displayInput.value = ""
              displayInput.placeholder = placeholder
              return
            }
            const row = byName[clean.toLowerCase()]
            displayInput.value = row ? formatDisplay(row) : clean
          }
    
          function getFilteredCustomers() {
            const q = String(filterText || "").trim().toLowerCase()
            if (!q) return all
            return all.filter((c) => {
              const n = String(c.name || "").toLowerCase()
              const i = String(c.id || "").toLowerCase()
              const t = String(c.entityType || "").toLowerCase()
              return n.includes(q) || i.includes(q) || t.includes(q)
            })
          }
    
          function updateCount(filtered) {
            if (!countEl) return
            const total = all.length
            const showing = filtered.length
            if (!total) {
              countEl.textContent = "No customers available"
              return
            }
            if (filterText.trim()) {
              countEl.textContent = showing + " of " + total + " customers"
            } else {
              countEl.textContent = total + " customer" + (total === 1 ? "" : "s")
            }
          }
    
          function createCustomerItem(c, query) {
            const item = document.createElement("div")
            item.className = "project-customer-item"
            item.setAttribute("role", "option")
            item.dataset.value = c.name
    
            const body = document.createElement("div")
            body.className = "project-customer-item-body"
    
            const nameEl = document.createElement("div")
            nameEl.className = "project-customer-item-name"
            nameEl.innerHTML = highlightCustomerMatch(c.name, query)
            body.appendChild(nameEl)
    
            if (c.entityType) {
              const typeEl = document.createElement("div")
              typeEl.className = "project-customer-item-type"
              typeEl.innerHTML = highlightCustomerMatch("Type: " + c.entityType, query)
              body.appendChild(typeEl)
            }
    
            const infoEl = document.createElement("span")
            infoEl.className = "project-customer-item-info"
            infoEl.setAttribute("aria-hidden", "true")
            const infoParts = []
            if (c.id) infoParts.push("ID: " + c.id)
            if (c.entityType) infoParts.push("Type: " + c.entityType)
            if (infoParts.length) infoEl.setAttribute("title", infoParts.join(" · "))
            infoEl.innerHTML =
              '<svg viewBox="0 0 20 20" width="14" height="14" fill="none" xmlns="http://www.w3.org/2000/svg">' +
              '<circle cx="10" cy="10" r="8" stroke="currentColor" stroke-width="1.4"/>' +
              '<path d="M10 9v5M10 7h.01" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>' +
              "</svg>"
            infoEl.addEventListener("click", function (e) {
              e.stopPropagation()
            })
    
            item.appendChild(body)
            item.appendChild(infoEl)
    
            item.addEventListener("click", function () {
              setCustomerByName(c.name)
              closePanel()
            })
            return item
          }
    
          function clearList() {
            if (!listEl) return
            listEl.innerHTML = ""
            rendered = 0
            appendedEndMarker = false
          }
    
          function appendNext() {
            if (!listEl || appendedEndMarker) return
            const filtered = getFilteredCustomers()
            updateCount(filtered)
            const next = filtered.slice(rendered, rendered + BATCH)
            next.forEach((c) => {
              listEl.appendChild(createCustomerItem(c, filterText))
            })
            rendered += next.length
    
            if (rendered >= filtered.length && !appendedEndMarker) {
              const end = document.createElement("div")
              end.className = "project-customer-end"
              end.textContent = filtered.length
                ? filterText.trim()
                  ? "End of results"
                  : "End of list"
                : "No customers found"
              listEl.appendChild(end)
              appendedEndMarker = true
            }
          }
    
          function refreshList() {
            clearList()
            appendNext()
          }
    
          function openPanel() {
            if (!panel.classList.contains("hidden")) return
            panel.classList.remove("hidden")
            combobox.classList.add("project-customer-combobox--open")
            isOpen = true
            refreshList()
            try {
              setTimeout(function () {
                if (searchInput) searchInput.focus()
              }, 0)
            } catch (_) {}
          }
    
          function closePanel() {
            if (panel.classList.contains("hidden")) return
            panel.classList.add("hidden")
            combobox.classList.remove("project-customer-combobox--open")
            isOpen = false
            filterText = ""
            if (searchInput) searchInput.value = ""
          }
    
          function togglePanel() {
            if (isOpen) closePanel()
            else openPanel()
          }
    
          displayInput.addEventListener("click", function (e) {
            e.preventDefault()
            togglePanel()
          })
    
          if (searchInput) {
            searchInput.addEventListener("input", function () {
              filterText = searchInput.value || ""
              refreshList()
            })
            searchInput.addEventListener("keydown", function (e) {
              if (e.key === "Escape") {
                closePanel()
                displayInput.focus()
              }
            })
            searchInput.addEventListener("click", function (e) {
              e.stopPropagation()
            })
          }
    
          if (listEl) {
            listEl.addEventListener("scroll", function () {
              const threshold = 24
              const filtered = getFilteredCustomers()
              if (listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - threshold) {
                if (rendered < filtered.length) appendNext()
              }
            })
          }
    
          document.addEventListener("click", function (e) {
            if (!isOpen) return
            const target = e.target
            if (!target) return
            if (wrap.contains(target)) return
            closePanel()
          })
    
          return { setCustomerByName }
        }
    
        function setupProjectCombobox(opts) {
          const wrap = opts && opts.wrap
          const combobox = opts && opts.combobox
          const hiddenInput = opts && opts.hiddenInput
          const displayInput = opts && opts.displayInput
          const panel = opts && opts.panel
          const projects = Array.isArray(opts && opts.projects) ? opts.projects : []
          const placeholder = (opts && opts.placeholder) || "Select project..."
          const onSelect = typeof (opts && opts.onSelect) === "function" ? opts.onSelect : null
    
          if (!wrap || !combobox || !hiddenInput || !displayInput || !panel) return null
    
          const all = projects
            .map((p) => {
              const id = (p && (p.id || p.project_id) ? String(p.id || p.project_id) : "").trim()
              const name = (p && p.name ? String(p.name) : "").trim()
              const customerName = (
                p && (p.customerName || p.customer_name) ? String(p.customerName || p.customer_name) : ""
              ).trim()
              return id && name ? { id, name, customerName } : null
            })
            .filter(Boolean)
    
          const byId = {}
          all.forEach((p) => {
            if (p.id && !byId[p.id]) byId[p.id] = p
          })
    
          combobox.classList.add("project-customer-combobox--enhanced")
          displayInput.setAttribute("readonly", "readonly")
          displayInput.setAttribute("autocomplete", "off")
          displayInput.placeholder = placeholder
    
          if (!combobox.querySelector(".project-customer-chevron")) {
            const chevron = document.createElement("span")
            chevron.className = "project-customer-chevron"
            chevron.setAttribute("aria-hidden", "true")
            chevron.textContent = "▾"
            combobox.appendChild(chevron)
          }
    
          panel.classList.add("project-customer-panel--enhanced")
          panel.innerHTML =
            '<div class="project-customer-search-wrap">' +
            '  <input type="search" class="project-customer-search" placeholder="Search by project name, ID or customer..." autocomplete="off" />' +
            '  <span class="project-customer-search-icon" aria-hidden="true">' +
            '    <svg viewBox="0 0 20 20" width="16" height="16" fill="none" xmlns="http://www.w3.org/2000/svg">' +
            '      <path d="M9 3.5a5.5 5.5 0 1 1 0 11 5.5 5.5 0 0 1 0-11Z" stroke="currentColor" stroke-width="1.6"/>' +
            '      <path d="m13.5 13.5 3 3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>' +
            "    </svg>" +
            "  </span>" +
            "</div>" +
            '<div class="project-customer-count" aria-live="polite"></div>' +
            '<div class="project-customer-list" role="listbox" aria-label="Projects"></div>'
    
          const searchInput = panel.querySelector(".project-customer-search")
          const countEl = panel.querySelector(".project-customer-count")
          const listEl = panel.querySelector(".project-customer-list")
    
          let filterText = ""
          let rendered = 0
          const BATCH = 25
          let isOpen = false
          let appendedEndMarker = false
    
          function formatDisplay(p) {
            return p.name + " (" + p.id + ")"
          }
    
          function setProjectById(id) {
            const clean = String(id || "").trim()
            hiddenInput.value = clean
            if (!clean) {
              displayInput.value = ""
              displayInput.placeholder = placeholder
              return
            }
            const row = byId[clean]
            displayInput.value = row ? formatDisplay(row) : clean
          }
    
          function getFilteredProjects() {
            const q = String(filterText || "").trim().toLowerCase()
            if (!q) return all
            return all.filter((p) => {
              const n = String(p.name || "").toLowerCase()
              const i = String(p.id || "").toLowerCase()
              const c = String(p.customerName || "").toLowerCase()
              return n.includes(q) || i.includes(q) || c.includes(q)
            })
          }
    
          function updateCount(filtered) {
            if (!countEl) return
            const total = all.length
            const showing = filtered.length
            if (!total) {
              countEl.textContent = "No projects available"
              return
            }
            if (filterText.trim()) {
              countEl.textContent = showing + " of " + total + " projects"
            } else {
              countEl.textContent = total + " project" + (total === 1 ? "" : "s")
            }
          }
    
          function createProjectItem(p, query) {
            const item = document.createElement("div")
            item.className = "project-customer-item"
            item.setAttribute("role", "option")
            item.dataset.value = p.id
    
            const body = document.createElement("div")
            body.className = "project-customer-item-body"
    
            const nameEl = document.createElement("div")
            nameEl.className = "project-customer-item-name"
            nameEl.innerHTML = highlightCustomerMatch(p.name, query)
            body.appendChild(nameEl)
    
            if (p.customerName) {
              const customerEl = document.createElement("div")
              customerEl.className = "project-customer-item-type"
              customerEl.innerHTML = highlightCustomerMatch("Customer: " + p.customerName, query)
              body.appendChild(customerEl)
            }
    
            const infoEl = document.createElement("span")
            infoEl.className = "project-customer-item-info"
            infoEl.setAttribute("aria-hidden", "true")
            const infoParts = ["ID: " + p.id]
            if (p.customerName) infoParts.push("Customer: " + p.customerName)
            infoEl.setAttribute("title", infoParts.join(" · "))
            infoEl.innerHTML =
              '<svg viewBox="0 0 20 20" width="14" height="14" fill="none" xmlns="http://www.w3.org/2000/svg">' +
              '<circle cx="10" cy="10" r="8" stroke="currentColor" stroke-width="1.4"/>' +
              '<path d="M10 9v5M10 7h.01" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>' +
              "</svg>"
            infoEl.addEventListener("click", function (e) {
              e.stopPropagation()
            })
    
            item.appendChild(body)
            item.appendChild(infoEl)
    
            item.addEventListener("click", function () {
              setProjectById(p.id)
              if (onSelect) onSelect(p)
              closePanel()
            })
            return item
          }
    
          function clearList() {
            if (!listEl) return
            listEl.innerHTML = ""
            rendered = 0
            appendedEndMarker = false
          }
    
          function appendNext() {
            if (!listEl || appendedEndMarker) return
            const filtered = getFilteredProjects()
            updateCount(filtered)
            const next = filtered.slice(rendered, rendered + BATCH)
            next.forEach((p) => {
              listEl.appendChild(createProjectItem(p, filterText))
            })
            rendered += next.length
    
            if (rendered >= filtered.length && !appendedEndMarker) {
              const end = document.createElement("div")
              end.className = "project-customer-end"
              end.textContent = filtered.length
                ? filterText.trim()
                  ? "End of results"
                  : "End of list"
                : "No projects found"
              listEl.appendChild(end)
              appendedEndMarker = true
            }
          }
    
          function refreshList() {
            clearList()
            appendNext()
          }
    
          function openPanel() {
            if (!panel.classList.contains("hidden")) return
            panel.classList.remove("hidden")
            combobox.classList.add("project-customer-combobox--open")
            isOpen = true
            refreshList()
            try {
              setTimeout(function () {
                if (searchInput) searchInput.focus()
              }, 0)
            } catch (_) {}
          }
    
          function closePanel() {
            if (panel.classList.contains("hidden")) return
            panel.classList.add("hidden")
            combobox.classList.remove("project-customer-combobox--open")
            isOpen = false
            filterText = ""
            if (searchInput) searchInput.value = ""
          }
    
          function togglePanel() {
            if (isOpen) closePanel()
            else openPanel()
          }
    
          displayInput.addEventListener("click", function (e) {
            e.preventDefault()
            togglePanel()
          })
    
          if (searchInput) {
            searchInput.addEventListener("input", function () {
              filterText = searchInput.value || ""
              refreshList()
            })
            searchInput.addEventListener("keydown", function (e) {
              if (e.key === "Escape") {
                closePanel()
                displayInput.focus()
              }
            })
            searchInput.addEventListener("click", function (e) {
              e.stopPropagation()
            })
          }
    
          if (listEl) {
            listEl.addEventListener("scroll", function () {
              const threshold = 24
              const filtered = getFilteredProjects()
              if (listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - threshold) {
                if (rendered < filtered.length) appendNext()
              }
            })
          }
    
          document.addEventListener("click", function (e) {
            if (!isOpen) return
            const target = e.target
            if (!target) return
            if (wrap.contains(target)) return
            closePanel()
          })
    
          return { setProjectById }
        }
    
        function renderProjectForm(container) {
          if (!container) return
    
          const wrap = document.createElement("div")
          wrap.className = "answer-section project-form"
    
          const title = document.createElement("h3")
          title.textContent = "Create Project"
          wrap.appendChild(title)
    
          const intro = document.createElement("p")
          intro.className = "project-form-intro"
          intro.textContent =
            "Fill the details below to create a new project."
          wrap.appendChild(intro)
    
          const form = document.createElement("form")
          form.setAttribute("novalidate", "novalidate")
    
          form.innerHTML =
            '<div class="project-row">' +
            '  <label class="project-label">Name <span class="project-required">*</span></label>' +
            '  <input type="text" name="name" class="project-input" placeholder="Test Project/26 API-5899" />' +
            "</div>" +
            '<div class="project-row">' +
            '  <label class="project-label">Customer Name <span class="project-required">*</span></label>' +
            '  <input type="hidden" name="customer_name" value="" />' +
            '  <div class="project-customer-combobox">' +
            '    <input type="text" name="customer_name_display" class="project-input project-customer-display" placeholder="Select customer..." readonly />' +
            '    <div class="project-customer-panel hidden" role="listbox" aria-label="Customers"></div>' +
            "  </div>" +
            "</div>" +
            '<div class="project-actions">' +
            '  <button type="submit" class="project-submit-btn">Create Project</button>' +
            '  <button type="button" class="project-cancel-btn">Cancel</button>' +
            "</div>" +
            '<div class="project-error" aria-live="polite"></div>' +
            '<div class="project-result project-result--answer-match" aria-live="polite"></div>'
    
          wrap.appendChild(form)
          container.appendChild(wrap)
    
          const errorEl = form.querySelector(".project-error")
          const resultEl = form.querySelector(".project-result")
          const cancelBtn = form.querySelector(".project-cancel-btn")
          const submitBtn = form.querySelector(".project-submit-btn")
          const customerHidden = form.querySelector('input[name="customer_name"]')
          const customerDisplay = form.querySelector('input[name="customer_name_display"]')
          const customerPanel = form.querySelector(".project-customer-panel")
    
          function showError(msg) {
            if (!errorEl) return
            if (!msg) {
              errorEl.textContent = ""
              errorEl.style.display = "none"
              return
            }
            errorEl.textContent = msg
            errorEl.style.display = "block"
          }
    
          function showResult(msg) {
            if (!resultEl) return
            if (!msg) {
              resultEl.textContent = ""
              resultEl.style.display = "none"
              return
            }
            resultEl.textContent = msg
            resultEl.style.display = "block"
          }
    
          function resetCreateFormForNewEntry() {
            wrap.classList.remove("project-form--completed")
            try {
              form.reset()
            } catch (_) {}
            try {
              form.querySelectorAll("input, select, textarea, button").forEach(function (el) {
                el.disabled = false
              })
            } catch (_) {}
            if (submitBtn) {
              submitBtn.disabled = false
              submitBtn.textContent = "Create Project"
            }
            try {
              const scroller = document.querySelector(".chat-messages-wrapper")
              if (scroller) scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" })
            } catch (_) {}
          }
    
          async function initCustomerDropdown() {
            if (!customerHidden || !customerDisplay || !customerPanel) return
    
            try {
              const customers = await fetchCustomersViaApi()
              setupCustomerCombobox({
                wrap: wrap,
                combobox: form.querySelector(".project-customer-combobox"),
                hiddenInput: customerHidden,
                displayInput: customerDisplay,
                panel: customerPanel,
                customers: customers.map((c) => ({
                  name: c && c.name,
                  id: c && (c.id || c.customer_id),
                  entity_type: c && c.entity_type,
                })),
                placeholder: "Select customer...",
              })
            } catch (err) {
              // Fallback to plain text input (same name) so create-project continues to work even if API fails
              const holder = form.querySelector(".project-customer-combobox")
              if (holder) {
                const input = document.createElement("input")
                input.type = "text"
                input.name = "customer_name"
                input.className = "project-input"
                input.placeholder = "Customer name"
                holder.replaceWith(input)
                if (customerHidden) customerHidden.remove()
              }
              showError(
                (err && err.message
                  ? `Could not load customers list: ${err.message}`
                  : "Could not load customers list. You can type customer name manually.")
              )
            }
          }
    
          form.addEventListener("submit", async function (e) {
            e.preventDefault()
            showError("")
            showResult("")
    
            const result = buildProjectPayloadFromForm(form)
            if (!result.ok) { 
              showError(result.errors.join(" "))
              return
            }
    
            let succeeded = false
            try {
              if (submitBtn) {
                submitBtn.disabled = true
                submitBtn.textContent = "Creating..."
              }
    
              await createProjectViaApi(result.payload)
              const createdProjectName = (result.payload && result.payload.name ? String(result.payload.name) : "").trim()
              const createdCustomerName = (result.payload && result.payload.customer_name ? String(result.payload.customer_name) : "").trim()
              const createdProjectNo = (result.payload && result.payload.project_no ? String(result.payload.project_no) : "").trim()
              saveLastChatbotProjectNo(createdProjectNo)
              const successMsg =
                'Project "' +
                (createdProjectName || "N/A") +
                '" (No: ' +
                (createdProjectNo || "N/A") +
                ') for customer "' +
                (createdCustomerName || "N/A") +
                '" created successfully.'
              showResult(successMsg)
              resetCreateFormForNewEntry()
              succeeded = true
            } catch (err) {
              showError(err && err.message ? err.message : "Could not create project. Please try again.")
            } finally {
              if (submitBtn && !succeeded) {
                submitBtn.disabled = false
                submitBtn.textContent = "Create Project"
              }
            }
          })
    
          if (cancelBtn) {
            cancelBtn.addEventListener("click", function () {
              wrap.remove()
            })
          }
    
          // Load dropdown options on open
          // (If API fails, we automatically downgrade to text input.)
          initCustomerDropdown()
    
          return wrap
        }
    
        function renderCopyProjectUnavailableNotice(container) {
          if (!container) return null
          const wrap = document.createElement("div")
          wrap.className = "answer-section project-copy-form project-copy-form--unavailable"
          const title = document.createElement("h3")
          title.textContent = "Copy and Create Project"
          wrap.appendChild(title)
          const intro = document.createElement("p")
          intro.className = "project-form-intro"
          intro.textContent = COPY_PROJECT_UNAVAILABLE_MESSAGE
          wrap.appendChild(intro)
          container.appendChild(wrap)
          return wrap
        }

        function renderCopyProjectForm(container) {
          if (!container) return
          if (!COPY_PROJECT_ENABLED) {
            return renderCopyProjectUnavailableNotice(container)
          }

          const wrap = document.createElement("div")
          wrap.className = "answer-section project-copy-form"

          const title = document.createElement("h3")
          title.textContent = "Copy and Create Project"
          wrap.appendChild(title)

          const intro = document.createElement("p")
          intro.className = "project-form-intro"
          intro.textContent =
            "Enter the source Project ID and new details to copy and create a Project."
          wrap.appendChild(intro)
    
          const form = document.createElement("form")
          form.setAttribute("novalidate", "novalidate")
          form.innerHTML =
            '<div class="project-row">' +
            '  <label class="project-label">Copy From Project <span class="project-required">*</span></label>' +
            '  <input type="hidden" name="copy_from_project_id" value="" />' +
            '  <div class="project-customer-combobox">' +
            '    <input type="text" name="copy_from_project_id_display" class="project-input project-customer-display" placeholder="Select project..." readonly />' +
            '    <div class="project-customer-panel hidden" role="listbox" aria-label="Projects"></div>' +
            "  </div>" +
            "</div>" +
            '<div class="project-row">' +
            '  <label class="project-label">New Project Name <span class="project-required">*</span></label>' +
            '  <input type="text" name="name" class="project-input" placeholder="Project/1638-Test-CopyCreate-590" />' +
            "</div>" +
            '<div class="project-row">' +
            '  <label class="project-label">Customer Name <span class="project-required">*</span></label>' +
            '  <input type="hidden" name="customer_name" value="" />' +
            '  <div class="project-customer-combobox">' +
            '    <input type="text" name="customer_name_display" class="project-input project-customer-display" placeholder="Select customer..." readonly />' +
            '    <div class="project-customer-panel hidden" role="listbox" aria-label="Customers"></div>' +
            "  </div>" +
            "</div>" +
            '<div class="project-actions">' +
            '  <button type="submit" class="project-submit-btn">Copy and open BOM</button>' +
            '  <button type="button" class="project-cancel-btn">Cancel</button>' +
            "</div>" +
            '<div class="project-error" aria-live="polite"></div>' +
            '<div class="project-result project-result--answer-match" aria-live="polite"></div>'
    
          wrap.appendChild(form)
          container.appendChild(wrap)
    
          const errorEl = form.querySelector(".project-error")
          const resultEl = form.querySelector(".project-result")
          const cancelBtn = form.querySelector(".project-cancel-btn")
          const submitBtn = form.querySelector(".project-submit-btn")
          const copyFromHidden = form.querySelector('input[name="copy_from_project_id"]')
          const copyFromDisplay = form.querySelector('input[name="copy_from_project_id_display"]')
          const copyFromPanel = form.querySelector('.project-customer-panel[aria-label="Projects"]')
          const customerHidden = form.querySelector('input[name="customer_name"]')
          const customerDisplay = form.querySelector('input[name="customer_name_display"]')
          const customerPanel = form.querySelector('.project-customer-panel[aria-label="Customers"]')
    
          function showError(msg) {
            if (!errorEl) return
            if (!msg) {
              errorEl.textContent = ""
              errorEl.style.display = "none"
              return
            }
            errorEl.textContent = msg
            errorEl.style.display = "block"
          }
    
          function showResult(msg) {
            if (!resultEl) return
            if (!msg) {
              resultEl.textContent = ""
              resultEl.style.display = "none"
              return
            }
            resultEl.textContent = msg
            resultEl.style.display = "block"
          }
    
          function resetCopyFormForNewEntry() {
            wrap.classList.remove("project-form--completed")
            try {
              form.reset()
            } catch (_) {}
            const customerDisp = form.querySelector('input[name="customer_name_display"]')
            if (customerDisp) {
              try {
                customerDisp.dispatchEvent(new Event("input", { bubbles: true }))
              } catch (_) {}
            }
            try {
              form.querySelectorAll("input, select, textarea, button").forEach(function (el) {
                el.disabled = false
              })
            } catch (_) {}
            if (submitBtn) {
              submitBtn.disabled = false
              submitBtn.textContent = "Copy and open BOM"
            }
            try {
              const scroller = document.querySelector(".chat-messages-wrapper")
              if (scroller) scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" })
            } catch (_) {}
          }
    
          async function initCopyCustomerDropdown() {
            if (!customerHidden || !customerDisplay || !customerPanel) return null
            try {
              const customers = await fetchCustomersViaApi()
              const all = customers
                .map((c) => {
                  const name = (c && c.name ? String(c.name) : "").trim()
                  const id = (c && c.customer_id ? String(c.customer_id) : "").trim()
                  const entity_type = (c && c.entity_type ? String(c.entity_type) : "").trim()
                  return name ? { name, id, entity_type } : null
                })
                .filter(Boolean)
    
              return setupCustomerCombobox({
                wrap: wrap,
                combobox: customerDisplay.closest(".project-customer-combobox"),
                hiddenInput: customerHidden,
                displayInput: customerDisplay,
                panel: customerPanel,
                customers: all,
                placeholder: "Select customer...",
              })
            } catch (err) {
              const holder = customerDisplay && customerDisplay.closest(".project-customer-combobox")
              if (holder) {
                const input = document.createElement("input")
                input.type = "text"
                input.name = "customer_name"
                input.className = "project-input"
                input.placeholder = "Customer name"
                holder.replaceWith(input)
                if (customerHidden) customerHidden.remove()
              }
              showError(
                (err && err.message
                  ? `Could not load customers list: ${err.message}`
                  : "Could not load customers list. You can type customer name manually.")
              )
              return null
            }
          }
    
          async function initProjectIdDropdown() {
            if (!copyFromHidden || !copyFromDisplay || !copyFromPanel) return
            try {
              const customerApi = await initCopyCustomerDropdown()
              const projects = await fetchProjectsViaApi()
              const all = projects
                .map((p) => {
                  const id = (p && p.id ? String(p.id) : "").trim()
                  const name = (p && p.name ? String(p.name) : "").trim()
                  const customerName = (p && p.customer_name ? String(p.customer_name) : "").trim()
                  return id && name ? { id, name, customer_name: customerName } : null
                })
                .filter(Boolean)
    
              const newProjectNameEl = form.querySelector('input[name="name"]')
    
              setupProjectCombobox({
                wrap: wrap,
                combobox: copyFromDisplay.closest(".project-customer-combobox"),
                hiddenInput: copyFromHidden,
                displayInput: copyFromDisplay,
                panel: copyFromPanel,
                projects: all,
                placeholder: "Select project...",
                onSelect: function (p) {
                  if (newProjectNameEl) newProjectNameEl.value = "Copy_" + (p.name || "")
                  if (customerApi && typeof customerApi.setCustomerByName === "function") {
                    customerApi.setCustomerByName(p.customerName || "")
                  } else {
                    const customerNameEl = form.querySelector('input[name="customer_name"]')
                    if (customerNameEl) customerNameEl.value = p.customerName || ""
                  }
                },
              })
            } catch (err) {
              const holder = copyFromDisplay && copyFromDisplay.closest(".project-customer-combobox")
              if (holder) {
                const input = document.createElement("input")
                input.type = "number"
                input.name = "copy_from_project_id"
                input.className = "project-input"
                input.placeholder = "190"
                holder.replaceWith(input)
                if (copyFromHidden) copyFromHidden.remove()
              }
              showError(
                (err && err.message
                  ? `Could not load project list: ${err.message}`
                  : "Could not load project list. You can type Project ID manually.")
              )
            }
          }
    
          form.addEventListener("submit", async function (e) {
            e.preventDefault()
            showError("")
            showResult("")
    
            const copyFromStr = (form.querySelector('[name="copy_from_project_id"]')?.value || "").trim()
            const name = (form.querySelector('[name="name"]')?.value || "").trim()
            const customerHiddenVal = (form.querySelector('[name="customer_name"]')?.value || "").trim()
            const customerDisplayVal = (form.querySelector('[name="customer_name_display"]')?.value || "").trim()
            const customerName = normalizeCustomerName(customerHiddenVal || customerDisplayVal)
    
            const errors = []
            if (!copyFromStr) errors.push("Copy From Project is required.")
            const copyFromId = copyFromStr ? parseInt(copyFromStr, 10) : NaN
            if (!Number.isFinite(copyFromId) || copyFromId <= 0) errors.push("Copy From Project must be a positive number.")
            if (!name) errors.push("New Project Name is required.")
            if (!customerName) errors.push("Customer Name is required.")
    
            if (errors.length) {
              showError(errors.join(" "))
              return
            }
    
            const payload = {
              copy_from_project_id: copyFromId,
              name: name,
              customer_name: customerName,
              status: "quotation",
              project_no: generateChatbotProjectNo(),
              domain_chatbot: (
                (document.getElementById("domain_chatbot") && document.getElementById("domain_chatbot").value) ||
                (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) ||
                ""
              ).trim(),
              username_chatbot: (
                (document.getElementById("username_chatbot") && document.getElementById("username_chatbot").value) ||
                (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) ||
                ""
              ).trim(),
              api_key_chatbot: (
                (document.getElementById("api_key_chatbot") && document.getElementById("api_key_chatbot").value) ||
                (typeof window !== "undefined" && window.QUOTEPLAN_API_KEY_CHATBOT) ||
                ""
              ).trim(),
            }
    
            let copySucceeded = false
            try {
              if (submitBtn) {
                submitBtn.disabled = true
                submitBtn.textContent = "Processing..."
              }
              const data = await copyProjectViaApi(payload)
              const copiedProjectName = (payload && payload.name ? String(payload.name) : "").trim()
              const copiedCustomerName = (payload && payload.customer_name ? String(payload.customer_name) : "").trim()
              const copiedProjectNo = (payload && payload.project_no ? String(payload.project_no) : "").trim()
              saveLastChatbotProjectNo(copiedProjectNo)
              const msg =
                'Project "' +
                (copiedProjectName || "N/A") +
                '" (No: ' +
                (copiedProjectNo || "N/A") +
                ') for customer "' +
                (copiedCustomerName || "N/A") +
                '" copied and created successfully. If you want to add more items, drag and drop from the left panel to the right panel and click Save.'
              showResult(msg)
    
              // If QuotePlan project.js is present on this page, open the BOM for the newly created project.
              const projectIdRaw = data && data.project_id
              const projectId = projectIdRaw ? parseInt(projectIdRaw, 10) : NaN
              if (Number.isFinite(projectId) && projectId > 0) {
                const canOpenBOM = await ensureQuoteplanProjectJsLoaded()
                if (canOpenBOM) {
                  try {
                    // QuotePlan's BOM scripts commonly rely on `site_url` global.
                    // Chatbot pages usually don't define it, so we inject from instance.
                    if (typeof window.site_url !== "string" || !window.site_url) {
                      const inst = _getQuoteplanInstanceLikeFolder()
                      const base = _quoteplanBaseUrls()[0] || "https://quoteplan.net"
                      window.site_url = inst ? `${base}/${inst}` : base
                    }
    
                    // Keep legacy copy-flow state expected by project.js but guard
                    // against duplicate opens that can race Designer disposal/init.
                    const copyFromIdRaw = payload && payload.copy_from_project_id
                    const copyFromId = copyFromIdRaw ? parseInt(copyFromIdRaw, 10) : NaN
                    await openCopiedProjectBomSafely(projectId, copiedProjectName || "", copyFromId)
                  } catch (e) {
                    showError("Project created, but BOM could not be opened automatically.")
                  }
                } else {
                  // Keep success result visible; just inform user BOM auto-open failed.
                  showError(
                    "Project created, but QuotePlan BOM auto-open failed (missing loadSpreadsheetBOM from project.js)."
                  )
                }
              }
              resetCopyFormForNewEntry()
              copySucceeded = true
            } catch (err) {
              showError(
                (err && err.message) || "Could not copy and create project. Please try again."
              )
            } finally {
              if (submitBtn && !copySucceeded) {
                submitBtn.disabled = false
                submitBtn.textContent = "Copy and open BOM"
              }
            }
          })
    
          if (cancelBtn) {
            cancelBtn.addEventListener("click", function () {
              wrap.remove()
            })
          }
    
          initProjectIdDropdown()
    
          return wrap
        }
    
        function attachCreateProjectCta(parentElement, data) {
          if (!parentElement) return
          if (!isProjectCreateReply(data)) return
          if (parentElement.querySelector(".project-cta")) return
        // Project CTA hidden as requested.
        return
        }
    
        function maybeAttachCreateProjectCta(parentElement, data) {
          try {
            attachCreateProjectCta(parentElement, data)
          } catch (err) {
            if (typeof console !== "undefined" && console.error) {
              console.error("Create Project CTA error:", err)
            }
          }
        }
    
        window.ChatbotProject = {
          isProjectCreateReply,
          isCopyProjectEnabled,
          getCopyProjectUnavailableMessage,
          buildProjectPayloadFromForm,
          attachCreateProjectCta,
          maybeAttachCreateProjectCta,
          renderProjectForm,
          renderCopyProjectForm,
          renderProjectGraphsForm,
          renderProjectCountsChart,
          renderProjectPnlTable,
          renderProjectListTable,
        }
      })()
    
    