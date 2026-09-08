/* ================================================================
   QUOTEPLAN AI ASSISTANT - MODERN UI JAVASCRIPT
   Direct /api (no proxy). Set window.QUOTEPLAN_CHATBOT_API_URL etc. before load.
   ================================================================ */

/* Global Elements */
const messagesContainer = document.getElementById("messagesContainer")
const questionInput = document.getElementById("questionInput")
const chatForm = document.getElementById("chatForm")
const sendBtn = document.getElementById("sendBtn")
const chatToggleBtn = document.getElementById("chatToggleBtn")
const chatWidget = document.getElementById("chatWidget")
const chatCloseBtn = document.getElementById("chatCloseBtn")
const chatMinimizeBtn = document.getElementById("chatMinimizeBtn")
const chatFullscreenBtn = document.getElementById("chatFullscreenBtn")
const chatMenuBtn = document.getElementById("chatMenuBtn")
const unreadBadge = document.getElementById("unreadBadge")
const chatMessagesWrapper = document.querySelector(".chat-messages-wrapper")
const closeChatModal = document.getElementById("closeChatModal")
const clearAndCloseBtn = document.getElementById("clearAndCloseBtn")
const keepAndCloseBtn = document.getElementById("keepAndCloseBtn")
const cancelCloseBtn = document.getElementById("cancelCloseBtn")
const charCountEl = document.getElementById("charCount")
const feedbackScreen = document.getElementById("feedbackScreen")
const feedbackStars = document.getElementById("feedbackStars")
const feedbackRatingText = document.getElementById("feedbackRatingText")
const feedbackSubmitBtn = document.getElementById("feedbackSubmitBtn")
const feedbackSkipBtn = document.getElementById("feedbackSkipBtn")
const responsibleAiModal = document.getElementById("responsibleAiModal")
const responsibleAiCloseBtn = document.getElementById("responsibleAiCloseBtn")

/** Max characters allowed for the question input (must match input maxlength). */
const QUESTION_MAX_LENGTH = 150

let conversationCount = 0
let unreadCount = 0
let isAnswerInProgress = false

const DEFAULT_TOP_K = 15
const SESSION_STORAGE_KEY = "quoteplan_session_id"
const FULLSCREEN_PREF_KEY = "quoteplan_chat_fullscreen_v1"
const CHAT_HISTORY_MAX_ITEMS = 60
const CHAT_HISTORY_MAX_CHARS = 450000
const CHAT_HISTORY_MAX_SESSIONS = 20

const ICON_FULLSCREEN_ON =
  '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z" fill="currentColor"/></svg>'
const ICON_FULLSCREEN_OFF =
  '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M5 16h3v3h2v-5H5v2zm3-8H5v2h5V5H8v3zm6 11h2v-3h3v-2h-5v5zm2-11V5h-2v5h5V8h-3z" fill="currentColor"/></svg>'
const ICON_CHAT_DOWNLOAD =
  '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M19 9h-4V3H9v6H5l7 7 7-7zM5 18v2h14v-2H5z" fill="currentColor"/></svg>'
const ICON_CHAT_DELETE =
  '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z" fill="currentColor"/></svg>'

let chatSidebarEl = null
let chatSidebarListEl = null
let suppressHistoryAutosave = false
let chatHistorySearchQuery = ""
let renameTargetSessionId = null

// Set window.QUOTEPLAN_CHATBOT_API_URL, HEALTH_URL, FEEDBACK_URL before script load (e.g. /api, /health, /api/feedback).
// No proxy: direct same-origin API.
const CHATBOT_CONFIG = (function () {
  var loc = typeof window !== "undefined" && window.location
  var origin = loc && loc.origin ? loc.origin : ""
  return {
    apiUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_API_URL)
      ? window.QUOTEPLAN_CHATBOT_API_URL
      : (origin + "/api/chat"),
    intentUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_INTENT_URL)
      ? window.QUOTEPLAN_CHATBOT_INTENT_URL
      : (origin + "/api/intent"),
    healthUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_HEALTH_URL)
      ? window.QUOTEPLAN_CHATBOT_HEALTH_URL
      : (origin + "/api/health"),
    fetchTimeoutMs: 180000,
    feedbackUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_FEEDBACK_URL)
      ? window.QUOTEPLAN_CHATBOT_FEEDBACK_URL
      : (origin + "/api/feedback"),
    liveQaUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_LIVE_QA_URL)
      ? window.QUOTEPLAN_CHATBOT_LIVE_QA_URL
      : ""
  }
})()

const TYPING = {
  baseSpeed: 8,
  chunkSize: 3,
  spaceMultiplier: 0.4,
  punctuationMultiplier: 1.8
}

const TYPING_LIMITS = {
  maxChars: 1200,
  maxSteps: 10
}

function safeNowMs() {
  try {
    const n = Date.now()
    if (typeof n === "number" && Number.isFinite(n)) return Math.floor(n)
    if (n instanceof Date) return n.getTime()
    const parsed = Number(n)
    if (Number.isFinite(parsed)) return Math.floor(parsed)
  } catch (_) {}
  try {
    return new Date().getTime()
  } catch (_) {
    return 1
  }
}

function safeBase36FromNow() {
  const now = safeNowMs()
  return Number(now > 0 ? now : 1).toString(36)
}

/** Yield to the event loop so the browser stays responsive (avoids "Page Unresponsive" dialog). */
function yieldToMain() {
  return new Promise((resolve) => {
    if (typeof requestAnimationFrame !== "undefined") requestAnimationFrame(resolve)
    else setTimeout(resolve, 0)
  })
}

function shouldAnimateTyping(data) {
  if (!isChatOpen() || !isPageVisible()) return false
  const steps = Array.isArray(data.steps) ? data.steps : []
  const stepsText = steps.length ? steps.join("") : ""
  const totalChars =
    String(data.answer || "").length +
    String(data.short || "").length +
    String(data.follow_up || "").length +
    stepsText.length
  return totalChars <= TYPING_LIMITS.maxChars && steps.length <= TYPING_LIMITS.maxSteps
}

/** True when the bot could not answer from docs — hide video links in the UI. */
function answerIndicatesNoMatch(answer) {
  const a = String(answer || "").trim()
  if (!a || a.length < 20) return true
  const lower = a.toLowerCase()
  const starts = [
    "i'm not quite able to give a clear answer",
    "i couldn't generate an answer",
    "i couldn't find anything in our material",
    "i couldn't find an answer",
    "this is not covered in the document",
    "i don't have information",
    "i do not have information",
  ]
  if (starts.some((s) => lower.startsWith(s))) return true
  const anywhere = [
    "not covered in the document",
    "not from the document",
    "not a feature covered",
    "not available in quoteplan",
    "please try rephrasing",
    "try rephrasing or ask",
    "no relevant information",
    "the document does not mention",
    "the context does not contain",
  ]
  return anywhere.some((m) => lower.includes(m))
}

function getSessionId() {
  try {
    const existing = localStorage.getItem(SESSION_STORAGE_KEY)
    if (existing) return existing
    const generated = `web_${safeBase36FromNow()}_${Math.random().toString(36).slice(2, 10)}`
    localStorage.setItem(SESSION_STORAGE_KEY, generated)
    return generated
  } catch (err) {
    return `web_${safeBase36FromNow()}_${Math.random().toString(36).slice(2, 10)}`
  }
}

/** Get display name for greeting (prefer #fullname_chatbot; else #username_chatbot / globals). Returns "" if empty or placeholder. */
function getChatbotDisplayName() {
  const fullEl = document.getElementById("fullname_chatbot")
  const fullVal =
    (fullEl && fullEl.value) ||
    (typeof window !== "undefined" && window.QUOTEPLAN_USER_FULLNAME_CHATBOT) ||
    ""
  const nameFull = String(fullVal).trim()
  if (nameFull && !/^(fullname_chatbot|guest-user|guest)$/i.test(nameFull)) return nameFull
  const el = document.getElementById("username_chatbot")
  const val = (el && el.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || ""
  const name = String(val).trim()
  if (!name || /^(username_chatbot|guest-user|guest)$/i.test(name)) return ""
  return name
}

function getChatbotAssetUrl(filename) {
  const base =
    (typeof window.QUOTEPLAN_CHATBOT_ASSETS_BASE === "string" &&
      window.QUOTEPLAN_CHATBOT_ASSETS_BASE.trim()) ||
    (function () {
      const origin = window.location.origin || ""
      if (/^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(origin)) {
        return origin + "/chatbot/assets/"
      }
      const pub =
        (typeof window.QUOTEPLAN_CHATBOT_PUBLIC_URL === "string" && window.QUOTEPLAN_CHATBOT_PUBLIC_URL.trim()) ||
        (window.CHATBOT_ENV && window.CHATBOT_ENV.chatbot_public_url) ||
        origin ||
        "https://quoteplan.ai"
      return String(pub).replace(/\/$/, "") + "/chatbot/assets/"
    })()
  return base.replace(/\/?$/, "/") + filename
}

const EVA_MASCOT_URL = getChatbotAssetUrl("eva-mascot.svg?v=1")

function createEvaMascotImg(className, width, height, src) {
  const img = document.createElement("img")
  img.src = src || EVA_MASCOT_URL
  img.alt = ""
  img.className = className || "eva-mascot-img"
  if (width) img.width = width
  if (height) img.height = height
  img.setAttribute("aria-hidden", "true")
  img.setAttribute("loading", "eager")
  img.setAttribute("decoding", "async")
  return img
}

const QUICK_PROMPTS = [
  { icon: "P", label: "Project list", guideAction: "project-overview" },
  { icon: "O", label: "Pending POs", guideAction: "po-overview" },
  { icon: "+", label: "New project", choiceAction: "project" },
  { icon: "T", label: "Timesheet", guideAction: "timesheet-overview" },
]

/** Greeting title and subtitle based on current username (e.g. "Hi Pramod! I'm Eva AI"). */
function getGreetingLines() {
  const name = getChatbotDisplayName()
  const title = name ? "Hi " + name + "! I'm Eva AI" : "Hi! I'm Eva AI"
  const subtitle = "Pick a quick start below or type your question — I'm here to help."
  return { title, subtitle }
}

function removeQuickPrompts() {
  if (!messagesContainer) return
  const el = messagesContainer.querySelector(".quick-prompts")
  if (el) el.remove()
}

function dismissGreetingAndQuickPrompts() {
  if (!messagesContainer) return
  const greeting = messagesContainer.querySelector(".message-greeting")
  const prompts = messagesContainer.querySelector(".quick-prompts")
  if (greeting) greeting.classList.add("animating")
  if (prompts) prompts.classList.add("animating")
  if (greeting || prompts) {
    setTimeout(function () {
      if (greeting) greeting.remove()
      if (prompts) prompts.remove()
    }, 380)
  }
}

function renderQuickPrompts() {
  if (!messagesContainer) return
  removeQuickPrompts()
  const div = document.createElement("div")
  div.className = "quick-prompts"
  for (let i = 0; i < QUICK_PROMPTS.length; i++) {
    const p = QUICK_PROMPTS[i]
    const btn = document.createElement("button")
    btn.type = "button"
    btn.className = "quick-prompt-btn"
    if (p.guideAction) btn.setAttribute("data-guide-action", p.guideAction)
    if (p.choiceAction) btn.setAttribute("data-choice-action", p.choiceAction)
    if (p.text) btn.setAttribute("data-prompt-text", p.text)
    btn.innerHTML =
      '<span class="prompt-icon">' + escapeHtml(p.icon) + "</span>" +
      '<span class="prompt-label">' + escapeHtml(p.label) + "</span>"
    div.appendChild(btn)
  }
  messagesContainer.appendChild(div)
}

function handleQuickPromptClick(btn) {
  if (!btn) return
  const guideAction = btn.getAttribute("data-guide-action")
  const choiceAction = btn.getAttribute("data-choice-action")
  dismissGreetingAndQuickPrompts()
  if (guideAction) {
    showProjectTaskGuideFromMenu(guideAction)
    return
  }
  if (choiceAction === "project") {
    showProjectChoiceCardFromMenu()
    return
  }
  const text = btn.getAttribute("data-prompt-text") || btn.textContent.trim()
  if (!text || !questionInput || !chatForm) return
  questionInput.value = text
  chatForm.dispatchEvent(new Event("submit"))
}

function showEmptyChatState() {
  if (!messagesContainer) return
  let greeting = messagesContainer.querySelector(".message-greeting")
  if (!greeting) {
    greeting = document.createElement("div")
    greeting.className = "message-greeting"
    greeting.id = "greetingMessage"
    messagesContainer.appendChild(greeting)
  }
  renderGreetingContent(greeting)
  renderQuickPrompts()
}

function renderGreetingContent(greetingEl) {
  if (!greetingEl) return
  const lines = getGreetingLines()
  greetingEl.innerHTML = ""
  const avatarWrap = document.createElement("div")
  avatarWrap.className = "greeting-avatar"
  avatarWrap.setAttribute("aria-hidden", "true")
  avatarWrap.appendChild(createEvaMascotImg("eva-mascot-greeting", 88, 88, EVA_MASCOT_URL))
  greetingEl.appendChild(avatarWrap)
  const h2 = document.createElement("h2")
  h2.textContent = lines.title
  greetingEl.appendChild(h2)
  const p = document.createElement("p")
  p.textContent = lines.subtitle
  greetingEl.appendChild(p)
}

/** Update the on-screen greeting message and header with current username. */
function updateGreetingWithUsername() {
  const name = getChatbotDisplayName()
  const greetingEl = document.getElementById("greetingMessage")
  if (greetingEl) renderGreetingContent(greetingEl)
  if (
    greetingEl &&
    conversationCount === 0 &&
    messagesContainer &&
    !messagesContainer.querySelector(".quick-prompts")
  ) {
    renderQuickPrompts()
  }
  const headerNameEl = document.getElementById("chatHeaderUserName")
  if (headerNameEl) headerNameEl.textContent = name ? name + " · " : ""
}

function getChatHistoryStorageKey() {
  try {
    const el = document.getElementById("domain_chatbot")
    const u = document.getElementById("username_chatbot")
    const d = ((el && el.value) || "") + "\t" + ((u && u.value) || "")
    let h = 0
    for (let i = 0; i < d.length; i++) h = ((h << 5) - h + d.charCodeAt(i)) | 0
    return "quoteplan_chat_hist_v1_" + String(h)
  } catch (_) {
    return "quoteplan_chat_hist_v1_default"
  }
}

let saveChatHistoryTimer = null
let chatHistoryState = null

function getChatPreviewText(items) {
  if (!Array.isArray(items)) return "New chat"
  for (let i = 0; i < items.length; i++) {
    const it = items[i]
    if (it && it.role === "user" && it.text) return String(it.text).slice(0, 70)
  }
  return "New chat"
}

function createSessionFromItems(items) {
  const now = safeNowMs()
  const arr = Array.isArray(items) ? items.slice(-CHAT_HISTORY_MAX_ITEMS) : []
  return {
    id: "chat_" + safeBase36FromNow() + "_" + Math.random().toString(36).slice(2, 8),
    title: getChatPreviewText(arr),
    titleCustom: false,
    updatedAt: now,
    items: arr,
  }
}

function loadChatHistoryState() {
  if (chatHistoryState) return chatHistoryState
  const fallback = { v: 2, activeId: "", sessions: [createSessionFromItems([])] }
  try {
    const raw = localStorage.getItem(getChatHistoryStorageKey())
    if (!raw) {
      chatHistoryState = fallback
      chatHistoryState.activeId = chatHistoryState.sessions[0].id
      return chatHistoryState
    }
    const data = JSON.parse(raw)
    if (data && data.v === 2 && Array.isArray(data.sessions) && data.sessions.length > 0) {
      const sessions = data.sessions.slice(0, CHAT_HISTORY_MAX_SESSIONS).map(function (s) {
        const items = Array.isArray(s.items) ? s.items.slice(-CHAT_HISTORY_MAX_ITEMS) : []
        return {
          id: String(s.id || createSessionFromItems([]).id),
          title: String(s.title || getChatPreviewText(items)).slice(0, 90),
          titleCustom: !!s.titleCustom,
          updatedAt: Number(s.updatedAt || Date.now()),
          items: items,
        }
      })
      const activeId = sessions.some(function (s) { return s.id === data.activeId }) ? data.activeId : sessions[0].id
      chatHistoryState = { v: 2, activeId: activeId, sessions: sessions }
      return chatHistoryState
    }
    // Migrate old single-chat format
    if (data && Array.isArray(data.items)) {
      const s = createSessionFromItems(data.items)
      chatHistoryState = { v: 2, activeId: s.id, sessions: [s] }
      return chatHistoryState
    }
  } catch (_) {}
  chatHistoryState = fallback
  chatHistoryState.activeId = chatHistoryState.sessions[0].id
  return chatHistoryState
}

function persistChatHistoryState() {
  try {
    const st = loadChatHistoryState()
    while (st.sessions.length > CHAT_HISTORY_MAX_SESSIONS) st.sessions.pop()
    let payload = JSON.stringify(st)
    while (payload.length > CHAT_HISTORY_MAX_CHARS && st.sessions.length > 1) {
      st.sessions.pop()
      payload = JSON.stringify(st)
    }
    if (payload.length <= CHAT_HISTORY_MAX_CHARS) localStorage.setItem(getChatHistoryStorageKey(), payload)
  } catch (_) {}
}

function isBrowserReload() {
  try {
    if (typeof performance !== "undefined" && performance.getEntriesByType) {
      const nav = performance.getEntriesByType("navigation")
      if (nav && nav.length > 0 && nav[0] && nav[0].type) return nav[0].type === "reload"
    }
    // Older fallback
    if (typeof performance !== "undefined" && performance.navigation && typeof performance.navigation.type === "number") {
      // 1 = TYPE_RELOAD
      return performance.navigation.type === 1
    }
  } catch (_) {}
  return false
}

function clearChatHistoryStorage() {
  try {
    // Remove both current (v1) and optional older keys.
    const keys = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (!k) continue
      if (k === "quoteplan_chat_history" || k.startsWith("quoteplan_chat_hist_v1_")) keys.push(k)
    }
    keys.forEach(function (k) { localStorage.removeItem(k) })
  } catch (_) {}
}

function getActiveSession() {
  const st = loadChatHistoryState()
  let s = st.sessions.find(function (x) { return x.id === st.activeId })
  if (!s) {
    s = createSessionFromItems([])
    st.sessions.unshift(s)
    st.activeId = s.id
  }
  return s
}
function scheduleSaveChatHistory() {
  if (suppressHistoryAutosave) return
  if (saveChatHistoryTimer) clearTimeout(saveChatHistoryTimer)
  saveChatHistoryTimer = setTimeout(function () {
    saveChatHistoryTimer = null
    saveChatHistory()
  }, 500)
}

function collectChatHistoryFromDOM() {
  if (!messagesContainer) return []
  const items = []
  const ch = messagesContainer.children
  for (let i = 0; i < ch.length; i++) {
    const node = ch[i]
    if (!node.classList || !node.classList.contains("message")) continue
    if (node.id === "loading-indicator") continue
    const body = node.querySelector(".message-body")
    if (!body) continue
    if (node.classList.contains("user-message")) {
      const c = node.querySelector(".message-content")
      const text = c ? c.innerText.trim() : ""
      if (text) items.push({ role: "user", text: text })
    } else if (node.classList.contains("bot-message")) {
      const html = body.innerHTML
      if (html && html.replace(/\s/g, "").length) items.push({ role: "bot", bodyHtml: html })
    }
  }
  if (items.length > CHAT_HISTORY_MAX_ITEMS) return items.slice(-CHAT_HISTORY_MAX_ITEMS)
  return items
}

function htmlToPlainText(html) {
  const tmp = document.createElement("div")
  tmp.innerHTML = html
  return tmp.innerText.replace(/\n{3,}/g, "\n\n").trim()
}

function sanitizeChatExportFilename(name) {
  const safe = String(name || "chat")
    .replace(/[^\w\s-]/g, "")
    .trim()
    .replace(/\s+/g, "-")
    .slice(0, 50)
  return safe || "chat"
}

function buildChatExportText(items, title) {
  const lines = [
    "QuotePlan Eva AI — Chat Export",
    "Title: " + String(title || "New chat"),
    "Exported: " + new Date().toLocaleString(),
    "",
  ]
  const arr = Array.isArray(items) ? items : []
  if (arr.length === 0) {
    lines.push("No messages in this chat.")
    return lines.join("\n")
  }
  for (let i = 0; i < arr.length; i++) {
    const it = arr[i]
    if (it.role === "user" && it.text) {
      lines.push("You:", String(it.text).trim(), "")
    } else if (it.role === "bot" && it.bodyHtml) {
      const text = htmlToPlainText(it.bodyHtml)
      if (text) lines.push("Eva AI:", text, "")
    }
  }
  return lines.join("\n").trim() + "\n"
}

function downloadTextFile(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType || "text/plain;charset=utf-8" })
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

function downloadChatSession(sessionId) {
  saveChatHistory()
  const st = loadChatHistoryState()
  const session = st.sessions.find(function (s) { return s.id === sessionId })
  if (!session) return
  let items = Array.isArray(session.items) ? session.items : []
  if (sessionId === st.activeId) {
    const live = collectChatHistoryFromDOM()
    if (live.length) items = live
  }
  const title = String(session.title || "New chat")
  const text = buildChatExportText(items, title)
  const stamp = new Date().toISOString().slice(0, 10)
  const filename = sanitizeChatExportFilename(title) + "-" + stamp + ".txt"
  downloadTextFile(filename, text)
}

function saveChatHistory() {
  try {
    const items = collectChatHistoryFromDOM()
    const st = loadChatHistoryState()
    const active = getActiveSession()
    active.items = items
    active.updatedAt = Date.now()
    if (!active.titleCustom) active.title = getChatPreviewText(items)
    st.sessions.sort(function (a, b) { return (b.updatedAt || 0) - (a.updatedAt || 0) })
    st.activeId = active.id
    persistChatHistoryState()
    renderChatHistorySidebar()
  } catch (_) {}
}

function renderSessionItemsToDOM(items) {
  if (!messagesContainer) return false
  suppressHistoryAutosave = true
  try {
    messagesContainer.innerHTML = ""
    const greeting = messagesContainer.querySelector(".message-greeting")
    if (greeting) greeting.remove()
    const prompts = messagesContainer.querySelector(".quick-prompts")
    if (prompts) prompts.remove()
    for (let j = 0; j < items.length; j++) {
      const it = items[j]
      if (it.role === "user" && it.text) {
        addMessage(it.text, true, false)
      } else if (it.role === "bot" && it.bodyHtml) {
        const messageDiv = document.createElement("div")
        messageDiv.className = "message bot-message"
        const body = document.createElement("div")
        body.className = "message-body"
        body.innerHTML = it.bodyHtml
        messageDiv.appendChild(body)
        messagesContainer.appendChild(messageDiv)
      }
    }
    conversationCount = items.filter(function (x) {
      return x.role === "user"
    }).length
    if (items.length === 0) {
      showEmptyChatState()
    }
    return true
  } catch (_) {
    return false
  } finally {
    suppressHistoryAutosave = false
  }
}

function tryRestoreChatHistory() {
  const active = getActiveSession()
  const ok = renderSessionItemsToDOM(active.items || [])
  renderChatHistorySidebar()
  return ok
}

function switchToChatSession(sessionId) {
  if (!sessionId) return
  saveChatHistory()
  const st = loadChatHistoryState()
  const target = st.sessions.find(function (s) { return s.id === sessionId })
  if (!target) return
  st.activeId = target.id
  target.updatedAt = Date.now()
  st.sessions.sort(function (a, b) { return (b.updatedAt || 0) - (a.updatedAt || 0) })
  persistChatHistoryState()
  renderSessionItemsToDOM(target.items || [])
  renderChatHistorySidebar()
  scrollToBottom()
  if (questionInput) questionInput.focus()
}

function startNewChatSession() {
  saveChatHistory()
  const st = loadChatHistoryState()
  const s = createSessionFromItems([])
  st.sessions.unshift(s)
  st.activeId = s.id
  persistChatHistoryState()
  renderSessionItemsToDOM([])
  renderChatHistorySidebar()
  if (questionInput) questionInput.focus()
}

function sessionMatchesSearch(s, q) {
  if (!q) return true
  const title = String(s.title || "").toLowerCase()
  if (title.indexOf(q) >= 0) return true
  const items = s.items || []
  for (let k = 0; k < items.length; k++) {
    const it = items[k]
    if (it && it.role === "user" && it.text && String(it.text).toLowerCase().indexOf(q) >= 0) return true
    if (it && it.role === "bot" && it.bodyHtml) {
      const plain = String(it.bodyHtml).replace(/<[^>]+>/g, " ").toLowerCase()
      if (plain.indexOf(q) >= 0) return true
    }
  }
  return false
}

function deleteChatSession(sessionId) {
  if (!sessionId) return
  if (!window.confirm("Delete this chat? This cannot be undone.")) return
  saveChatHistory()
  const st = loadChatHistoryState()
  const idx = st.sessions.findIndex(function (s) { return s.id === sessionId })
  if (idx < 0) return
  const wasActive = st.activeId === sessionId
  st.sessions.splice(idx, 1)
  if (st.sessions.length === 0) st.sessions.push(createSessionFromItems([]))
  if (wasActive) {
    st.activeId = st.sessions[0].id
    renderSessionItemsToDOM(st.sessions[0].items || [])
  }
  persistChatHistoryState()
  renderChatHistorySidebar()
  scrollToBottom()
  if (questionInput) questionInput.focus()
}

function hideRenameChatModal() {
  renameTargetSessionId = null
  const modal = document.getElementById("chatRenameModal")
  if (modal) modal.classList.remove("show")
}

function applyRenameChat() {
  if (!renameTargetSessionId) {
    hideRenameChatModal()
    return
  }
  const modal = document.getElementById("chatRenameModal")
  const input = modal && modal.querySelector("#chatRenameInput")
  const raw = input ? String(input.value || "").trim() : ""
  const st = loadChatHistoryState()
  const s = st.sessions.find(function (x) { return x.id === renameTargetSessionId })
  if (!s) {
    hideRenameChatModal()
    return
  }
  if (raw === "") {
    s.titleCustom = false
    s.title = getChatPreviewText(s.items || [])
  } else {
    s.titleCustom = true
    s.title = raw.slice(0, 90)
  }
  s.updatedAt = Date.now()
  persistChatHistoryState()
  renderChatHistorySidebar()
  hideRenameChatModal()
}

function ensureRenameChatModal() {
  if (!chatWidget) return null
  let el = document.getElementById("chatRenameModal")
  if (el) return el
  el = document.createElement("div")
  el.id = "chatRenameModal"
  el.className = "chat-rename-modal"
  el.setAttribute("role", "dialog")
  el.setAttribute("aria-modal", "true")
  el.setAttribute("aria-labelledby", "chatRenameModalTitle")
  el.innerHTML =
    '<div class="chat-rename-modal-backdrop" tabindex="-1"></div>' +
    '<div class="chat-rename-modal-panel">' +
    '  <h3 class="chat-rename-modal-title" id="chatRenameModalTitle">Rename chat</h3>' +
    '  <input type="text" class="chat-rename-modal-input" id="chatRenameInput" maxlength="90" autocomplete="off" placeholder="Chat title" />' +
    '  <div class="chat-rename-modal-actions">' +
    '    <button type="button" class="chat-rename-cancel" id="chatRenameCancel">Cancel</button>' +
    '    <button type="button" class="chat-rename-save" id="chatRenameSave">Save</button>' +
    '  </div>' +
    "</div>"
  chatWidget.appendChild(el)
  const backdrop = el.querySelector(".chat-rename-modal-backdrop")
  const cancel = el.querySelector("#chatRenameCancel")
  const save = el.querySelector("#chatRenameSave")
  const inp = el.querySelector("#chatRenameInput")
  if (backdrop) backdrop.addEventListener("click", hideRenameChatModal)
  if (cancel) cancel.addEventListener("click", hideRenameChatModal)
  if (save) save.addEventListener("click", applyRenameChat)
  if (inp) {
    inp.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault()
        applyRenameChat()
      }
    })
  }
  return el
}

function openRenameChatModal(sessionId) {
  if (!sessionId || !chatWidget) return
  const st = loadChatHistoryState()
  const s = st.sessions.find(function (x) { return x.id === sessionId })
  const modal = ensureRenameChatModal()
  if (!modal) return
  renameTargetSessionId = sessionId
  const input = modal.querySelector("#chatRenameInput")
  if (input) {
    input.value = s ? String(s.title || "") : ""
    modal.classList.add("show")
    requestAnimationFrame(function () {
      input.focus()
      try {
        input.select()
      } catch (_) {}
    })
  } else {
    modal.classList.add("show")
  }
}

function ensureChatHistorySidebar() {
  if (!chatWidget) return
  if (chatSidebarEl && !chatSidebarEl.querySelector("#chatHistorySearch")) {
    try {
      chatSidebarEl.remove()
    } catch (_) {}
    chatSidebarEl = null
    chatSidebarListEl = null
  }
  if (chatSidebarEl) return
  const sidebar = document.createElement("aside")
  sidebar.className = "chat-sidebar"
  sidebar.id = "chatSidebar"
  sidebar.innerHTML =
    '<button type="button" class="chat-new-btn" id="chatNewBtn">+ New chat</button>' +
    '<input type="search" id="chatHistorySearch" class="chat-history-search" placeholder="Search chats…" autocomplete="off" aria-label="Search chats" />' +
    '<div class="chat-history-title">Recent chats</div>' +
    '<div class="chat-history-list" id="chatHistoryList"></div>'
  chatWidget.appendChild(sidebar)
  chatSidebarEl = sidebar
  chatSidebarListEl = sidebar.querySelector("#chatHistoryList")
  const newBtn = sidebar.querySelector("#chatNewBtn")
  if (newBtn) newBtn.addEventListener("click", startNewChatSession)
  const searchEl = sidebar.querySelector("#chatHistorySearch")
  if (searchEl) {
    searchEl.value = chatHistorySearchQuery
    searchEl.addEventListener("input", function () {
      chatHistorySearchQuery = String(searchEl.value || "").trim().toLowerCase()
      renderChatHistorySidebar()
    })
  }
}

function renderChatHistorySidebar() {
  ensureChatHistorySidebar()
  if (!chatSidebarListEl) return
  const st = loadChatHistoryState()
  chatSidebarListEl.innerHTML = ""
  const sorted = st.sessions.slice().sort(function (a, b) { return (b.updatedAt || 0) - (a.updatedAt || 0) })
  const q = chatHistorySearchQuery
  const filtered = q ? sorted.filter(function (s) { return sessionMatchesSearch(s, q) }) : sorted
  if (filtered.length === 0) {
    const empty = document.createElement("div")
    empty.className = "chat-history-empty"
    empty.textContent = q ? "No chats match your search." : "No chats yet."
    chatSidebarListEl.appendChild(empty)
    return
  }
  for (let i = 0; i < filtered.length; i++) {
    const s = filtered[i]
    const row = document.createElement("div")
    row.className = "chat-history-item" + (s.id === st.activeId ? " active" : "")
    const main = document.createElement("button")
    main.type = "button"
    main.className = "chat-history-item-main"
    const dt = new Date(s.updatedAt || Date.now())
    const tm = dt.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })
    main.innerHTML =
      '<div class="chat-history-item-title">' + escapeHtml(String(s.title || "New chat")) + "</div>" +
      '<div class="chat-history-item-time">' + escapeHtml(tm) + "</div>"
    main.addEventListener("click", function () {
      switchToChatSession(s.id)
    })
    const actions = document.createElement("div")
    actions.className = "chat-history-item-actions"
    const downloadBtn = document.createElement("button")
    downloadBtn.type = "button"
    downloadBtn.className = "chat-history-icon-btn"
    downloadBtn.setAttribute("aria-label", "Download chat")
    downloadBtn.setAttribute("title", "Download")
    downloadBtn.innerHTML = ICON_CHAT_DOWNLOAD
    downloadBtn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
      downloadChatSession(s.id)
    })
    const delBtn = document.createElement("button")
    delBtn.type = "button"
    delBtn.className = "chat-history-icon-btn chat-history-icon-btn-danger"
    delBtn.setAttribute("aria-label", "Delete chat")
    delBtn.setAttribute("title", "Delete")
    delBtn.innerHTML = ICON_CHAT_DELETE
    delBtn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
      deleteChatSession(s.id)
    })
    actions.appendChild(downloadBtn)
    actions.appendChild(delBtn)
    row.appendChild(main)
    row.appendChild(actions)
    chatSidebarListEl.appendChild(row)
  }
}

function isChatFullscreen() {
  return !!(chatWidget && chatWidget.classList.contains("chat-widget-fullscreen"))
}

function createChatbotTableScrollHint() {
  const hint = document.createElement("div")
  hint.className = "chatbot-table-scroll-hint"
  hint.setAttribute("role", "note")
  hint.textContent = "Please use the horizontal scroll bar to view all columns properly."
  return hint
}

function appendChatbotTableScrollHint(container) {
  if (!container) return null
  const hint = createChatbotTableScrollHint()
  container.appendChild(hint)
  return hint
}

const CHATBOT_TABLE_EXPANDABLE_COLUMNS = new Set([
  "Description",
  "Project Name",
  "Name",
  "Customer",
  "Supplier",
  "Vendor Confirmation Data",
])

const CHATBOT_TABLE_NOWRAP_COLUMNS = new Set([
  "PO Pending Report Item ID",
  "PO No",
  "Project No",
  "Proj No",
  "Catalog No",
  "Catalog",
  "Quotation",
  "Quote",
  "PO Qty",
  "Pending Qty",
  "BOM Net Qty",
  "Make",
])

const CHATBOT_TABLE_EXPAND_CHAR_LIMIT = 32

function isChatbotTableExpandableColumn(colName) {
  return CHATBOT_TABLE_EXPANDABLE_COLUMNS.has(String(colName || "").trim())
}

function isChatbotTableNowrapColumn(colName) {
  return CHATBOT_TABLE_NOWRAP_COLUMNS.has(String(colName || "").trim())
}

function chatbotTableCsvEscape(value) {
  const text = value == null ? "" : String(value)
  if (/[",\n\r]/.test(text)) {
    return "\"" + text.replace(/"/g, "\"\"") + "\""
  }
  return text
}

function downloadChatbotCsv(filename, headers, rows) {
  const safeHeaders = Array.isArray(headers) ? headers : []
  const safeRows = Array.isArray(rows) ? rows : []
  const lines = []
  if (safeHeaders.length) lines.push(safeHeaders.map(chatbotTableCsvEscape).join(","))
  for (let i = 0; i < safeRows.length; i++) {
    const cols = Array.isArray(safeRows[i]) ? safeRows[i] : []
    lines.push(cols.map(chatbotTableCsvEscape).join(","))
  }
  const csv = "\ufeff" + lines.join("\r\n")
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" })
  const safeName = String(filename || "export.csv").replace(/[^\w.\- ]+/g, "_")

  if (typeof navigator !== "undefined" && typeof navigator.msSaveOrOpenBlob === "function") {
    navigator.msSaveOrOpenBlob(blob, safeName)
    return
  }

  const url = URL.createObjectURL(blob)
  const a = document.createElement("a")
  a.href = url
  a.download = safeName
  a.rel = "noopener"
  a.style.cssText = "position:fixed;left:-9999px;top:-9999px;"
  const root = document.body || document.documentElement
  root.appendChild(a)
  if (typeof a.dispatchEvent === "function") {
    a.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }))
  } else {
    a.click()
  }
  root.removeChild(a)
  setTimeout(function () {
    URL.revokeObjectURL(url)
  }, 1500)
}

function fillChatbotTableCell(cell, text, colName, options) {
  if (!cell) return
  const str = text == null ? "" : String(text)
  const trimmed = str.trim()
  const emptyDisplay = options && options.emptyDisplay != null ? options.emptyDisplay : "-"
  const display = trimmed || emptyDisplay

  cell.replaceChildren()
  cell.removeAttribute("title")
  cell.classList.remove("project-list-cell--expandable", "project-list-cell--expanded", "project-list-cell--nowrap")

  if (isChatbotTableNowrapColumn(colName)) {
    cell.classList.add("project-list-cell--nowrap")
    cell.textContent = display
    return
  }

  const shouldExpand =
    trimmed &&
    trimmed !== emptyDisplay &&
    isChatbotTableExpandableColumn(colName) &&
    trimmed.length > CHATBOT_TABLE_EXPAND_CHAR_LIMIT

  if (!shouldExpand) {
    cell.textContent = display
    return
  }

  cell.classList.add("project-list-cell--expandable")
  const textEl = document.createElement("span")
  textEl.className = "project-list-cell-text"
  textEl.textContent = trimmed

  const moreBtn = document.createElement("button")
  moreBtn.type = "button"
  moreBtn.className = "project-list-cell-more-btn"
  moreBtn.textContent = "more"
  moreBtn.setAttribute("aria-label", "Show full " + (colName || "text"))
  moreBtn.setAttribute("aria-expanded", "false")

  moreBtn.addEventListener("click", function (e) {
    e.preventDefault()
    e.stopPropagation()
    const expanded = cell.classList.toggle("project-list-cell--expanded")
    moreBtn.setAttribute("aria-expanded", expanded ? "true" : "false")
    moreBtn.textContent = expanded ? "less" : "more"
  })

  cell.appendChild(textEl)
  cell.appendChild(moreBtn)
}

function buildChatbotFixedGridTemplate(columns, widthByColumn, defaultPx) {
  const fallback = Number.isFinite(defaultPx) && defaultPx > 0 ? Math.floor(defaultPx) : 96
  return (Array.isArray(columns) ? columns : []).map(function (col) {
    const raw = widthByColumn && widthByColumn[col] != null ? widthByColumn[col] : fallback
    const w = Math.max(52, Math.floor(Number(raw)))
    return w + "px"
  }).join(" ")
}

function chatbotTableMinWidthPx(columns, widthByColumn, defaultPx, colGap) {
  const fallback = Number.isFinite(defaultPx) && defaultPx > 0 ? Math.floor(defaultPx) : 96
  const gap = Number.isFinite(colGap) && colGap >= 0 ? colGap : 6
  const cols = Array.isArray(columns) ? columns : []
  const sum = cols.reduce(function (acc, col) {
    const raw = widthByColumn && widthByColumn[col] != null ? widthByColumn[col] : fallback
    return acc + Math.max(52, Math.floor(Number(raw)))
  }, 0)
  return sum + Math.max(0, cols.length - 1) * gap
}

function setupChatbotDataTableGrid(table, gridTemplate, minWidthPx) {
  if (!table || !gridTemplate) return
  table.style.display = "grid"
  table.style.gridTemplateColumns = gridTemplate
  table.style.columnGap = "var(--qp-table-col-gap, 6px)"
  table.style.width = "max-content"
  if (minWidthPx != null && Number.isFinite(Number(minWidthPx)) && Number(minWidthPx) > 0) {
    const px = Math.floor(Number(minWidthPx))
    table.style.minWidth = px + "px"
    table.style.width = px + "px"
  } else {
    table.style.minWidth = "max-content"
  }
}

function markChatbotTableRowGroup(el) {
  if (!el) return
  el.style.display = "contents"
}

function measureChatbotTableTextWidthPx(text) {
  const s = String(text == null ? "" : text)
  if (!s || s === "-") return 0
  return Math.min(380, Math.max(52, Math.ceil(s.length * 6.8) + 22))
}

function buildChatbotEffectiveColumnWidths(columns, options) {
  const opts = options || {}
  const baseWidths = opts.baseWidths || {}
  const headerMinWidths = opts.headerMinWidths || {}
  const fullDisplayMinWidths = opts.fullDisplayMinWidths || {}
  const fullDisplayColumns = opts.fullDisplayColumns || []
  const fullSet = fullDisplayColumns instanceof Set ? fullDisplayColumns : new Set(fullDisplayColumns)
  const labelForColumn =
    typeof opts.labelForColumn === "function"
      ? opts.labelForColumn
      : function (col) {
          return col
        }
  const details = opts.details
  const getValue = opts.getValue
  const defaultPx = Number.isFinite(opts.defaultPx) && opts.defaultPx > 0 ? opts.defaultPx : 96
  const out = {}
  ;(Array.isArray(columns) ? columns : []).forEach(function (col) {
    let w = Math.max(
      baseWidths[col] || defaultPx,
      headerMinWidths[col] || 0,
      fullDisplayMinWidths[col] || 0,
      measureChatbotTableTextWidthPx(labelForColumn(col))
    )
    if (fullSet.has(col) && Array.isArray(details) && typeof getValue === "function") {
      for (let i = 0; i < details.length; i++) {
        const measured = measureChatbotTableTextWidthPx(getValue(details[i], col))
        if (measured > w) w = measured
      }
    }
    out[col] = w
  })
  return out
}

function appendChatbotTableHeaderCell(parent, col, options) {
  if (!parent) return
  const opts = options || {}
  const cell = document.createElement("div")
  let cls = "project-list-cell-head"
  if (opts.isQuoted) cls += " project-list-cell-head--quoted"
  if (opts.isStatus) cls += " project-list-cell-head--status"
  if (opts.extraHeadClass) cls += " " + opts.extraHeadClass
  cell.className = cls
  const label =
    opts.label != null
      ? String(opts.label)
      : typeof opts.labelForColumn === "function"
        ? opts.labelForColumn(col)
        : col
  cell.textContent = label
  parent.appendChild(cell)
}

function fillChatbotReportCell(cell, value, colName, fullDisplayColumns) {
  if (!cell) return
  const fullSet =
    fullDisplayColumns instanceof Set ? fullDisplayColumns : new Set(fullDisplayColumns || [])
  if (fullSet.has(colName)) {
    cell.classList.add("project-list-cell--report-full")
    cell.textContent = value == null || value === "" ? "-" : String(value)
    return
  }
  fillChatbotTableCell(cell, value, colName)
}

window.ChatbotTableUi = window.ChatbotTableUi || {}
window.ChatbotTableUi.createScrollHint = createChatbotTableScrollHint
window.ChatbotTableUi.appendScrollHint = appendChatbotTableScrollHint
window.ChatbotTableUi.isExpandableColumn = isChatbotTableExpandableColumn
window.ChatbotTableUi.isNowrapColumn = isChatbotTableNowrapColumn
window.ChatbotTableUi.fillCell = fillChatbotTableCell
window.ChatbotTableUi.downloadCsv = downloadChatbotCsv
window.ChatbotTableUi.buildFixedGridTemplate = buildChatbotFixedGridTemplate
window.ChatbotTableUi.tableMinWidthPx = chatbotTableMinWidthPx
window.ChatbotTableUi.setupDataTableGrid = setupChatbotDataTableGrid
window.ChatbotTableUi.markRowGroup = markChatbotTableRowGroup
window.ChatbotTableUi.measureTextWidthPx = measureChatbotTableTextWidthPx
window.ChatbotTableUi.buildEffectiveColumnWidths = buildChatbotEffectiveColumnWidths
window.ChatbotTableUi.appendHeaderCell = appendChatbotTableHeaderCell
window.ChatbotTableUi.fillReportCell = fillChatbotReportCell

/** @param {boolean} on @param {boolean|undefined} writePref when true, persist choice for next open */
function setChatFullscreen(on, writePref) {
  if (!chatWidget) return
  hideChatMenuDropdown()
  ensureChatHistorySidebar()
  if (on) {
    chatWidget.classList.add("chat-widget-fullscreen")
    document.body.classList.add("quoteplan-chat-fullscreen-open")
    renderChatHistorySidebar()
  } else {
    chatWidget.classList.remove("chat-widget-fullscreen")   
    document.body.classList.remove("quoteplan-chat-fullscreen-open")
  }
  if (writePref) {
    try {
      localStorage.setItem(FULLSCREEN_PREF_KEY, on ? "1" : "0")
    } catch (_) {}
  }
  if (chatFullscreenBtn) {
    chatFullscreenBtn.innerHTML = on ? ICON_FULLSCREEN_OFF : ICON_FULLSCREEN_ON
    chatFullscreenBtn.setAttribute("aria-label", on ? "Exit full screen" : "Full screen")
    chatFullscreenBtn.setAttribute("title", on ? "Exit full screen" : "Full screen")
  }
}

/* ================================================================
   CHAT WIDGET TOGGLE
   ================================================================ */
function openChat() {
  // Reset to original position (bottom-right) when reopening, regardless of where it was closed
  chatWidget.style.left = ""
  chatWidget.style.top = ""
  chatWidget.style.right = ""
  chatWidget.style.bottom = ""
  chatWidget.classList.add("visible")
  chatToggleBtn.style.display = "none"
  setUnreadCount(0)
  updateGreetingWithUsername()
  try {
    if (localStorage.getItem(FULLSCREEN_PREF_KEY) === "1") setChatFullscreen(true, false)
    else setChatFullscreen(false, false)
  } catch (_) {
    setChatFullscreen(false, false)
  }
  questionInput.focus()
  // Auto-scroll to bottom when chat opens (and again after layout)
  scrollToBottom()
  setTimeout(() => scrollToBottom(), 100)
  setTimeout(() => scrollToBottom(), 350)
}

function closeChat() {
  setChatFullscreen(false, false)
  // Minimize: slide widget to the right (off-screen), show floating button
  chatWidget.classList.remove("visible")
  chatToggleBtn.style.display = "flex"
}

const CHAT_ICON_STORAGE_KEY = "quoteplan_chat_icon"
const CHAT_ICON_DEFAULT_RIGHT = 24
const CHAT_ICON_DEFAULT_BOTTOM = 24
const CHAT_ICON_DRAG_THRESHOLD = 5
const CHAT_ICON_ZOOM_MIN = 50
const CHAT_ICON_ZOOM_MAX = 150
const CHAT_ICON_ZOOM_DEFAULT = 100

function getChatIconPrefs() {
  try {
    const raw = localStorage.getItem(CHAT_ICON_STORAGE_KEY)
    if (!raw) return null
    const p = JSON.parse(raw)
    if (p && (p.left != null || p.top != null || (p.zoom != null && p.zoom !== CHAT_ICON_ZOOM_DEFAULT))) return p
    return null
  } catch (_) { return null }
}

function setChatIconPrefs(prefs) {
  try {
    if (!prefs || (prefs.left == null && prefs.top == null && (prefs.zoom == null || prefs.zoom === CHAT_ICON_ZOOM_DEFAULT))) {
      localStorage.removeItem(CHAT_ICON_STORAGE_KEY)
    } else {
      localStorage.setItem(CHAT_ICON_STORAGE_KEY, JSON.stringify(prefs))
    }
  } catch (_) {}
}

/** Fallback: if draggable icon setup fails, ensure click still opens chat */
function attachChatToggleClickFallback() {
  if (chatToggleBtn) {
    chatToggleBtn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
      hideFeedbackScreen()
      openChat()
    })
  }
}

function applyChatIconPositionAndZoom() {
  if (!chatToggleBtn) return
  const p = getChatIconPrefs()
  const iconRect = chatToggleBtn.getBoundingClientRect()
  const iconW = Math.max(40, Math.round(iconRect.width || 56))
  const iconH = Math.max(40, Math.round(iconRect.height || 56))
  const maxLeft = Math.max(0, window.innerWidth - iconW)
  const maxTop = Math.max(0, window.innerHeight - iconH)
  if (p && (p.left != null && p.top != null)) {
    const safeLeft = Math.max(0, Math.min(Number(p.left) || 0, maxLeft))
    const safeTop = Math.max(0, Math.min(Number(p.top) || 0, maxTop))
    chatToggleBtn.style.left = safeLeft + "px"
    chatToggleBtn.style.top = safeTop + "px"
    chatToggleBtn.style.right = ""
    chatToggleBtn.style.bottom = ""
    if (safeLeft !== Number(p.left) || safeTop !== Number(p.top)) {
      setChatIconPrefs({ left: safeLeft, top: safeTop, zoom: p.zoom })
    }
  } else {
    chatToggleBtn.style.left = ""
    chatToggleBtn.style.top = ""
    chatToggleBtn.style.right = CHAT_ICON_DEFAULT_RIGHT + "px"
    chatToggleBtn.style.bottom = CHAT_ICON_DEFAULT_BOTTOM + "px"
  }
  const zoom = (p && p.zoom != null) ? Math.max(CHAT_ICON_ZOOM_MIN, Math.min(CHAT_ICON_ZOOM_MAX, p.zoom)) : CHAT_ICON_ZOOM_DEFAULT
  chatToggleBtn.style.setProperty("--chat-icon-zoom", zoom / 100)
}

function resetChatIconPositionAndZoom() {
  setChatIconPrefs(null)
  applyChatIconPositionAndZoom()
  hideChatIconPopover()
}

function isChatOpen() {
  return chatWidget.classList.contains("visible")
}

function isPageVisible() {
  return typeof document !== "undefined" ? !document.hidden : true
}

function setUnreadCount(count) {
  unreadCount = Math.max(0, count)
  if (!unreadBadge) return
  if (unreadCount > 0) {
    unreadBadge.textContent = String(unreadCount)
    unreadBadge.style.display = "inline-flex"
  } else {
    unreadBadge.style.display = "none"
  }
}

function incrementUnreadCount() {
  setUnreadCount(unreadCount + 1)
}

function showCloseChatModal() {
  if (closeChatModal) closeChatModal.classList.add("show")
}

function hideCloseChatModal() {
  if (closeChatModal) closeChatModal.classList.remove("show")
}

function showResponsibleAiModal() {
  if (responsibleAiModal) responsibleAiModal.classList.add("show")
}

function hideResponsibleAiModal() {
  if (responsibleAiModal) responsibleAiModal.classList.remove("show")
}

var selectedFeedbackStars = 0

function showFeedbackScreen() {
  selectedFeedbackStars = 0
  updateFeedbackStarsUI()
  if (feedbackRatingText) feedbackRatingText.textContent = "Tap to rate"
  if (feedbackSubmitBtn) feedbackSubmitBtn.disabled = true
  if (feedbackScreen) {
    feedbackScreen.removeAttribute("hidden")
    feedbackScreen.style.display = "flex"
  }
}

function hideFeedbackScreen() {
  if (feedbackScreen) {
    feedbackScreen.setAttribute("hidden", "")
    feedbackScreen.style.display = "none"
  }
}

function updateFeedbackStarsUI() {
  if (!feedbackStars) return
  var stars = feedbackStars.querySelectorAll(".feedback-star")
  stars.forEach(function (btn) {
    var value = parseInt(btn.getAttribute("data-star"), 10)
    btn.classList.toggle("filled", value <= selectedFeedbackStars)
    btn.classList.toggle("active", value === selectedFeedbackStars)
  })
}

function sendFeedbackToBackend(stars) {
  var url = CHATBOT_CONFIG.feedbackUrl || "/api/feedback"
  var body = JSON.stringify({ stars: stars, session_id: getSessionId() })
  return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: body }).catch(function () { return null })
}

function getChatbotDomainAndUsername() {
  var domainEl = document.getElementById("domain_chatbot")
  var userEl = document.getElementById("username_chatbot")
  var domain_chatbot = ((domainEl && domainEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) || "").trim()
  var username_chatbot = ((userEl && userEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || "").trim()
  return { domain_chatbot: domain_chatbot, username_chatbot: username_chatbot }
}

function logFeedbackToLiveQa(stars) {
  if (!CHATBOT_CONFIG.liveQaUrl || stars < 1 || stars > 5) return Promise.resolve()
  var attrs = getChatbotDomainAndUsername()
  return fetch(CHATBOT_CONFIG.liveQaUrl, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      type: "feedback",
      stars: stars,
      domain_chatbot: attrs.domain_chatbot,
      username_chatbot: attrs.username_chatbot
    })
  }).catch(function () {})
}

function onFeedbackSubmit() {
  if (selectedFeedbackStars < 1 || selectedFeedbackStars > 5) return
  if (feedbackSubmitBtn) feedbackSubmitBtn.disabled = true
  var stars = selectedFeedbackStars
  // Always close feedback UI and show close modal immediately (works even if API hangs or fails)
  hideFeedbackScreen()
  showCloseChatModal()
  if (feedbackSubmitBtn) feedbackSubmitBtn.disabled = false
  sendFeedbackToBackend(stars).catch(function () {})
  logFeedbackToLiveQa(stars).catch(function () {})
}

function onFeedbackSkip() {
  hideFeedbackScreen()
  showCloseChatModal()
}

function setupFeedbackStars() {
  if (!feedbackStars) return
  feedbackStars.querySelectorAll(".feedback-star").forEach(function (btn) {
    btn.addEventListener("click", function () {
      selectedFeedbackStars = parseInt(btn.getAttribute("data-star"), 10)
      updateFeedbackStarsUI()
      if (feedbackRatingText) feedbackRatingText.textContent = "You rated " + selectedFeedbackStars + " star" + (selectedFeedbackStars === 1 ? "" : "s")
      if (feedbackSubmitBtn) feedbackSubmitBtn.disabled = false
    })
  })
}

function clearChat() {
  // Remove all messages except the greeting
  const messages = messagesContainer.querySelectorAll(".message")
  messages.forEach(msg => msg.remove())
  
  // Reset conversation count and follow-up context
  conversationCount = 0
  lastUserQuestion = ""
  lastBotAnswer = ""
  
  if (!messagesContainer.querySelector(".message-greeting")) {
    showEmptyChatState()
  } else {
    updateGreetingWithUsername()
  }
  
  // Clear input
  questionInput.value = ""
  updateQuestionCharCount()

  // Scroll to top
  chatMessagesWrapper.scrollTo({
    top: 0,
    behavior: 'smooth'
  })
  try {
    const st = loadChatHistoryState()
    const currentId = st.activeId
    st.sessions = st.sessions.filter(function (s) { return s.id !== currentId })
    const fresh = createSessionFromItems([])
    st.sessions.unshift(fresh)
    st.activeId = fresh.id
    if (saveChatHistoryTimer) {
      clearTimeout(saveChatHistoryTimer)
      saveChatHistoryTimer = null
    }
    persistChatHistoryState()
    renderChatHistorySidebar()
  } catch (_) {}
}

function clearChatAndClose() {
  clearChat()
  hideCloseChatModal()
  closeChat()
}

function keepChatAndClose() {
  hideCloseChatModal()
  closeChat()
}

/* Chat icon: click opens chat; drag moves icon; right-click shows zoom/reset popover */
;(function setupDraggableChatIcon() {
  if (!chatToggleBtn) return
  try {
    applyChatIconPositionAndZoom()
    chatToggleBtn.setAttribute("title", "Open AI Assistant — drag to move, right-click for size & reset")
  } catch (err) {
    console.warn("Chat icon position/zoom restore failed:", err)
    attachChatToggleClickFallback()
    return
  }

  let dragStartX = 0, dragStartY = 0, startLeft = 0, startTop = 0, didDrag = false
  let iconPopover = null

  function openChatIconPopover() {
    if (iconPopover) return
    iconPopover = document.createElement("div")
    iconPopover.className = "chat-icon-popover"
    iconPopover.setAttribute("role", "dialog")
    iconPopover.setAttribute("aria-label", "Chat icon options")
    const p = getChatIconPrefs()
    const zoom = (p && p.zoom != null) ? p.zoom : CHAT_ICON_ZOOM_DEFAULT
    iconPopover.innerHTML =
      "<div class=\"chat-icon-popover-title\">Icon position & size</div>" +
      "<div class=\"chat-icon-popover-row\"><label>Zoom</label><input type=\"range\" min=\"" + CHAT_ICON_ZOOM_MIN + "\" max=\"" + CHAT_ICON_ZOOM_MAX + "\" value=\"" + zoom + "\" class=\"chat-icon-zoom-slider\"><span class=\"chat-icon-zoom-value\">" + zoom + "%</span></div>" +
      "<button type=\"button\" class=\"chat-icon-reset-btn\">Reset to default</button>"
    document.body.appendChild(iconPopover)
    requestAnimationFrame(function () {
      if (!iconPopover || !iconPopover.parentNode) return
      const rect = chatToggleBtn.getBoundingClientRect()
      const popW = iconPopover.offsetWidth || 200
      const popH = iconPopover.offsetHeight || 120
      let left = rect.left
      let top = rect.top - popH - 8
      if (left + popW > window.innerWidth - 8) left = window.innerWidth - popW - 8
      if (left < 8) left = 8
      if (top < 8) top = 8
      iconPopover.style.left = left + "px"
      iconPopover.style.top = top + "px"
    })
    const slider = iconPopover.querySelector(".chat-icon-zoom-slider")
    const valueEl = iconPopover.querySelector(".chat-icon-zoom-value")
    function applyZoom(v) {
      const num = Math.max(CHAT_ICON_ZOOM_MIN, Math.min(CHAT_ICON_ZOOM_MAX, parseInt(v, 10)))
      if (valueEl) valueEl.textContent = num + "%"
      chatToggleBtn.style.setProperty("--chat-icon-zoom", num / 100)
      const prefs = getChatIconPrefs() || {}
      setChatIconPrefs({ left: prefs.left, top: prefs.top, zoom: num })
    }
    slider.addEventListener("input", function () { applyZoom(this.value) })
    iconPopover.querySelector(".chat-icon-reset-btn").addEventListener("click", function () {
      resetChatIconPositionAndZoom()
    })
    document.addEventListener("click", closePopoverOnClickOutside)
    document.addEventListener("keydown", closePopoverOnEscape)
  }

  function hideChatIconPopover() {
    if (!iconPopover) return
    document.removeEventListener("click", closePopoverOnClickOutside)
    document.removeEventListener("keydown", closePopoverOnEscape)
    if (iconPopover.parentNode) iconPopover.parentNode.removeChild(iconPopover)
    iconPopover = null
  }
  window.hideChatIconPopover = hideChatIconPopover

  function closePopoverOnClickOutside(e) {
    if (iconPopover && e.target !== chatToggleBtn && !iconPopover.contains(e.target)) hideChatIconPopover()
  }
  function closePopoverOnEscape(e) {
    if (e.key === "Escape") hideChatIconPopover()
  }

  chatToggleBtn.addEventListener("contextmenu", function (e) {
    e.preventDefault()
    if (iconPopover) hideChatIconPopover()
    else openChatIconPopover()
  })

  function onPointerDown(e) {
    if (e.type === "mousedown" && e.button !== 0) return
    didDrag = false
    const clientX = e.clientX != null ? e.clientX : (e.touches && e.touches[0] && e.touches[0].clientX)
    const clientY = e.clientY != null ? e.clientY : (e.touches && e.touches[0] && e.touches[0].clientY)
    if (clientX == null || clientY == null) return
    dragStartX = clientX
    dragStartY = clientY
    const rect = chatToggleBtn.getBoundingClientRect()
    startLeft = rect.left
    startTop = rect.top
    chatToggleBtn.style.transition = "none"
    window.addEventListener("mousemove", onPointerMove)
    window.addEventListener("mouseup", onPointerUp)
    window.addEventListener("touchmove", onPointerMove, { passive: false })
    window.addEventListener("touchend", onPointerUp)
  }
  function onPointerMove(e) {
    const clientX = e.clientX != null ? e.clientX : (e.touches[0] && e.touches[0].clientX)
    const clientY = e.clientY != null ? e.clientY : (e.touches[0] && e.touches[0].clientY)
    if (clientX == null) return
    const dx = clientX - dragStartX, dy = clientY - dragStartY
    if (!didDrag && (Math.abs(dx) > CHAT_ICON_DRAG_THRESHOLD || Math.abs(dy) > CHAT_ICON_DRAG_THRESHOLD)) didDrag = true
    if (didDrag) {
      if (e.cancelable) e.preventDefault()
      const w = chatToggleBtn.offsetWidth, h = chatToggleBtn.offsetHeight
      let newLeft = startLeft + dx, newTop = startTop + dy
      newLeft = Math.max(0, Math.min(newLeft, window.innerWidth - w))
      newTop = Math.max(0, Math.min(newTop, window.innerHeight - h))
      chatToggleBtn.style.left = newLeft + "px"
      chatToggleBtn.style.top = newTop + "px"
      chatToggleBtn.style.right = ""
      chatToggleBtn.style.bottom = ""
    }
  }
  function onPointerUp() {
    chatToggleBtn.style.transition = ""
    window.removeEventListener("mousemove", onPointerMove)
    window.removeEventListener("mouseup", onPointerUp)
    window.removeEventListener("touchmove", onPointerMove)
    window.removeEventListener("touchend", onPointerUp)
    if (didDrag) {
      const rect = chatToggleBtn.getBoundingClientRect()
      const prefs = getChatIconPrefs() || {}
      setChatIconPrefs({ left: Math.round(rect.left), top: Math.round(rect.top), zoom: prefs.zoom })
    } else {
      hideFeedbackScreen()
      openChat()
    }
  }

  try {
    chatToggleBtn.addEventListener("mousedown", onPointerDown)
    chatToggleBtn.addEventListener("touchstart", onPointerDown, { passive: true })
    chatToggleBtn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
    })
  } catch (err) {
    console.warn("Chat icon drag setup failed:", err)
    attachChatToggleClickFallback()
  }
})()
if (chatMinimizeBtn) chatMinimizeBtn.addEventListener("click", function () {
  closeChat()
})
if (chatFullscreenBtn) {
  chatFullscreenBtn.innerHTML = ICON_FULLSCREEN_ON
  chatFullscreenBtn.setAttribute("aria-label", "Full screen")
  chatFullscreenBtn.setAttribute("title", "Full screen")
  chatFullscreenBtn.addEventListener("click", function (e) {
    e.preventDefault()
    e.stopPropagation()
    setChatFullscreen(!isChatFullscreen(), true)
    if (questionInput) questionInput.focus()
  })
}
// Close X button should immediately clear + close (no feedback/choice modal)
if (chatCloseBtn)
  chatCloseBtn.addEventListener("click", function (e) {
    e.preventDefault()
    e.stopPropagation()
    hideFeedbackScreen()
    clearChatAndClose()
  })
if (clearAndCloseBtn) clearAndCloseBtn.addEventListener("click", clearChatAndClose)
if (keepAndCloseBtn) keepAndCloseBtn.addEventListener("click", keepChatAndClose)
if (cancelCloseBtn) cancelCloseBtn.addEventListener("click", hideCloseChatModal)
if (feedbackSubmitBtn) feedbackSubmitBtn.addEventListener("click", onFeedbackSubmit)
if (feedbackSkipBtn) feedbackSkipBtn.addEventListener("click", onFeedbackSkip)
setupFeedbackStars()

let chatMenuDropdownEl = null

function hideChatMenuDropdown() {
  if (!chatMenuDropdownEl) return
  if (chatMenuDropdownEl.parentNode) chatMenuDropdownEl.parentNode.removeChild(chatMenuDropdownEl)
  chatMenuDropdownEl = null
  document.removeEventListener("click", onGlobalClickCloseMenu)
}

function positionChatMenuDropdown() {
  if (!chatMenuDropdownEl || !chatMenuBtn || !chatWidget) return
  if (!chatWidget.classList.contains("chat-widget-fullscreen")) return
  if (!chatMenuDropdownEl.classList.contains("chat-menu-dropdown--fullscreen")) return
  const btnRect = chatMenuBtn.getBoundingClientRect()
  const widgetRect = chatWidget.getBoundingClientRect()
  const left = btnRect.left - widgetRect.left
  const bottom = widgetRect.bottom - btnRect.top + 10
  chatMenuDropdownEl.style.left = Math.max(16, left) + "px"
  chatMenuDropdownEl.style.bottom = bottom + "px"
  chatMenuDropdownEl.style.top = "auto"
  chatMenuDropdownEl.style.right = "auto"
}

function onGlobalClickCloseMenu(e) {
  if (!chatMenuDropdownEl) return
  if (e.target === chatMenuBtn || (chatMenuBtn && chatMenuBtn.contains(e.target))) return
  if (!chatMenuDropdownEl.contains(e.target)) hideChatMenuDropdown()
}

const PROJECT_MENU_ACTION_GUIDES = {
  // "project-create": {
  //   title: "Create Project from Scratch",
  //   successHint: "Creates a brand-new project in QuotePlan with the name and customer you provide.",
  //   formatHint: "Format: Create project name: <project name>, customer: <customer name>.",
  //   samplePrompt: "Create project name: Plant Upgrade 2026, customer: Reliance Industries.",
  // },
  // "project-copy": {
  //   title: "Create Project by Copy",
  //   successHint: "Copies an existing project (by id) into a new project with your chosen name and customer.",
  //   formatHint: "Format: Copy project id: <id>, new project name: <name>, customer: <customer name>.",
  //   samplePrompt:
  //     "Copy project id: 190, new project name: Plant Upgrade 2026 - Rev 2, customer: Reliance Industries.",
  // },
  "project-count-quoted": {
    title: "Number of Quoted Projects",
    successHint: "Returns how many projects are in quotation status. Add dates to narrow the count; omit dates to count all quoted projects.",
    prompts: [
      { label: "All quoted projects (no date filter)", text: "How many quoted projects?" },
      { label: "Quoted projects between dates", text: "How many quoted projects between 2026-01-01 and 2026-03-31?" },
    ],
  },
  "project-count-quoted-customer": {
    title: "Quoted Projects by Customer",
    successHint: "Count quoted projects for one customer. You can add a date range or leave it open.",
    prompts: [
      { label: "By customer (all dates)", text: "How many quoted projects for customer Reliance Industries?" },
      { label: "By customer and date range", text: "How many quoted projects for customer Reliance Industries between 2026-01-01 and 2026-03-31?" },
    ],
  },
  "project-count-active": {
    title: "Number of Active Projects",
    successHint: "Returns how many projects are active. Add dates to narrow the count; omit dates for all active projects.",
    prompts: [
      { label: "All active projects (no date filter)", text: "How many active projects?" },
      { label: "Active projects between dates", text: "How many active projects between 2026-01-01 and 2026-03-31?" },
    ],
  },
  "project-lookup": {
    title: "All Details of a Specific Project",
    successHint: "Fetches the full project record from QuotePlan.",
    formatHint: "Use project number or quotation number.",
    prompts: [
      { label: "By project number", text: "Show all project details for project no 4675." },
      { label: "By quotation number", text: "Show all project details for quotation QUO-2026-0042." },
    ],
  },
  "project-pnl": {
    title: "Project P&L — Quoted vs Actual Cost",
    successHint: "Shows quoted cost compared with actual cost (and current cost) for one project.",
    formatHint: "Use project number or quotation number.",
    prompts: [
      { label: "By project number", text: "Show P&L for project PR-2026-0042." },
      { label: "By quotation number", text: "Show P&L for quotation QUO-2026-0042." },
      { label: "Quoted vs actual wording", text: "Show quoted cost vs actual cost for project 4675." },
    ],
  },
  "project-pnl-detail": {
    title: "Detailed Project P&L",
    successHint: "Material, labor, and expense breakdown with quoted, current, and actual values.",
    formatHint: "Use project number or quotation number.",
    prompts: [
      { label: "Detailed P&L by project number", text: "Show detailed P&L for project no 4675." },
      { label: "Detailed P&L by quotation", text: "Show detailed P&L for quotation QUO-2026-0042." },
    ],
  },
  "project-due-date": {
    title: "Projects Due by a Specific Date",
    successHint: "Lists projects whose due date falls on or before the date you specify.",
    formatHint: "Format: Show projects due by <YYYY-MM-DD>.",
    samplePrompt: "Show projects due by 2026-06-30.",
  },
  "project-lookup-name": {
    title: "Project Name by Number or Quotation",
    successHint: "Looks up only the display name when you have a project or quotation reference.",
    formatHint: "Format: What is the name of project by <project no or quotation no>?",
    prompts: [
      { label: "By project number", text: "What is the name of project by project no 4675?" },
      { label: "By quotation number", text: "What is the name of project by quotation QUO-2026-0042?" },
    ],
  },
  "project-graph": {
    title: "Project Graphs & Charts",
    successHint:
      "Bar counts by status, month-wise trends (stacked when you name several statuses), and pipeline mix across quotation, active, complete, hold, lost order, cancelled, and enquiry.",
    formatHint: "Include words like graph, chart, bar, or trend. Add a date range and status filter as needed.",
    prompts: [
      { label: "Count by status (date range)", text: "Show project graph for status active between 2026-01-01 to 2026-03-31." },
      { label: "Status distribution", text: "Show status distribution graph for my projects between 2026-01-01 and 2026-03-31." },
      { label: "P&L bar chart for one project", text: "Show P&L bar graph for project PR-2026-0042." },
    ],
  },
  "project-overview": {
    title: "Project Agent Actions",
    intro:
      "Ask me in plain English — with a status, date range, project number, customer, or due date — and I will fetch the live result from QuotePlan.",
    successHint: "Copy or edit any example below, or pick a task for more sample prompts.",
    capabilitySections: [
      {
        subtitle: "Create",
        items: [
          "Create project name: Plant Upgrade 2026, customer: Acme Corp",
          "Copy project id: 190, new project name: Plant Upgrade Rev 2, customer: Acme Corp",
        ],
      },
      {
        subtitle: "Counts & graphs",
        items: [
          "How many quoted projects?",
          "How many quoted projects for customer Acme Corp?",
          "How many active projects between 2026-01-01 and 2026-03-31?",
          "Show project graph for status active between 2026-01-01 to 2026-03-31",
        ],
      },
      {
        subtitle: "Lookup & lists",
        items: [
          "Show all project details for project no 4675",
          "What is the name of project by quotation QUO-2026-0042?",
          "Show projects due by 2026-06-30",
          "Show project list for status active between 2026-01-01 to 2026-03-31",
          "Show projects using catalog item CAT-10045",
        ],
      },
      {
        subtitle: "P&L",
        items: [
          "Show P&L for project PR-2026-0042",
          "Show detailed P&L for project no 4675",
        ],
      },
    ],
    subGuides: [
      {
        heading: "Create",
        items: [
          { action: "project-create", label: "Create from scratch" },
          { action: "project-copy", label: "Create by copying a project" },
        ],
      },
      {
        heading: "Counts & graphs",
        items: [
          { action: "project-count-quoted", label: "No. of quoted projects" },
          { action: "project-count-quoted-customer", label: "Quoted projects by customer" },
          { action: "project-count-active", label: "No. of active projects" },
          { action: "project-graph", label: "Project graphs & charts" },
        ],
      },
      {
        heading: "Lookup & lists",
        items: [
          { action: "project-lookup", label: "All details of a project" },
          { action: "project-lookup-name", label: "Project name by no / quotation" },
          { action: "project-due-date", label: "Projects due by date" },
          { action: "project-list", label: "Project list (status & dates)" },
          { action: "item-catalog-projects", label: "Item used in which projects" },
        ],
      },
      {
        heading: "P&L",
        items: [
          { action: "project-pnl", label: "P&L — quoted vs actual" },
          { action: "project-pnl-detail", label: "Detailed project P&L" },
        ],
      },
    ],
    clickableExamples: true,
  },
  "project-list": {
    title: "Project List",
    intro:
      "Please specify a status, customer, due date, or a date range so I can show the right project records.",
    successHint: "Pick an example below or type your own question in the box.",
    formatHint: "Combine a status filter with an optional date range.",
    prompts: [
      { label: "By date range only", text: "Show list of projects between 2026-01-01 and 2026-03-31." },
      { label: "By status and date range", text: "Show project list for status active and quotation between 2026-01-01 to 2026-03-31." },
      { label: "Multiple statuses — last N months", text: "Show quotation, active, complete projects last 3 months." },
    ],
  },
  "item-catalog-projects": {
    title: "Item Used in Which Projects",
    successHint: "Lists every project that uses a given catalog / BOM item code.",
    formatHint: "Format: Show projects using catalog item <catalog code>.",
    samplePrompt: "Show projects using catalog item CAT-10045.",
  },
  "po-overview": {
    title: "Purchase Order Agent Actions",
    intro:
      "Ask me in plain English — with a PO number, date range, project, or vendor — and I will fetch the live result from QuotePlan.",
    successHint: "Copy or edit any example below, or pick a task for more sample prompts.",
    capabilitySections: [
      {
        subtitle: "Pending PO list",
        items: [
          "Show pending POs between 2026-01-01 and 2026-03-31",
          "Show pending POs for PO no PO-12345",
          "Show pending POs for project no P-1001",
          "Show pending POs for vendor Rexel",
        ],
      },
      {
        subtitle: "Partially received POs",
        items: [
          "Show partially received POs between 2026-01-01 and 2026-03-31",
          "Show partially received POs for PO no PO-12345",
          "Show partially received POs for project no 4642",
        ],
      },
      {
        subtitle: "Pending PO items",
        items: [
          "Show pending PO items between 2026-01-01 and 2026-03-31",
          "What items are pending for PO no PO-12345?",
          "Show pending PO items for vendor Rexel",
        ],
      },
    ],
    subGuides: [
      {
        heading: "Purchase orders",
        items: [
          { action: "po-pending-list", label: "Pending PO list" },
          { action: "po-partial-received", label: "Partially received POs" },
          { action: "po-pending-items", label: "Pending PO items" },
        ],
      },
    ],
    clickableExamples: true,
  },
  "po-pending-list": {
    title: "Pending PO List",
    intro:
      "Please specify a PO number, date range, project, or vendor so I can show the right pending purchase orders.",
    successHint: "Pick an example below or type your own question in the box.",
    prompts: [
      { label: "By date range", text: "Show pending POs between 2026-01-01 and 2026-03-31." },
      { label: "By PO number", text: "Show pending POs for PO no PO-12345." },
      { label: "By project", text: "Show pending POs for project no P-1001." },
      { label: "By vendor", text: "Show pending POs for vendor Rexel." },
    ],
  },
  "po-partial-received": {
    title: "Purchase Orders — Partially received POs",
    successHint: "Lists POs in partially received status. Filter by date range, PO number, project, or vendor.",
    prompts: [
      { label: "By date range", text: "Show partially received POs between 2026-01-01 and 2026-03-31." },
      { label: "By PO number", text: "Show partially received POs for PO no PO-12345." },
      { label: "By project", text: "Show partially received POs for project no 4642." },
      { label: "By vendor", text: "Show partially received POs for vendor Rexel." },
    ],
  },
  "po-pending-items": {
    title: "Purchase Orders — Pending PO items",
    successHint: "Shows line items still pending on purchase orders. Filter by date range, PO number, project, or vendor.",
    prompts: [
      { label: "By date range", text: "Show pending PO items between 2026-01-01 and 2026-03-31." },
      { label: "By PO number", text: "What items are pending for PO no PO-12345?" },
      { label: "By project", text: "What items are pending for project no P-1001?" },
      { label: "By vendor", text: "Show pending PO items for vendor Rexel." },
    ],
  },
  "agent-capabilities": {
    title: "Agent Mode Capabilities",
    intro:
      "In Agent Mode, Eva connects to QuotePlan to run real actions—not only answers from your documentation. Open the menu (☰) for task-specific prompts under Project, Purchase Orders, and Timesheet.",
    capabilitySections: [
      {
        subtitle: "Project",
        items: [
          "Create a new project from scratch (name + customer).",
          "Create a project by copying an existing one (project id + new name + customer).",
          "Count quoted or active projects (with or without a date range).",
          "Count quoted projects for a specific customer.",
          "Project graphs and charts (status counts, month-wise trends, status distribution, P&L chart).",
          "All details of a project (by project no or quotation no).",
          "Project name lookup by project or quotation number.",
          "Projects due by a specific date.",
          "Filtered project list by status and date range.",
          "Which projects use a catalog / BOM item.",
          "Project P&L — quoted vs actual cost (summary and detailed breakdown).",
        ],
      },
      {
        subtitle: "Purchase Orders",
        items: [
          "Pending PO list — filter by date range, PO number, project, or vendor.",
          "Partially received POs — filter by date range, PO number, project, or vendor.",
          "Pending PO items — filter by date range, PO number, project, or vendor.",
        ],
      },
      {
        subtitle: "Timesheet",
        items: [
          "PTO used, remaining, and balance for a named employee or all employees.",
          "Weekly user-wise timesheet — filter by user, project, status, or date range.",
          "Weekly project-wise timesheet — filter by project number/name, user, status, or date range.",
        ],
      },
      {
        subtitle: "Tips",
        items: [
          "Use the ☰ menu to pick a task; each option shows example prompts you can copy.",
          "For charts, include words like graph, chart, bar, or trend in your message.",
          "Documentation and how-to questions work in Chat mode; data actions work in Agent mode.",
        ],
      },
    ],
    formatHint:
      "Quick keywords: create, copy, how many, list, lookup, graph, chart, P&L, pending PO, partially received, catalog item, due date, customer, PTO, timesheet, weekly user wise, weekly project wise.",
  },
  "timesheet-overview": {
    title: "Timesheet & PTO Agent Actions",
    intro:
      "Ask me in plain English — with an employee name, project number, status, or date range — and I will fetch the live result from QuotePlan.",
    successHint: "Copy or edit any example below, or pick a report type for more sample prompts.",
    capabilitySections: [
      {
        subtitle: "PTO",
        items: [
          "How much PTO has John Smith used this year",
          "Show PTO report for John Smith from 2026-01-01 to 2026-12-31",
          "Show PTO report this year",
        ],
      },
      {
        subtitle: "Weekly user-wise timesheet",
        items: [
          "Show weekly user wise timesheet for user John Smith from 2026-01-01 to 2026-01-31",
          "Show approved weekly user wise timesheet from 2026-01-01 to 2026-01-31",
          "Show weekly user wise timesheet for user John Smith this year",
        ],
      },
      {
        subtitle: "Weekly project-wise timesheet",
        items: [
          "Show weekly project wise timesheet for project no P-1001",
          "Show weekly project wise timesheet for all projects from 2026-01-01 to 2026-12-31",
          "Show weekly project wise timesheet for John Smith for project P-1001",
        ],
      },
    ],
    subGuides: [
      {
        heading: "PTO",
        items: [
          { action: "timesheet-pto-named", label: "PTO for a named employee" },
          { action: "timesheet-pto-all", label: "PTO for all employees" },
        ],
      },
      {
        heading: "Weekly reports",
        items: [
          { action: "timesheet-weekly-user", label: "Weekly user-wise timesheet" },
          { action: "timesheet-weekly-project", label: "Weekly project-wise timesheet" },
        ],
      },
    ],
    clickableExamples: true,
  },
  "timesheet-pto-named": {
    title: "PTO — Named employee",
    intro: "Tell me whose PTO you want and the year or date range to check.",
    successHint: "Shows allowed, used, and remaining PTO for one employee.",
    formatHint: "Replace <Employee Name> with the real QuotePlan full name.",
    prompts: [
      { label: "Used this year", text: "How much PTO has <Employee Name> used this year" },
      { label: "Used, remaining, and balance", text: "How many PTOs are available for User <Employee Name> and how many used and how much Balance in 2026" },
      { label: "Named employee date range", text: "Show PTO report for <Employee Name> from 2026-01-01 to 2026-12-31" },
    ],
  },
  "timesheet-pto-all": {
    title: "PTO — All employees",
    intro: "Tell me the year or date range for the company-wide PTO report.",
    successHint: "Company-wide PTO table when you do not name one person.",
    prompts: [
      { label: "This year", text: "Show PTO report this year" },
      { label: "Date range", text: "Show PTO for all employees from 2026-01-01 to 2026-12-31" },
    ],
  },
  "timesheet-weekly-user": {
    title: "Weekly user-wise timesheet",
    intro:
      "Please specify an employee name, project number, status, or a date range.",
    successHint: "Weekly hours grouped by user. Add at least one filter before running the report.",
    formatHint: "Include the words weekly and user wise (or by user).",
    prompts: [
      { label: "By user this year", text: "Show weekly user wise timesheet for user <Employee Name> this year" },
      { label: "By user and date range", text: "Show weekly timesheet by user <Employee Name> from 2026-01-01 to 2026-01-31" },
      { label: "Approved rows", text: "Show approved weekly user wise timesheet from 2026-01-01 to 2026-01-31" },
    ],
  },
  "timesheet-weekly-project": {
    title: "Weekly project-wise timesheet",
    intro:
      "Please specify a project number or name, employee name, status, or a date range.",
    successHint: "Weekly hours grouped by project. Add at least one filter before running the report.",
    formatHint: "Include the words weekly and project wise.",
    prompts: [
      { label: "By project number", text: "Show weekly project wise timesheet for project no <Project Number>" },
      { label: "All projects in a date range", text: "Show weekly project wise timesheet for all projects from 2026-01-01 to 2026-12-31" },
      { label: "Approved status", text: "Show weekly project wise timesheet for all Approved Status" },
      { label: "User on a project", text: "Show weekly project wise timesheet for <Employee Name> for project <Project Number>" },
    ],
  },
}

const CHAT_MENU_OVERVIEW = {
  action: "agent-capabilities",
  label: "Agent Mode Capabilities",
}

const CHAT_MENU_SECTIONS = [
  {
    id: "project",
    label: "Project",
    icon: "P",
    groups: [
      {
        heading: "Create",
        items: [
          { action: "project-create", label: "Create from scratch" },
          { action: "project-copy", label: "Create by copying a project" },
        ],
      },
      {
        heading: "Counts & graphs",
        items: [
          { action: "project-count-quoted", label: "No. of quoted projects" },
          { action: "project-count-quoted-customer", label: "Quoted projects by customer" },
          { action: "project-count-active", label: "No. of active projects" },
          { action: "project-graph", label: "Project graphs & charts" },
        ],
      },
      {
        heading: "Lookup & lists",
        items: [
          { action: "project-lookup", label: "All details of a project" },
          { action: "project-lookup-name", label: "Project name by no / quotation" },
          { action: "project-due-date", label: "Projects due by date" },
          { action: "project-list", label: "Project list (status & dates)" },
          { action: "item-catalog-projects", label: "Item used in which projects" },
        ],
      },
      {
        heading: "P&L",
        items: [
          { action: "project-pnl", label: "P&L — quoted vs actual" },
          { action: "project-pnl-detail", label: "Detailed project P&L" },
        ],
      },
    ],
  },
  {
    id: "po",
    label: "Purchase Orders",
    icon: "O",
    groups: [
      {
        items: [
          { action: "po-pending-list", label: "Pending PO list" },
          { action: "po-partial-received", label: "Partially received POs" },
          { action: "po-pending-items", label: "Pending PO items" },
        ],
      },
    ],
  },
  {
    id: "timesheet",
    label: "Timesheet",
    icon: "T",
    groups: [
      {
        heading: "PTO",
        items: [
          { action: "timesheet-pto-named", label: "PTO for a named employee" },
          { action: "timesheet-pto-all", label: "PTO for all employees" },
        ],
      },
      {
        heading: "Weekly reports",
        items: [
          { action: "timesheet-weekly-user", label: "Weekly user-wise timesheet" },
          { action: "timesheet-weekly-project", label: "Weekly project-wise timesheet" },
        ],
      },
    ],
  },
]

function appendMenuTaskGuidePrompts(section, guide) {
  const promptRows = Array.isArray(guide.prompts) ? guide.prompts : []
  if (promptRows.length) {
    const sampleLabel = document.createElement("div")
    sampleLabel.className = "menu-task-guide-sample-label"
    sampleLabel.textContent = "Try these prompts"
    section.appendChild(sampleLabel)
    for (let i = 0; i < promptRows.length; i++) {
      const row = promptRows[i]
      if (!row || !row.text) continue
      const block = document.createElement("div")
      block.className = "menu-task-guide-prompt-block"
      if (row.label) {
        const rowLabel = document.createElement("div")
        rowLabel.className = "menu-task-guide-prompt-label"
        rowLabel.textContent = row.label
        block.appendChild(rowLabel)
      }
      const sample = document.createElement("button")
      sample.type = "button"
      sample.className = "menu-task-guide-sample"
      sample.textContent = row.text
      sample.addEventListener("click", function () {
        if (!questionInput || !chatForm) return
        questionInput.value = row.text
        questionInput.focus()
        chatForm.dispatchEvent(new Event("submit"))
      })
      block.appendChild(sample)
      section.appendChild(block)
    }
    return
  }
  if (!guide.samplePrompt) return
  const sampleLabel = document.createElement("div")
  sampleLabel.className = "menu-task-guide-sample-label"
  sampleLabel.textContent = "Try this prompt"
  section.appendChild(sampleLabel)
  const sample = document.createElement("button")
  sample.type = "button"
  sample.className = "menu-task-guide-sample"
  sample.textContent = guide.samplePrompt
  sample.addEventListener("click", function () {
    if (!questionInput || !chatForm) return
    questionInput.value = guide.samplePrompt
    questionInput.focus()
    chatForm.dispatchEvent(new Event("submit"))
  })
  section.appendChild(sample)
}

function handleMenuGuideAction(action) {
  if (!action) return
  showProjectTaskGuideFromMenu(action)
  if (action === "project-create") focusOrOpenProjectCtaFromMenu()
  else if (action === "project-copy") focusOrOpenCopyProjectFormFromMenu()
  else if (action === "project-graph") focusOrOpenProjectGraphFromMenu()
}

function appendMenuTaskGuideSubGuides(section, guide) {
  const groups = Array.isArray(guide.subGuides) ? guide.subGuides : []
  if (!groups.length) return
  for (let i = 0; i < groups.length; i++) {
    const group = groups[i]
    const groupWrap = document.createElement("div")
    groupWrap.className = "menu-task-guide-subguide-group"
    if (group.heading) {
      const heading = document.createElement("div")
      heading.className = "menu-task-guide-subguide-heading"
      heading.textContent = group.heading
      groupWrap.appendChild(heading)
    }
    const actions = document.createElement("div")
    actions.className = "menu-task-guide-subguide-actions"
    const items = Array.isArray(group.items) ? group.items : []
    for (let j = 0; j < items.length; j++) {
      const item = items[j]
      if (!item || !item.action) continue
      const btn = document.createElement("button")
      btn.type = "button"
      btn.className = "menu-task-guide-subguide-btn"
      btn.textContent = item.label || item.action
      btn.addEventListener("click", function () {
        handleMenuGuideAction(item.action)
      })
      actions.appendChild(btn)
    }
    groupWrap.appendChild(actions)
    section.appendChild(groupWrap)
  }
}

function buildChatMenuMobileHtml(sections) {
  let html = '<div class="chat-menu-mobile-head">Agent actions</div><div class="chat-menu-mobile-list">'
  if (CHAT_MENU_OVERVIEW && CHAT_MENU_OVERVIEW.action) {
    html +=
      '<button type="button" class="chat-menu-mobile-item chat-menu-mobile-item--capabilities" data-menu-action="' +
      CHAT_MENU_OVERVIEW.action +
      '">' +
      CHAT_MENU_OVERVIEW.label +
      "</button>"
  }
  for (let s = 0; s < sections.length; s++) {
    const section = sections[s]
    html +=
      '<button type="button" class="chat-menu-mobile-module" data-menu-module="' +
      section.id +
      '" aria-expanded="false">' +
      '<span class="chat-menu-mobile-module-icon">' +
      (section.icon || "") +
      "</span>" +
      "<span>" +
      section.label +
      "</span>" +
      '<span class="chat-menu-mobile-module-caret">›</span>' +
      "</button>"
    html += '<div class="chat-menu-mobile-module-body" data-menu-module-body="' + section.id + '">'
    const groups = section.groups || []
    for (let g = 0; g < groups.length; g++) {
      const group = groups[g]
      if (group.heading) {
        html += '<div class="chat-menu-mobile-section">' + group.heading + "</div>"
      }
      const items = group.items || []
      for (let i = 0; i < items.length; i++) {
        const item = items[i]
        html +=
          '<button type="button" class="chat-menu-mobile-item" data-menu-action="' +
          item.action +
          '">' +
          item.label +
          "</button>"
      }
    }
    html += "</div>"
  }
  html += "</div>"
  return html
}

function buildChatMenuDesktopHtml(sections) {
  let html = ""
  if (CHAT_MENU_OVERVIEW && CHAT_MENU_OVERVIEW.action) {
    html +=
      '<button type="button" class="chat-menu-item chat-menu-item-capabilities" data-menu-action="' +
      CHAT_MENU_OVERVIEW.action +
      '">' +
      '  <span class="chat-menu-item-icon">★</span>' +
      "  <span>" +
      CHAT_MENU_OVERVIEW.label +
      "</span>" +
      "</button>"
  }
  for (let s = 0; s < sections.length; s++) {
    const section = sections[s]
    const groups = section.groups || []
    let submenuHtml = ""
    for (let g = 0; g < groups.length; g++) {
      const group = groups[g]
      if (group.heading) {
        submenuHtml += '<div class="chat-submenu-section">' + group.heading + "</div>"
      }
      const items = group.items || []
      for (let i = 0; i < items.length; i++) {
        const item = items[i]
        submenuHtml +=
          '<button type="button" class="chat-menu-item chat-submenu-item" data-menu-action="' +
          item.action +
          '">' +
          item.label +
          "</button>"
      }
    }
    html +=
      '<div class="chat-menu-item chat-menu-item-parent" data-menu-parent="' +
      section.id +
      '">' +
      '  <span class="chat-menu-item-icon">' +
      (section.icon || "") +
      "</span>" +
      "  <span>" +
      section.label +
      "</span>" +
      '  <span class="chat-menu-item-caret">›</span>' +
      '  <div class="chat-submenu-dropdown" data-menu-submenu="' +
      section.id +
      '">' +
      submenuHtml +
      "  </div>" +
      "</div>"
  }
  return html
}

function showProjectTaskGuideFromMenu(action) {
  if (!messagesContainer) return
  const guide = PROJECT_MENU_ACTION_GUIDES[action]
  if (!guide) return

  const wrapper = document.createElement("div")
  wrapper.className = "message bot-message"
  const body = document.createElement("div")
  body.className = "message-body"
  const section = document.createElement("div")
  section.className = "answer-section menu-task-guide"

  const title = document.createElement("h3")
  title.textContent = guide.title
  section.appendChild(title)

  if (guide.intro) {
    const intro = document.createElement("p")
    intro.className = "menu-task-guide-text menu-task-guide-intro"
    intro.textContent = guide.intro
    section.appendChild(intro)
  }

  const capBlocks = guide.capabilitySections
  if (capBlocks && capBlocks.length) {
    if (guide.clickableExamples) {
      const sampleLabel = document.createElement("div")
      sampleLabel.className = "menu-task-guide-sample-label"
      sampleLabel.textContent = "You can say"
      section.appendChild(sampleLabel)
    }
    for (let i = 0; i < capBlocks.length; i++) {
      const block = capBlocks[i]
      const sub = document.createElement("h4")
      sub.className = "menu-task-guide-subtitle"
      sub.textContent = block.subtitle || ""
      section.appendChild(sub)
      const ul = document.createElement("ul")
      ul.className = "menu-task-guide-list"
      const items = block.items || []
      for (let j = 0; j < items.length; j++) {
        const itemText = String(items[j] || "").trim()
        if (!itemText) continue
        if (guide.clickableExamples) {
          const li = document.createElement("li")
          const btn = document.createElement("button")
          btn.type = "button"
          btn.className = "menu-task-guide-example-btn"
          btn.textContent = itemText
          btn.addEventListener("click", function () {
            if (!questionInput || !chatForm) return
            questionInput.value = itemText
            questionInput.focus()
            chatForm.dispatchEvent(new Event("submit"))
          })
          li.appendChild(btn)
          ul.appendChild(li)
        } else {
          const li = document.createElement("li")
          li.textContent = itemText
          ul.appendChild(li)
        }
      }
      section.appendChild(ul)
    }
  } else if (guide.successHint) {
    const info = document.createElement("p")
    info.className = "menu-task-guide-text"
    info.textContent = guide.successHint
    section.appendChild(info)
  }

  if (guide.subGuides && guide.subGuides.length) {
    const taskLabel = document.createElement("div")
    taskLabel.className = "menu-task-guide-sample-label menu-task-guide-sample-label--tasks"
    taskLabel.textContent = "Or pick a task for more examples"
    section.appendChild(taskLabel)
  }

  appendMenuTaskGuideSubGuides(section, guide)

  if (guide.formatHint) {
    const format = document.createElement("div")
    format.className = "menu-task-guide-format"
    format.textContent = guide.formatHint
    section.appendChild(format)
  }

  appendMenuTaskGuidePrompts(section, guide)

  body.appendChild(section)
  wrapper.appendChild(body)
  messagesContainer.appendChild(wrapper)

  try {
    wrapper.scrollIntoView({ behavior: "smooth", block: "center" })
  } catch (_) {
    scrollToBottom()
  }
}

function ensureChatMenuDropdown() {
  if (chatMenuDropdownEl) return chatMenuDropdownEl
  if (!chatWidget) return null
  const isFullscreen = chatWidget.classList.contains("chat-widget-fullscreen")
  const menuHost =
    (chatMenuBtn && chatMenuBtn.parentElement) || chatWidget.querySelector(".chat-header")
  if (!menuHost && !isFullscreen) return null
  const dropdown = document.createElement("div")
  dropdown.className = "chat-menu-dropdown"
  const widgetWidth = chatWidget && chatWidget.getBoundingClientRect
    ? Number(chatWidget.getBoundingClientRect().width) || 0
    : 0
  const viewportCompact =
    typeof window !== "undefined" &&
    !!window.matchMedia &&
    window.matchMedia("(max-width: 820px)").matches
  // Use compact panel when either viewport is small OR widget itself is narrow.
  const isCompactMenu = viewportCompact || (widgetWidth > 0 && widgetWidth <= 620)
  if (isFullscreen) {
    dropdown.classList.add("chat-menu-dropdown--fullscreen")
    dropdown.innerHTML = buildChatMenuDesktopHtml(CHAT_MENU_SECTIONS)
    chatWidget.appendChild(dropdown)
  } else if (isCompactMenu) {
    dropdown.classList.add("chat-menu-dropdown--mobile")
    dropdown.innerHTML = buildChatMenuMobileHtml(CHAT_MENU_SECTIONS)
    chatWidget.appendChild(dropdown)
  } else {
    dropdown.innerHTML = buildChatMenuDesktopHtml(CHAT_MENU_SECTIONS)
    menuHost.appendChild(dropdown)
  }
  chatMenuDropdownEl = dropdown
  dropdown.querySelectorAll("[data-menu-module]").forEach(function (btn) {
    btn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
      const moduleId = btn.getAttribute("data-menu-module")
      const body = dropdown.querySelector('[data-menu-module-body="' + moduleId + '"]')
      const willOpen = body && !body.classList.contains("is-open")
      dropdown.querySelectorAll("[data-menu-module]").forEach(function (other) {
        other.classList.remove("is-open")
        other.setAttribute("aria-expanded", "false")
      })
      dropdown.querySelectorAll("[data-menu-module-body]").forEach(function (otherBody) {
        otherBody.classList.remove("is-open")
      })
      if (willOpen && body) {
        btn.classList.add("is-open")
        btn.setAttribute("aria-expanded", "true")
        body.classList.add("is-open")
      }
    })
  })
  dropdown.querySelectorAll("[data-menu-action]").forEach(function (btn) {
    btn.addEventListener("click", function (e) {
      e.preventDefault()
      e.stopPropagation()
      const action = btn.getAttribute("data-menu-action")
      hideChatMenuDropdown()
      handleMenuGuideAction(action)
    })
  })
  document.addEventListener("click", onGlobalClickCloseMenu)
  positionChatMenuDropdown()
  return dropdown
}

function showProjectChoiceCardFromMenu() {
  if (!messagesContainer) return
  // Reuse existing choice card if already present
  let card = messagesContainer.querySelector(".project-choice-card")
  if (card) {
    try {
      card.scrollIntoView({ behavior: "smooth", block: "center" })
    } catch (_) {
      scrollToBottom()
    }
    return
  }
  const wrapper = document.createElement("div")
  wrapper.className = "message bot-message"
  const body = document.createElement("div")
  body.className = "message-body"
  const section = document.createElement("div")
  section.className = "answer-section project-choice-card"
  const title = document.createElement("h3")
  title.textContent = "Project options"
  section.appendChild(title)
  const intro = document.createElement("p")
  intro.textContent = "Choose how you want to create the Project:"
  section.appendChild(intro)
  const actions = document.createElement("div")
  actions.className = "project-choice-actions"

  const freshBtn = document.createElement("button")
  freshBtn.type = "button"
  freshBtn.className = "project-choice-btn primary"
  freshBtn.textContent = "Create Project"
  const copyBtn = document.createElement("button")
  copyBtn.type = "button"
  copyBtn.className = "project-choice-btn secondary"
  copyBtn.textContent = "Copy and Create Project"
  const graphBtn = document.createElement("button")
  graphBtn.type = "button"
  graphBtn.className = "project-choice-btn secondary"
  graphBtn.textContent = "Project Graphs"

  actions.appendChild(freshBtn)
  actions.appendChild(copyBtn)
  actions.appendChild(graphBtn)
  section.appendChild(actions)
  body.appendChild(section)
  wrapper.appendChild(body)
  messagesContainer.appendChild(wrapper)

  freshBtn.addEventListener("click", function () {
    focusOrOpenProjectCtaFromMenu()
  })
  copyBtn.addEventListener("click", function () {
    focusOrOpenCopyProjectFormFromMenu()
  })
  graphBtn.addEventListener("click", function () {
    focusOrOpenProjectGraphFromMenu()
  })

  try {
    wrapper.scrollIntoView({ behavior: "smooth", block: "center" })
  } catch (_) {
    scrollToBottom()
  }
}

function removeExistingProjectForms() {
  if (!messagesContainer) return
  const selectors = [".project-form", ".project-copy-form", ".project-graphs-form"]
  // PENDING (c2f40c0): add ".bom-configurator-form" to selectors above
  selectors.forEach(function (sel) {
    const nodes = messagesContainer.querySelectorAll(sel)
    nodes.forEach(function (node) {
      const wrapper = node.closest(".message")
      if (wrapper && wrapper.parentNode) wrapper.parentNode.removeChild(wrapper)
      else if (node.parentNode) node.parentNode.removeChild(node)
    })
  })
}

function focusOrOpenProjectCtaFromMenu() {
  if (!messagesContainer) return
  removeExistingProjectForms()

  const wrapper = document.createElement("div")
  wrapper.className = "message bot-message"
  const body = document.createElement("div")
  body.className = "message-body"
  const container = document.createElement("div")
  body.appendChild(container)
  wrapper.appendChild(body)
  messagesContainer.appendChild(wrapper)

  if (window.ChatbotProject && typeof window.ChatbotProject.renderProjectForm === "function") {
    window.ChatbotProject.renderProjectForm(container)
  }

  try {
    wrapper.scrollIntoView({ behavior: "smooth", block: "center" })
  } catch (_) {
    scrollToBottom()
  }
}

function focusOrOpenCopyProjectFormFromMenu() {
  if (!messagesContainer) return
  removeExistingProjectForms()

  const wrapper = document.createElement("div")
  wrapper.className = "message bot-message"
  const body = document.createElement("div")
  body.className = "message-body"
  const container = document.createElement("div")
  body.appendChild(container)
  wrapper.appendChild(body)
  messagesContainer.appendChild(wrapper)

  if (window.ChatbotProject && typeof window.ChatbotProject.renderCopyProjectForm === "function") {
    window.ChatbotProject.renderCopyProjectForm(container)
  }

  try {
    wrapper.scrollIntoView({ behavior: "smooth", block: "center" })
  } catch (_) {
    scrollToBottom()
  }
}

function focusOrOpenProjectGraphFromMenu() {
  if (!messagesContainer) return
  removeExistingProjectForms()

  const wrapper = document.createElement("div")
  wrapper.className = "message bot-message"
  const body = document.createElement("div")
  body.className = "message-body"
  const container = document.createElement("div")
  body.appendChild(container)
  wrapper.appendChild(body)
  messagesContainer.appendChild(wrapper)

  if (window.ChatbotProject && typeof window.ChatbotProject.renderProjectGraphsForm === "function") {
    window.ChatbotProject.renderProjectGraphsForm(container)
  } else {
    addMessage("Project Graphs form is not available right now.", false, false)
  }

  try {
    wrapper.scrollIntoView({ behavior: "smooth", block: "center" })
  } catch (_) {
    scrollToBottom()
  }
}

function focusOrOpenPoCtaFromMenu() {
  if (!messagesContainer) return
  const cta = messagesContainer.querySelector(".po-cta")
  if (!cta) {
    addMessage("Create PO option will appear here when your question is about creating a PO.", false, false)
    return
  }
  const btn = cta.querySelector(".po-cta-button")
  if (btn) {
    try {
      btn.click()
    } catch (_) {}
  }
  cta.classList.add("po-cta-highlight")
  try {
    cta.scrollIntoView({ behavior: "smooth", block: "center" })
  } catch (_) {
    scrollToBottom()
  }
}

if (chatMenuBtn) {
  chatMenuBtn.addEventListener("click", function (e) {
    e.preventDefault()
    e.stopPropagation()
    if (chatMenuDropdownEl) {
      hideChatMenuDropdown()
      return
    }
    ensureChatMenuDropdown()
    positionChatMenuDropdown()
  })
}

// Close modal when clicking outside (but keep it inside chatbot)
if (closeChatModal) closeChatModal.addEventListener("click", function (e) {
  if (e.target === closeChatModal) hideCloseChatModal()
})
if (responsibleAiCloseBtn) responsibleAiCloseBtn.addEventListener("click", hideResponsibleAiModal)
if (responsibleAiModal) responsibleAiModal.addEventListener("click", function (e) {
  if (e.target === responsibleAiModal) hideResponsibleAiModal()
})
if (chatWidget) {
  chatWidget.addEventListener("click", function (e) {
    const target = e.target && e.target.closest ? e.target.closest("[data-responsible-ai-trigger]") : null
    if (!target) return
    e.preventDefault()
    showResponsibleAiModal()
  })
}

// Close feedback screen or modal with Escape key
document.addEventListener("keydown", function (e) {
  if (e.key !== "Escape") return
  if (responsibleAiModal && responsibleAiModal.classList.contains("show")) {
    hideResponsibleAiModal()
    return
  }
  if (feedbackScreen && !feedbackScreen.hasAttribute("hidden")) {
    hideFeedbackScreen()
    return
  }
  if (closeChatModal && closeChatModal.classList.contains("show")) {
    hideCloseChatModal()
    return
  }
  const renameModal = document.getElementById("chatRenameModal")
  if (renameModal && renameModal.classList.contains("show")) {
    hideRenameChatModal()
    return
  }
  if (chatWidget && chatWidget.classList.contains("chat-widget-fullscreen")) {
    setChatFullscreen(false, true)
  }
})

/* ================================================================
   QUICK PROMPT BUTTONS
   ================================================================ */
function setQuestionFromPrompt(button) {
  const text = button.textContent.trim()
  questionInput.value = text
  questionInput.focus()
  // Optionally auto-send
  chatForm.dispatchEvent(new Event("submit"))
}

/* ================================================================
   MESSAGE FORMATTING
   ================================================================ */
/** Strip control characters that can break HTML/UI (keep \\n \\r \\t). Production-safe. */
function safeForHtml(str) {
  if (str == null) return ""
  var s = String(str)
  var out = ""
  for (var i = 0; i < s.length; i++) {
    var code = s.charCodeAt(i)
    if (code >= 32 || code === 9 || code === 10 || code === 13) out += s[i]
    else if (code === 0) continue
    else out += " "
  }
  return out
}

function escapeHtml(str) {
  return String(str).replace(
    /[&"'<>]/g,
    (m) =>
      ({
        "&": "&amp;",
        '"': "&quot;",
        "'": "&#39;",
        "<": "&lt;",
        ">": "&gt;",
      })[m],
  )
}

/**
 * Light format for typing animation only: escape + line breaks. Keeps main thread responsive (avoids "Page Unresponsive").
 * Use formatMessage() for final display.
 */
function formatMessageLight(text) {
  if (text == null || typeof text !== "string") return ""
  const escaped = escapeHtml(String(text))
  return escaped.replace(/\n/g, "<br>")
}

/** Normalize extra spaces and line breaks so answers display cleanly. */
function normalizeWhitespace(text) {
  if (text == null || typeof text !== "string") return ""
  let s = text
    .replace(/\n{3,}/g, "\n\n")   // at most one blank line
    .replace(/[ \t]+/g, " ")      // collapse spaces/tabs to single space
  return s.split("\n").map((line) => line.trimRight()).join("\n").trim()
}

/**
 * Replace URLs in HTML string with clickable links (open in new tab).
 * Matches https?://, www., and youtu.be/ short links.
 */
function makeUrlsClickable(html) {
  if (!html || typeof html !== "string") return html
  const urlPattern = /(https?:\/\/[^\s<>"']+)|(www\.[^\s<>"']+)|(youtu\.be\/[^\s<>"']+)/gi
  return html.replace(urlPattern, (match) => {
    const href = match.startsWith("http") ? match : "https://" + match
    return '<a href="' + href + '" target="_blank" rel="noopener noreferrer" class="chat-link">' + match + "</a>"
  })
}

/**
 * Format bot message for professional display:
 * - ## Heading (main), ### Subheading
 * - Section headings: short lines ending with ":" (e.g. "Steps to...", "Result and Notes:")
 * - **bold**, *italic*, __italic__, `code`
 * - Bullet lists: - or • (optional leading space)
 * - Numbered lists: 1. 2. 3. and sub-numbering 1.1 1.2 2.1
 * - ParaGraph spacing, links, clean layout
 */
function formatMessage(text) {
  const safe = safeForHtml(String(text || ""))
  const normalized = normalizeWhitespace(safe)
  const escaped = escapeHtml(normalized)
  const lines = escaped.split("\n")
  const fragments = []
  let i = 0
  let lastWasHeading = false
  let lastWasStep = false
  let lastWasList = false
  function getIndent(s) {
    var m = (s || "").match(/^(\s+)/)
    return m ? m[1].length : 0
  }

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()
    // Blank line → skip after heading; skip after step if next is list (no <br><br> before answer-list)
    if (!trimmed) {
      if (lastWasHeading) { i++; continue }
      var nextLine = lines[i + 1]
      var nextTrimmed = (nextLine != null ? nextLine.trim() : "")
      var nextIsList = nextTrimmed && (getIndent(nextLine || "") >= 2 || /^[-•]\s+\S/.test(nextTrimmed))
      if ((lastWasStep || lastWasList) && nextIsList) { i++; continue }
      fragments.push("\n\n")
      i++
      continue
    }
    // Main heading (## …)
    if (/^##\s+.+/.test(trimmed)) {
      fragments.push('<p class="answer-intro">' + trimmed.replace(/^##\s+/, "") + "</p>")
      lastWasHeading = true
      lastWasStep = false
      lastWasList = false
      i++
      continue
    }
    // Subheading (### …)
    if (/^###\s+.+/.test(trimmed)) {
      fragments.push('<p class="answer-subhead">' + trimmed.replace(/^###\s+/, "") + "</p>")
      lastWasHeading = true
      lastWasStep = false
      lastWasList = false
      i++
      continue
    }
    // Section heading: short line ending with ":" (e.g. "Steps to create BOM...", "Result and Notes:")
    if (trimmed.length < 120 && trimmed.endsWith(":") && !/^\d+\.?\s/.test(trimmed) && !/^[-•]\s/.test(trimmed)) {
      fragments.push('<p class="answer-subhead answer-section-head">' + trimmed + "</p>")
      lastWasHeading = true
      lastWasStep = false
      lastWasList = false
      i++
      continue
    }
    lastWasHeading = false
    lastWasStep = false
    lastWasList = false
    // Bullet list (- or •, allow leading space)
    if (/^\s*[-•]\s+\S/.test(line) || (/^[-•]\s+/.test(trimmed) && trimmed.length > 1)) {
      lastWasHeading = false
      const items = []
      while (i < lines.length) {
        const t = lines[i].trim()
        if (!t) { fragments.push("\n"); i++; continue }
        if (!/^[-•]\s+/.test(t)) break
        items.push(t.replace(/^[-•]\s+/, "").trim())
        i++
      }
      if (items.length) {
        const lis = items.map((t) => "<li>" + t + "</li>").join("")
        fragments.push('<ul class="answer-list">' + lis + "</ul>")
        lastWasList = true
      }
      continue
    }
    // Numbered steps from backend: show full line as-is (no frontend numbering; backend owns 1. 2. 3. / 1.1 1.2)
    if (/^\s*\d+\.\d*\.?\s+\S/.test(line) || /^\d+\.\d*\.?\s+\S/.test(trimmed)) {
      lastWasHeading = false
      const stepLines = []
      while (i < lines.length) {
        const t = lines[i].trim()
        if (!t) { stepLines.push(null); i++; continue }
        if (!/^\d+\.\d*\.?\s+\S/.test(t)) break
        stepLines.push(t)
        i++
      }
      if (stepLines.length) {
        const block = stepLines.filter(function (t) { return t !== null }).map(function (t) {
          return "<p class=\"answer-step\">" + safeForHtml(t) + "</p>"
        }).join("")
        fragments.push(block)
        lastWasStep = true
        lastWasList = false
      }
      continue
    }
    // Indented block (sub-steps as bullets from backend): 2+ spaces → hierarchy with ul/li; "- " lines = bullets
    if (getIndent(line) >= 2) {
      lastWasHeading = false
      lastWasStep = false
      var indentBlock = []
      while (i < lines.length) {
        var l = lines[i]
        var t = l.trim()
        if (!t) { indentBlock.push({ indent: 0, content: "" }); i++; continue }
        var ind = getIndent(l)
        if (ind < 2) break
        var content = l.replace(/^\s+/, "").trim()
        indentBlock.push({ indent: ind, content: content })
        i++
      }
      if (indentBlock.length) {
        var listItems = []
        for (var j = 0; j < indentBlock.length; j++) {
          var item = indentBlock[j]
          if (!item.content) { listItems.push({ level: 0, html: "<br>" }); continue }
          var text = item.content.replace(/^[-•]\s+/, "").trim()
          var isBullet = /^[-•]\s+/.test(item.content)
          var level = item.indent >= 4 ? 2 : 1
          if (isBullet) {
            listItems.push({ level: level, text: text })
          } else {
            listItems.push({ level: 0, html: '<div class="answer-indent-line" style="padding-left:' + (level === 2 ? 2 : 1) + 'em">' + item.content + "</div>" })
          }
        }
        var ulParts = []
        var openLevel = 0
        for (var k = 0; k < listItems.length; k++) {
          var it = listItems[k]
          if (it.html) {
            while (openLevel > 0) { ulParts.push("</ul>"); openLevel-- }
            if (it.html !== "<br>" || ulParts.length > 0) ulParts.push(it.html)
            continue
          }
          if (it.level === 1) {
            while (openLevel > 0) { ulParts.push("</ul>"); openLevel-- }
            if (openLevel === 0) ulParts.push('<ul class="answer-sublist">')
            openLevel = 1
            ulParts.push("<li>" + it.text + "</li>")
          } else {
            if (openLevel < 2) { ulParts.push('<ul class="answer-sublist answer-sublist-nested">'); openLevel = 2 }
            ulParts.push("<li>" + it.text + "</li>")
          }
        }
        while (openLevel > 0) { ulParts.push("</ul>"); openLevel-- }
        fragments.push('<div class="answer-indent">' + ulParts.join("") + "</div>")
        lastWasList = true
      }
      continue
    }

    // Plain paraGraph line (keep newline for later \n -> <br>)
    lastWasHeading = false
    fragments.push(line + "\n")
    i++
  }

  let full = fragments.join("")
  // Inline: bold (before italic so ** is not broken)
  full = full.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
  // Italic: single * (not **)
  full = full.replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
  full = full.replace(/__(.+?)__/g, "<em>$1</em>")
  // Inline code
  full = full.replace(/`([^`]+)`/g, "<code class=\"answer-inline-code\">$1</code>")
  // URLs → clickable links (new tab)
  full = makeUrlsClickable(full)
  // Line breaks (double \n → paraGraph break for spacing)
  full = full.replace(/\n\n+/g, "<br><br>").replace(/\n/g, "<br>")
  // Remove double br between step and list/indent (no extra gap after answer-step)
  full = full.replace(/<\/p><br><br><ul class="answer-list"/g, '</p><ul class="answer-list"')
  full = full.replace(/<\/p><br><br><div class="answer-indent"/g, '</p><div class="answer-indent"')
  full = full.replace(/<\/p><br><br><p class="answer-step"/g, '</p><p class="answer-step"')
  // Also guard single <br> variants from mixed backend/frontend whitespace.
  full = full.replace(/<\/p><br><ul class="answer-list"/g, '</p><ul class="answer-list"')
  full = full.replace(/<\/p><br><div class="answer-indent"/g, '</p><div class="answer-indent"')
  full = full.replace(/<\/p><br><p class="answer-step"/g, '</p><p class="answer-step"')
  return full
}

/** Max chars to process in formatAnswer; longer answers are truncated to avoid UI hang (e.g. long reimbursement steps). */
/** Format bot answers: structure and indentation. No length limit (main answer uses formatMessage). */
function formatAnswer(text) {
  if (!text || typeof text !== "string") return ""
  const safe = safeForHtml(String(text))
  const normalized = normalizeWhitespace(safe)
  function escape(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")
  }
  function styleInline(s) {
    return s
      .replace(/\*\*\*([^*]+)\*\*\*/g, "<strong><em>$1</em></strong>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>")
  }
  let escaped = escape(normalized)
  escaped = styleInline(escaped)
  const lines = escaped.split("\n")
  const out = []
  function getIndent(line) {
    const m = line.match(/^(\s+)/)
    return m ? m[1].length : 0
  }
  function stripIndent(line) {
    return line.replace(/^\s+/, "")
  }
  function renderIndentLines(indentLines) {
    return indentLines
      .map(function (line) {
        const spaces = getIndent(line)
        const content = stripIndent(line)
        if (!content) return ""
        const pad = spaces * 0.25
        return '<div class="answer-indent-line" style="padding-left:' + pad + 'em">' + content + "</div>"
      })
      .join("")
  }
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()
    if (!trimmed) {
      out.push("<br>")
      i++
      continue
    }
    const indent = getIndent(line)
    const content = stripIndent(line)
    if (indent === 0 && /^\d+[.)]\s/.test(content)) {
      const stepLines = []
      while (i < lines.length) {
        const st = stripIndent(lines[i])
        if (st === "") { i++; continue }
        if (getIndent(lines[i]) !== 0 || !/^\d+[.)]\s/.test(st)) break
        stepLines.push(st)
        i++
      }
      stepLines.forEach(function (fullLine) {
        out.push("<p class=\"answer-step\">" + fullLine + "</p>")
      })
      const indentLines = []
      while (i < lines.length && (getIndent(lines[i]) > 0 || /^\s*\d+\.\d+/.test(stripIndent(lines[i])))) {
        if (lines[i].trim()) indentLines.push(lines[i])
        i++
      }
      if (indentLines.length) {
        out.push('<div class="answer-indent">' + renderIndentLines(indentLines) + "</div>")
      }
      continue
    }
    if (indent === 0 && /^[-•*]\s/.test(content)) {
      const bulletItems = []
      while (i < lines.length) {
        const bl = lines[i]
        const blIndent = getIndent(bl)
        const blContent = stripIndent(bl)
        if (blContent === "") { i++; continue }
        if (blIndent === 0 && !/^[-•*]\s/.test(blContent)) break
        if (blIndent > 0) {
          bulletItems.push("<li class=\"indent\">" + blContent.replace(/^[-•*]\s*/, "") + "</li>")
        } else {
          const bulletM = blContent.match(/^[-•*]\s*(.*)/)
          bulletItems.push("<li>" + (bulletM ? bulletM[1].trim() : blContent) + "</li>")
        }
        i++
      }
      out.push("<ul class=\"list-top\">" + bulletItems.join("") + "</ul>")
      continue
    }
    if (indent === 0 && /^\d+\.\d+[.)]?\s*/.test(content)) {
      const subNumLines = []
      while (i < lines.length && (getIndent(lines[i]) > 0 || /^\d+\.\d+[.)]?\s*/.test(stripIndent(lines[i])) || /^[-•*]\s/.test(stripIndent(lines[i])))) {
        if (lines[i].trim()) subNumLines.push(lines[i])
        i++
      }
      out.push('<div class="answer-indent">' + renderIndentLines(subNumLines) + "</div>")
      continue
    }
    if (indent >= 2) {
      const indentGroup = []
      while (i < lines.length && getIndent(lines[i]) >= 2) {
        if (lines[i].trim()) indentGroup.push(lines[i])
        i++
      }
      out.push('<div class="answer-indent">' + renderIndentLines(indentGroup) + "</div>")
      continue
    }
    if (indent === 0 && trimmed.length < 120 && trimmed.slice(-1) === ":") {
      out.push("<p class=\"answer-heading answer-heading-bold\">" + trimmed + "</p>")
      i++
      continue
    }
    const paraLines = []
    while (i < lines.length && getIndent(lines[i]) === 0 && !/^\d+[.)]\s/.test(stripIndent(lines[i])) && !/^[-•*]\s/.test(stripIndent(lines[i]))) {
      if (lines[i].trim()) paraLines.push(lines[i].trim())
      i++
    }
    if (paraLines.length) out.push("<p>" + paraLines.join("<br>") + "</p>")
  }
  const raw = out.length ? out.join("") : "<p class=\"answer-plain\">" + escaped.replace(/\n/g, "<br>") + "</p>"
  return makeUrlsClickable(raw)
}

/* Auto-scroll to latest message with smooth animation - Always enabled */
function scrollToBottom() {
  // Use requestAnimationFrame for smooth scrolling
  requestAnimationFrame(() => {
    chatMessagesWrapper.scrollTo({
      top: chatMessagesWrapper.scrollHeight,
      behavior: 'smooth'
    })
  })
}

/* ================================================================
   TYPING ANIMATION
   ================================================================ */
function getTypingDelay(char, speed) {
  if (char === " ") return speed * TYPING.spaceMultiplier
  if (char === "." || char === "!" || char === "?" || char === ",") {
    return speed * TYPING.punctuationMultiplier
  }
  return speed
}

/** Yield to event loop every N chars so the page stays responsive (avoids "This page isn't responding"). */
const TYPING_YIELD_EVERY_CHARS = 12

function scheduleNext(typeChunk) {
  requestAnimationFrame(typeChunk)
}

function typeText(element, text, speed = TYPING.baseSpeed, callback = null) {
  let currentIndex = 0
  let displayText = ""
  let lastTick = performance.now()
  let nextDelay = speed

  const typeChunk = (now) => {
    if (currentIndex >= text.length) {
      element.innerHTML = formatMessage(text)
      if (callback) callback()
      return
    }
    if (now - lastTick < nextDelay) {
      scheduleNext(typeChunk)
      return
    }

    const endIndex = Math.min(currentIndex + TYPING.chunkSize, text.length)
    displayText += text.slice(currentIndex, endIndex)
    currentIndex = endIndex
    // Use light formatter during typing so main thread stays responsive (reference: live_server)
    element.innerHTML = formatMessageLight(displayText) + '<span class="typing-cursor">|</span>'
    scrollToBottom()

    const lastChar = text[currentIndex - 1]
    nextDelay = getTypingDelay(lastChar, speed)
    lastTick = now
    // Yield to main thread periodically so browser doesn't show "Page isn't responding"
    if (currentIndex > 0 && currentIndex % TYPING_YIELD_EVERY_CHARS < TYPING.chunkSize) {
      setTimeout(() => scheduleNext(typeChunk), 0)
    } else {
      scheduleNext(typeChunk)
    }
  }

  scheduleNext(typeChunk)
}

// Promise-based typing for async/await usage
function typeTextInElement(element, text, speed = TYPING.baseSpeed) {
  return new Promise((resolve) => {
    let currentIndex = 0
    let displayText = ""
    let lastTick = performance.now()
    let nextDelay = speed

    const typeChunk = (now) => {
      if (currentIndex >= text.length) {
        element.innerHTML = formatMessage(text)
        resolve()
        return
      }
      if (now - lastTick < nextDelay) {
        scheduleNext(typeChunk)
        return
      }

      const endIndex = Math.min(currentIndex + TYPING.chunkSize, text.length)
      displayText += text.slice(currentIndex, endIndex)
      currentIndex = endIndex
      // Use light formatter during typing so main thread stays responsive (reference: live_server)
      element.innerHTML = formatMessageLight(displayText) + '<span class="typing-cursor">|</span>'
      scrollToBottom()

      const lastChar = text[currentIndex - 1]
      nextDelay = getTypingDelay(lastChar, speed)
      lastTick = now
      if (currentIndex > 0 && currentIndex % TYPING_YIELD_EVERY_CHARS < TYPING.chunkSize) {
        setTimeout(() => scheduleNext(typeChunk), 0)
      } else {
        scheduleNext(typeChunk)
      }
    }

    scheduleNext(typeChunk)
  })
}

/* ================================================================
   MESSAGE RENDERING
   ================================================================ */
function addMessage(text, isUser = false, useTyping = false) {
  // Remove greeting on first message
  if (conversationCount === 0 && !isUser) {
    const greeting = messagesContainer.querySelector(".message-greeting")
    const prompts = messagesContainer.querySelector(".quick-prompts")
    if (greeting) greeting.remove()
    if (prompts) prompts.remove()
  }

  const messageDiv = document.createElement("div")
  messageDiv.className = `message ${isUser ? "user-message" : "bot-message"}`

  const body = document.createElement("div")
  body.className = "message-body"

  const contentDiv = document.createElement("div")
  contentDiv.className = "message-content"

  const typingEnabled = useTyping && isChatOpen() && isPageVisible()

  // For bot messages with typing animation
  if (!isUser && typingEnabled) {
    contentDiv.innerHTML = '<span class="typing-cursor">|</span>'
    messagesContainer.appendChild(messageDiv)
    body.appendChild(contentDiv)
    messageDiv.appendChild(body)
    scrollToBottom()
    
    // Start typing animation
    typeText(contentDiv, text, TYPING.baseSpeed, () => {
      scrollToBottom()
      scheduleSaveChatHistory()
    })
  } else {
    // User messages or non-typing messages show immediately
    contentDiv.innerHTML = formatMessage(text)
    body.appendChild(contentDiv)
    messageDiv.appendChild(body)
    messagesContainer.appendChild(messageDiv)
    if (isChatOpen() && isPageVisible()) scrollToBottom()
  }

  if (isUser) conversationCount++
  if (!isUser && (!isChatOpen() || !isPageVisible())) incrementUnreadCount()
  scheduleSaveChatHistory()
}

/* ================================================================
   LOADING INDICATOR & STUCK-STATE RECOVERY
   ================================================================ */
let loadingLongWaitTimeoutId = null
/** Safety timer: force-remove loading if fetch never resolves (so refresh always recovers). */
let loadingSafetyTimerId = null

function startLoadingStatusSequence() {
  const statusSteps = [
    { delayMs: 4000, text: "Analyzing your request and identifying key details..." },
    { delayMs: 5000, text: "Searching trusted sources and relevant context..." },
    { delayMs: 6000, text: "Reasoning through the best answer for you..." },
    { delayMs: 7000, text: "Finalizing a clear and accurate response..." }
  ]
  let stepIndex = 0

  const runNextStep = () => {
    if (stepIndex >= statusSteps.length) {
      loadingLongWaitTimeoutId = null
      return
    }

    const step = statusSteps[stepIndex++]
    loadingLongWaitTimeoutId = setTimeout(() => {
      const indicator = document.getElementById("loading-indicator")
      const message = document.getElementById("loading-message")
      if (!indicator || !message) {
        loadingLongWaitTimeoutId = null
        return
      }
      message.textContent = step.text
      runNextStep()
    }, step.delayMs)
  }

  runNextStep()
}

/** Force-reset request state: abort in-flight request, remove loading, re-enable input. Call on refresh/pageshow/pagehide so page never stays stuck. */
function resetChatbotRequestState() {
  if (loadingSafetyTimerId) {
    clearTimeout(loadingSafetyTimerId)
    loadingSafetyTimerId = null
  }
  if (currentChatTimeoutId) {
    clearTimeout(currentChatTimeoutId)
    currentChatTimeoutId = null
  }
  if (currentChatAbortController) {
    try { currentChatAbortController.abort() } catch (_) {}
    currentChatAbortController = null
  }
  if (loadingLongWaitTimeoutId) {
    clearTimeout(loadingLongWaitTimeoutId)
    loadingLongWaitTimeoutId = null
  }
  const loadingIndicator = document.getElementById("loading-indicator")
  if (loadingIndicator) loadingIndicator.remove()
  isAnswerInProgress = false
  if (questionInput) questionInput.disabled = false
  setSendButtonCancelMode(false)
}

/** Send button icon HTML (restore after cancel mode). */
const SEND_BTN_ICON = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M16.6915026,12.4744748 L3.50612381,13.2599618 C3.19218622,13.2599618 3.03521743,13.4170592 3.03521743,13.5741566 L1.15159189,20.0151496 C0.8376543,20.8006365 0.99,21.89 1.77946707,22.52 C2.41,22.99 3.50612381,23.1 4.13399899,22.8429026 L21.714504,14.0454487 C22.6563168,13.5741566 23.1272231,12.6315722 22.9702544,11.6889879 L4.13399899,1.16346272 C3.34915502,0.9 2.40734225,1.00636533 1.77946707,1.4776575 C0.994623095,2.10604706 0.837654326,3.0486314 1.15159189,3.99021575 L3.03521743,10.4311088 C3.03521743,10.5882061 3.19218622,10.7453035 3.50612381,10.7453035 L16.6915026,11.5307904 C16.6915026,11.5307904 17.1624089,11.5307904 17.1624089,12.0020826 C17.1624089,12.4744748 16.6915026,12.4744748 16.6915026,12.4744748 Z" fill="currentColor"/></svg>'
const CANCEL_BTN_ICON = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M19 6.41L17.59 5L12 10.59L6.41 5L5 6.41L10.59 12L5 17.59L6.41 19L12 13.41L17.59 19L19 17.59L13.41 12L19 6.41Z" fill="currentColor"/></svg>'

function setSendButtonCancelMode(active) {
  if (!sendBtn) return
  if (active) {
    sendBtn.disabled = false
    sendBtn.classList.add("send-btn-cancel")
    sendBtn.innerHTML = CANCEL_BTN_ICON
    sendBtn.setAttribute("aria-label", "Cancel request")
    sendBtn.setAttribute("title", "Cancel request")
  } else {
    sendBtn.classList.remove("send-btn-cancel")
    sendBtn.innerHTML = SEND_BTN_ICON
    sendBtn.setAttribute("aria-label", "Send message")
    sendBtn.setAttribute("title", "Send message")
    sendBtn.disabled = false
  }
}

function showLoadingIndicator() {
  if (loadingLongWaitTimeoutId) {
    clearTimeout(loadingLongWaitTimeoutId)
    loadingLongWaitTimeoutId = null
  }
  if (loadingSafetyTimerId) {
    clearTimeout(loadingSafetyTimerId)
    loadingSafetyTimerId = null
  }
  const messageDiv = document.createElement("div")
  messageDiv.className = "message bot-message"
  messageDiv.id = "loading-indicator"
  const body = document.createElement("div")
  body.className = "message-body"

  const bubble = document.createElement("div")
  bubble.className = "message-content loading-bubble"

  const loadingDiv = document.createElement("div")
  loadingDiv.className = "chatbot-loading"
  loadingDiv.innerHTML =
    '<div class="loading-dot"></div><div class="loading-dot"></div><div class="loading-dot"></div>'
  bubble.appendChild(loadingDiv)

  const loadingMessage = document.createElement("div")
  loadingMessage.className = "loading-message"
  loadingMessage.id = "loading-message"
  loadingMessage.textContent = "Understanding your question..."
  bubble.appendChild(loadingMessage)

  body.appendChild(bubble)
  messageDiv.appendChild(body)
  if (messagesContainer) messagesContainer.appendChild(messageDiv)
  scrollToBottom()

  startLoadingStatusSequence()

  var safetyMs = (CHATBOT_CONFIG && CHATBOT_CONFIG.fetchTimeoutMs ? CHATBOT_CONFIG.fetchTimeoutMs : 90000) + 20000
  loadingSafetyTimerId = setTimeout(function () {
    loadingSafetyTimerId = null
    resetChatbotRequestState()
  }, safetyMs)
}

function removeLoadingIndicator() {
  if (loadingSafetyTimerId) {
    clearTimeout(loadingSafetyTimerId)
    loadingSafetyTimerId = null
  }
  if (loadingLongWaitTimeoutId) {
    clearTimeout(loadingLongWaitTimeoutId)
    loadingLongWaitTimeoutId = null
  }
  const loadingIndicator = document.getElementById("loading-indicator")
  if (loadingIndicator) loadingIndicator.remove()
  setSendButtonCancelMode(false)
}

/* ================================================================
   API CALL & MESSAGE SENDING
   ================================================================ */
let lastQuestion = ""
/** Previous turn for follow-up context (e.g. "method 1" selection). */
let lastUserQuestion = ""
let lastBotAnswer = ""

/** In-memory cache: same question returns cached response (no API call). Key = normalized question, value = API response object. */
const RESPONSE_CACHE_MAX = 100
const responseCache = new Map()

/** Normalize question for cache key (trim + lowercase so "What is X?" and "what is x?" match). */
function getResponseCacheKey(question) {
  return (question || "").trim().toLowerCase()
}

/** Get cached response for a question, or null if not found. */
function getCachedResponse(cacheKey) {
  if (!cacheKey) return null
  const entry = responseCache.get(cacheKey)
  return entry != null ? entry : null
}

/** Store successful API response in cache; evict oldest if over limit. */
function setCachedResponse(cacheKey, data) {
  if (!cacheKey || !data || typeof data !== "object") return
  while (responseCache.size >= RESPONSE_CACHE_MAX) {
    const firstKey = responseCache.keys().next().value
    if (firstKey === undefined) break
    responseCache.delete(firstKey)
  }
  responseCache.set(cacheKey, data)
}

/** Optional: persist question/answer for history. No-op by default; override or extend if you need chat history. */
function saveChatToHistory(question, answer) {
  if (typeof question !== "string" || typeof answer !== "string") return
  try {
    var key = "quoteplan_chat_history"
    var raw = localStorage.getItem(key)
    var arr = raw ? JSON.parse(raw) : []
    arr.push({ q: question.slice(0, 200), a: answer.slice(0, 500), t: Date.now() })
    if (arr.length > 50) arr = arr.slice(-50)
    localStorage.setItem(key, JSON.stringify(arr))
  } catch (_) {}
}

/** AbortController for current chat request; Cancel button and timeout use this so UI can recover. */
let currentChatAbortController = null
/** Set when user cancels via the red ✕ send button; read in catch to show "Cancelled." message. */
let cancelRequestedByUser = false
let currentChatTimeoutId = null
/** Reconnection polling after backend disconnect (e.g. server restart). */
let reconnectionPollId = null

function checkBackendHealth() {
  const url = CHATBOT_CONFIG.healthUrl || ""
  if (!url) return Promise.resolve(false)
  const opts = { method: "GET" }
  if (typeof AbortSignal !== "undefined" && AbortSignal.timeout) opts.signal = AbortSignal.timeout(8000)
  return fetch(url, opts)
    .then(function (r) { return r.ok && r.json().then(function (d) { return d && d.status === "ok" }).catch(function () { return false }) })
    .catch(function () { return false })
}

function startReconnectionPolling() {
  if (reconnectionPollId) return
  var pollMs = 4000
  reconnectionPollId = setInterval(function () {
    checkBackendHealth().then(function (ok) {
      if (ok && reconnectionPollId) {
        clearInterval(reconnectionPollId)
        reconnectionPollId = null
        // Reconnected silently — do not inject a bot message into the chat thread.
      }
    })
  }, pollMs)
}

async function fetchWithRetry(url, options, retries = 2) {
  const timeoutMs = (options && options.timeoutMs) != null ? options.timeoutMs : CHATBOT_CONFIG.fetchTimeoutMs
  const externalSignal = options && options.signal
  let lastError = null
  for (let attempt = 0; attempt <= retries; attempt++) {
    const controller = externalSignal ? null : new AbortController()
    const timeoutId = externalSignal ? null : setTimeout(() => controller.abort(), timeoutMs)
    const { timeoutMs: _tm, signal: _s, ...restOptions } = options || {}
    const signal = externalSignal || (controller && controller.signal)
    const fetchOptions = { ...restOptions, signal }
    try {
      const response = await fetch(url, fetchOptions)
      if (timeoutId) clearTimeout(timeoutId)
      if (response.ok) return response

      if ([502, 503, 504].includes(response.status) && attempt < retries) {
        await new Promise((resolve) => setTimeout(resolve, 800 * (attempt + 1)))
        continue
      }
      return response
    } catch (err) {
      if (timeoutId) clearTimeout(timeoutId)
      lastError = err
      if (err.name === "AbortError") {
        lastError = new Error("The server did not respond in time. Please try again. If this keeps happening, the chatbot backend may be busy or unreachable.")
      }
      if (attempt >= retries) throw lastError
      await new Promise((resolve) => setTimeout(resolve, 800 * (attempt + 1)))
    }
  }
  throw lastError
}

function updateQuestionCharCount() {
  if (!charCountEl) return
  const len = (questionInput.value || "").length
  charCountEl.textContent = `${len}/${QUESTION_MAX_LENGTH}`
  charCountEl.classList.toggle("near-limit", len > QUESTION_MAX_LENGTH * 0.85)
}

function looksHindiOrHinglish(text) {
  const s = String(text || "")
  if (!s) return false
  if (/[\u0900-\u097F]/.test(s)) return true
  return /\b(kaise|kese|kya|kya|karna|karwana|dikhao|dikha|mujhe|aap|chahte|chahiye|kitne|kitna|hai)\b/i.test(s)
}

function clarificationTemplate(question, customQuestion) {
  const isHindiLike = looksHindiOrHinglish(question)
  const firstLine = (customQuestion && String(customQuestion).trim())
    ? String(customQuestion).trim()
    : (
      isHindiLike
        ? "Do you want information, or do you want me to perform an action?"
        : "Would you like information, or should I perform an action for you?"
    )
  const secondLine = isHindiLike
    ? "Reply: 'create project' ya 'last month quoted projects dikhao'."
    : "Reply with: 'create project' or 'show last month quoted projects'."
  return firstLine + "\n" + secondLine
}

function extractBackendErrorMessage(data, fallbackText) {
  const fallback = (fallbackText && String(fallbackText).trim())
    ? String(fallbackText).trim()
    : "Something went wrong. Please try again."
  if (!data) return fallback
  if (typeof data === "string") {
    const s = data.trim()
    return s || fallback
  }
  if (typeof data !== "object") return fallback
  let msg = data.error || data.answer || data.message || data.details || data.detail
  if (Array.isArray(msg)) {
    const first = msg[0]
    if (first && typeof first === "object") msg = first.msg || JSON.stringify(first)
    else msg = String(first || "")
  } else if (msg && typeof msg === "object") {
    msg = msg.msg || JSON.stringify(msg)
  }
  msg = (msg == null) ? "" : String(msg).trim()
  return msg || fallback
}

function isProjectInfoLookupQuery(question) {
  const q = String(question || "").trim().toLowerCase()
  if (!q || !/\bproject\b/.test(q)) return false
  const isQuestion =
    /\b(what|which|tell|give|find|show|get|who)\b/.test(q) || q.endsWith("?")
  const asksIdentifier =
    /\bproject\s*(?:no|number|#)\b/.test(q) ||
    /\bproject\s+name\b/.test(q) ||
    /\bquotation\s*(?:no|number)?\b/.test(q)
  const asksByName =
    /\bfor\s+project\s+name\b/.test(q) ||
    /\bby\s+project\s+name\b/.test(q) ||
    /\bproject\s+name\s+is\b/.test(q)
  return isQuestion && (asksIdentifier || asksByName)
}

function looksLikeLiveProjectCopyAction(question) {
  const q = String(question || "").trim().toLowerCase()
  if (!q) return false
  if (/\b[a-z]{1,12}-\d{4,}-\d{3,}\b/.test(q)) return true
  if (/\bcop(?:y|ied|ying)\b/.test(q) && /\bfrom\b/.test(q) && /\bprojects?\b/.test(q) && !/\bwhen\b/.test(q)) {
    return true
  }
  return false
}

function isMaterialTransferDocumentationQuestion(question) {
  const q = String(question || "").trim().toLowerCase()
  if (!q) return false
  if (/\b(show|shown|display|list|give\s+me|export|download)\b/.test(q) && !/\b(transfer|move|how|can|what|where)\b/.test(q)) {
    return false
  }
  if (/\btransfer\s+material(?:s)?\b/.test(q)) return true
  if (/\bmaterial(?:s)?\s+transfer\b/.test(q)) return true
  if (/\bbulk\s+(?:material\s+)?transfer\b/.test(q)) return true
  if (/\b(transfer|move)\b/.test(q) && /\b(material|materials|stock|inventory)\b/.test(q) && /\bprojects?\b/.test(q)) {
    return true
  }
  return false
}

function isProjectDocumentationQuestion(question) {
  const q = String(question || "").trim().toLowerCase()
  if (!q) return false

  // MM transfer material (incl. bulk / by destination PO) → RAG, not Copy & Create.
  if (isMaterialTransferDocumentationQuestion(q)) return true

  const hasProject =
    /\bprojects?\b/.test(q) ||
    q.includes("copy & create") ||
    /\bproject\s+(?:p\s*&\s*l|360)\b/.test(q)
  if (!hasProject) return false

  // BOM item copy between projects → RAG, not Copy & Create agent form.
  if (/\bcop(?:y|ied|ying)\b/.test(q) && /\bitems?\b/.test(q) && /\b(?:projects?|bom)\b/.test(q)) {
    return true
  }

  if (/copy\s*&\s*create/.test(q)) return true

  if (
    /\bcop(?:y|ied|ying)\b/.test(q) &&
    /\b(information|details|data|gets?\s+copied|not\s+copied|number|quotation|remain|retained|kept|preserved|setting|settings)\b/.test(q)
  ) {
    return true
  }

  if (/\bproject\s+number\b/.test(q) && /\bquotation\b/.test(q)) return true

  // Copy-project policy/behavior questions — RAG, not Copy & Create agent form.
  if (/\bcop(?:y|ied|ying)\b/.test(q) && /\bprojects?\b/.test(q) && !looksLikeLiveProjectCopyAction(q)) {
    if (/^(?:does|do|is|are|will|would|should|can|could|what|which|why)\b/.test(q)) return true
    if (/\b(when\s+i\s+cop(?:y|ied|ying)|carry[\s-]?over)\b/.test(q)) return true
  }

  const instructional =
    /\b(how|how\s+to|how\s+do|how\s+can|how\s+should|where\s+(?:can|do|should|to)|what\s+(?:is|are|details|information|happens)|which\s+(?:details|fields)|can\s+i|explain|difference|affect|impact|view)\b/.test(
      q,
    )
  const projectFeature =
    /\b(quotation\s+to\s+active|status\s+(?:from|changes?\s+from|change)\s+quotation|advanced\s+search|export\s+(?:the\s+)?project\s+list|search\s+(?:for\s+)?(?:an?\s+)?existing\s+project|search\s+(?:for\s+)?(?:a\s+)?project\s+by|modify(?:ing)?\s+(?:an?\s+)?(?:existing\s+)?project|modifying\s+(?:a\s+)?project|change\s+(?:while\s+)?modifying\s+(?:a\s+)?project|delete\s+(?:a\s+)?project|assign\s+(?:users?|tasks?|labor)|(?:add|assign)\s+(?:or\s+assign\s+)?tasks?|(?:add\s+(?:a\s+)?)?(?:note|activity)|share\s+(?:a\s+)?project\s+note|project\s+p\s*&\s*l|material.{0,25}labor.{0,25}expense|po.{0,40}(?:pr|grn|mr)|(?:pr|grn|mr).{0,40}activit)\b/.test(
      q,
    )
  if (instructional && projectFeature) return true

  if (/\bdifference\b/.test(q) && /\b(?:current|quoted|budget|actual)\s+value/.test(q)) return true

  if (
    /\b(?:affect|impact|changing|change)\b/.test(q) &&
    /\bbom\b/.test(q) &&
    (/\bproject\s+p\s*&\s*l\b/.test(q) || /\bp\s*&\s*l\b/.test(q))
  ) {
    return true
  }

  return false
}

function detectAgentUiIntent(question) {
  const q = String(question || "").trim().toLowerCase()
  if (!q) return null
  if (isProjectInfoLookupQuery(q)) return null
  if (isProjectDocumentationQuestion(q)) return null
  const isPnlLikeQuery =
    /\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b/.test(q) ||
    (
      /\b(graph|chart)\b/.test(q) &&
      /\b(quoted|quotation|actual|cost|margin|variance)\b/.test(q) &&
      /\bproject\b/.test(q)
    )
  const isHowRequest = /\bhow\b|\bkaise\b|\bkese\b/.test(q) || q.includes("कैसे")
  const hasProject = /\bproject\b|\bprojects\b/.test(q) || q.includes("प्रोजेक्ट")
  const asksMonthlyTrend =
    /\b(graph|chart|bar)\b/.test(q) &&
    /\b(month|months|monthly|monthwise|month-wise|trend)\b/.test(q) &&
    hasProject
  const hasCopy =
    /\b(copy|clone|duplicate)\b/.test(q) ||
    q.includes("copy and create") ||
    q.includes("कॉपी") ||
    q.includes("डुप्लिकेट")
  // Priority: if query has both "copy" and "create", open copy flow.
  if (hasProject && hasCopy && !isHowRequest && !isProjectInfoLookupQuery(q)) return "project-copy"
  const hasCreate =
    /\b(create|new|make|banao|banaye|banvana|banvana)\b/.test(q) ||
    q.includes("प्रोजेक्ट बनाओ") ||
    q.includes("प्रोजेक्ट बनाएं")
  if (hasProject && hasCreate && !isHowRequest) return "project-create"

  // Open graph form only for explicit UI workflow requests.
  // Status/count questions should remain normal chat answers.
  const asksGraphUi =
    /\b(open|form|screen|dashboard)\b/.test(q) ||
    /\b(project\s*graphs?|graphs?\s*for\s*project)\b/.test(q) ||
    q.includes("ग्राफ खोलो") ||
    q.includes("ग्राफ ओपन") ||
    q.includes("ग्राफ फॉर्म")
  const hasStatusOrCountSignal =
    /\b(active|quotation|complete|lost|hold|cancelled|canceled|enquiry|status)\b/.test(q) ||
    /\b(how\s+many|count|number|kitne|kitni|kitna)\b/.test(q) ||
    q.includes("कितने") ||
    q.includes("कितनी") ||
    q.includes("कितना")
  // P&L graph asks should go to /api/chat project-pnl flow, never open Project Graphs form.
  if (isPnlLikeQuery) return null
  if (asksMonthlyTrend) return null
  if (hasProject && asksGraphUi && !hasStatusOrCountSignal) return "project-graph"

  return null
}

async function detectAgentUiIntentSmart(question) {
  // Call OpenAI intent endpoint for project-related queries to reliably
  // separate "question" (counts/info) vs "action" (open forms/workflows).
  const q = String(question || "")
  const qLower = q.toLowerCase()

  // Method pick after a multi-method help answer → stay on /api/chat (RAG follow-up).
  const prevBot = String(lastBotAnswer || "").toLowerCase()
  const looksLikeMethodPick =
    /^(?:method|option)\s*[1-9]\b/.test(qLower) ||
    /^(?:the\s+)?(?:first|second|third|fourth|fifth)(?:\s+(?:one|method|option))?$/.test(qLower) ||
    /^[1-9]\s*[\.)]?\s*$/.test(qLower)
  const prevAskedMethod =
    prevBot.includes("which method") ||
    (prevBot.includes("method 1") && prevBot.includes("method 2")) ||
    prevBot.includes("reply with the method")
  if (looksLikeMethodPick && prevAskedMethod) {
    return { action: null, clarification: null }
  }

  const isPnlLikeQuery =
    /\b(p\s*&\s*l|pnl|profit\s+and\s+loss)\b/.test(qLower) ||
    (
      /\b(graph|chart)\b/.test(qLower) &&
      /\b(quoted|quotation|actual|cost|margin|variance)\b/.test(qLower) &&
      /\bproject\b/.test(qLower)
    )
  const seemsProjectRelated = /\bproject\b|\bprojects\b|\bप्रोजेक्ट\b/.test(qLower) || qLower.indexOf("project graphs") !== -1
  const hasHardCopySignal =
    /\b(copy|clone|duplicate)\b/.test(qLower) ||
    qLower.includes("copy and create") ||
    qLower.includes("कॉपी") ||
    qLower.includes("डुप्लिकेट")
  const isHowRequest = /\bhow\b|\bkaise\b|\bkese\b/.test(qLower) || qLower.includes("कैसे")
  const hasStatusOrCountSignal =
    /\b(active|quotation|quoted|complete|completed|lost|hold|cancelled|canceled|enquiry|inquiry|status)\b/.test(qLower) ||
    /\b(how\s+many|count|number|kitne|kitni|kitna)\b/.test(qLower) ||
    qLower.includes("कितने") ||
    qLower.includes("कितनी") ||
    qLower.includes("कितना")
  const hasDateWindowSignal =
    /\b(last|this|next|between|from|to|month|months|week|weeks|year|years|quarter|q[1-4]|today|yesterday)\b/.test(qLower)

  if (isProjectInfoLookupQuery(qLower)) {
    return { action: null, clarification: null }
  }

  if (isMaterialTransferDocumentationQuestion(qLower)) {
    return { action: null, clarification: null }
  }

  if (isProjectDocumentationQuestion(qLower)) {
    return { action: null, clarification: null }
  }

  // Hard guard: explicit copy intent should never open create-project form.
  if (seemsProjectRelated && hasHardCopySignal && !isHowRequest) {
    return { action: "project-copy", clarification: null }
  }

  const candidateAction = detectAgentUiIntent(question)
  if (isPnlLikeQuery) {
    // Always let backend /api/chat handle P&L intents and return structured P&L table.
    return { action: null, clarification: null }
  }
  if (!seemsProjectRelated && !candidateAction) {
    return { action: null, clarification: null }
  }

  try {
    const domainEl = document.getElementById("domain_chatbot")
    const userEl = document.getElementById("username_chatbot")
    const apiKeyEl = document.getElementById("api_key_chatbot")
    const domain_chatbot =
      (domainEl && domainEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) || ""
    const username_chatbot =
      (userEl && userEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || ""
    const api_key_chatbot =
      (apiKeyEl && apiKeyEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_API_KEY_CHATBOT) || ""
    const response = await fetchWithRetry(CHATBOT_CONFIG.intentUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: question,
        domain_chatbot: domain_chatbot,
        username_chatbot: username_chatbot,
        api_key_chatbot: api_key_chatbot,
      }),
      timeoutMs: 15000,
    })
    const text = await response.text()
    let data = null
    try {
      data = JSON.parse(text)
    } catch (_) {
      data = null
    }

    if (!response.ok || !data || typeof data !== "object") {
      return { action: candidateAction || null, clarification: null }
    }
    if (data.intent === "question") return { action: null, clarification: null }
    if (data.intent === "unclear" || data.needs_clarification === true) {
      const q = typeof data.clarification_question === "string" ? data.clarification_question.trim() : ""
      return {
        action: null,
        clarification: clarificationTemplate(question, q),
      }
    }

    // action intent
    const actionType = data.action_type
    const conf = Number(data.confidence)
    if (
      data.intent === "action" &&
      typeof actionType === "string" &&
      ["project-create", "project-copy", "project-graph", "project-pnl"].includes(actionType) &&
      Number.isFinite(conf) &&
      conf >= 0.45
    ) {
      if (hasHardCopySignal && actionType === "project-create") return { action: "project-copy", clarification: null }
      if (actionType === "project-pnl") return { action: null, clarification: null }
      // Status/date graph questions should be answered directly by /api/chat (project-graph flow),
      // not by opening the manual Project Graphs form.
      if (actionType === "project-graph" && (hasStatusOrCountSignal || hasDateWindowSignal)) {
        return { action: null, clarification: null }
      }
      return { action: actionType, clarification: null }
    }
    // If model said action but confidence is low, ask for quick clarification.
    if (data.intent === "action" && Number.isFinite(conf) && conf < 0.45) {
      return {
        action: null,
        clarification: clarificationTemplate(question, ""),
      }
    }
    return { action: null, clarification: null }
  } catch (_) {
    // If intent endpoint fails, fall back to the local heuristic.
    return { action: candidateAction || null, clarification: null }
  }
}

async function sendMessage(event) {
  if (event) {
    event.preventDefault()
    event.stopPropagation()
  }
  // When a request is in progress, Send button shows red ✕ — clicking it cancels the request
  if (isAnswerInProgress) {
    cancelRequestedByUser = true
    if (currentChatAbortController) currentChatAbortController.abort()
    setSendButtonCancelMode(false)
    return
  }
  const inputEl = document.getElementById("questionInput")
  const containerEl = document.getElementById("messagesContainer")
  if (!inputEl || !containerEl) return
  const raw = (inputEl.value || "").trim()
  const question = raw.slice(0, QUESTION_MAX_LENGTH).trim()
  if (!question) return

  // Handle simple farewell messages locally (no backend call), similar to greeting behavior
  const lowerQ = question.toLowerCase()
  const isSimpleFarewell =
    /^(by|bye|bye bye|good ?bye|goodnight|good night|see you|see ya|cya|talk to you later|ttyl|good evening|good morning)$/i.test(
      lowerQ,
    )
  if (isSimpleFarewell) {
    // Show user's message
    addMessage(question, true)
    // Personalized farewell from Eva
    const name = getChatbotDisplayName()
    const farewellText = name
      ? `Goodbye ${name}! It was great helping you today.`
      : "Goodbye! It was great helping you today."
    addMessage(farewellText, false, false)
    inputEl.value = ""
    updateQuestionCharCount()
    return
  }

  isAnswerInProgress = true

  lastQuestion = question

  if (conversationCount === 0) {
    dismissGreetingAndQuickPrompts()
  }

  addMessage(question, true)
  questionInput.value = ""
  updateQuestionCharCount()

  const intentDecision = await detectAgentUiIntentSmart(question)
  const intentAction = intentDecision && intentDecision.action
  if (intentDecision && intentDecision.clarification) {
    addMessage(intentDecision.clarification, false, false)
    lastUserQuestion = question
    lastBotAnswer = intentDecision.clarification
    isAnswerInProgress = false
    questionInput.disabled = false
    setSendButtonCancelMode(false)
    questionInput.focus()
    if (typeof scrollToBottom === "function") scrollToBottom()
    return
  }
  if (intentAction === "project-create") {
    addMessage("Please fill the Create Project form below. I will create the project for you.", false, false)
    focusOrOpenProjectCtaFromMenu()
    lastUserQuestion = question
    lastBotAnswer = "Opened Create Project form."
    isAnswerInProgress = false
    questionInput.disabled = false
    setSendButtonCancelMode(false)
    questionInput.focus()
    if (typeof scrollToBottom === "function") scrollToBottom()
    return
  }
  if (intentAction === "project-copy") {
    addMessage("Please fill the Copy and Create Project form. I will process it for you.", false, false)
    focusOrOpenCopyProjectFormFromMenu()
    lastUserQuestion = question
    lastBotAnswer = "Opened Copy and Create Project form."
    isAnswerInProgress = false
    questionInput.disabled = false
    setSendButtonCancelMode(false)
    questionInput.focus()
    if (typeof scrollToBottom === "function") scrollToBottom()
    return
  }
  if (intentAction === "project-graph") {
    addMessage(
      "Please choose status and dates in the Project Graphs form. I will fetch the project counts for you.",
      false,
      false,
    )
    focusOrOpenProjectGraphFromMenu()
    lastUserQuestion = question
    lastBotAnswer = "Opened Project Graphs form."
    isAnswerInProgress = false
    questionInput.disabled = false
    setSendButtonCancelMode(false)
    questionInput.focus()
    if (typeof scrollToBottom === "function") scrollToBottom()
    return
  }
  questionInput.disabled = true
  showLoadingIndicator()
  setSendButtonCancelMode(true)

  // Serve from cache if user asked the same question before (no API call)
  const cacheKey = getResponseCacheKey(question)
  const cached = getCachedResponse(cacheKey)
  if (cached) {
    removeLoadingIndicator()
    lastUserQuestion = question
    lastBotAnswer = (cached.answer != null) ? String(cached.answer) : ""
    await yieldToMain()
    try {
      await addStructuredResponse(cached)
    } catch (renderErr) {
      console.error(renderErr)
      addMessage("I couldn't show that reply properly. Please try again—I'm here to help.", false, false)
    }
    if (typeof scrollToBottom === "function") scrollToBottom()
    isAnswerInProgress = false
    questionInput.disabled = false
    setSendButtonCancelMode(false)
    removeLoadingIndicator()
    questionInput.focus()
    return
  }

  currentChatAbortController = new AbortController()
  currentChatTimeoutId = setTimeout(function () {
    currentChatTimeoutId = null
    if (currentChatAbortController) currentChatAbortController.abort()
  }, CHATBOT_CONFIG.fetchTimeoutMs)

  let userCancelled = false

  let answerShownThisRequest = false
  try {
    const domainEl = document.getElementById("domain_chatbot")
    const userEl = document.getElementById("username_chatbot")
    const fullEl = document.getElementById("fullname_chatbot")
    const apiKeyEl = document.getElementById("api_key_chatbot")
    const domain_chatbot = (domainEl && domainEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) || ""
    const username_chatbot = (userEl && userEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || ""
    const fullname_chatbot =
      (fullEl && fullEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USER_FULLNAME_CHATBOT) || ""
    const api_key_chatbot = (apiKeyEl && apiKeyEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_API_KEY_CHATBOT) || ""
    const payload = {
      question,
      top_k: DEFAULT_TOP_K,
      domain_chatbot: domain_chatbot,
      username_chatbot: username_chatbot,
      fullname_chatbot: fullname_chatbot,
      api_key_chatbot: api_key_chatbot,
      chat_mode: "question",
      agent_mode: false,
    }
    // When user asks the exact same question again, don't send previous context (avoids huge payload and backend treating it as follow-up). Fixes UI stuck on repeat "how to reimburse..." etc.
    const isRepeatSameQuestion =
      lastUserQuestion &&
      question.trim().toLowerCase() === lastUserQuestion.trim().toLowerCase()
    if (!isRepeatSameQuestion) {
      if (lastUserQuestion) payload.previous_user_question = lastUserQuestion
      if (lastBotAnswer) {
        // Backend only needs start of previous answer for "method 1" detection; sending full long answer causes huge request and timeouts on repeat
        const maxPrevLen = 1200
        payload.previous_bot_answer = lastBotAnswer.length <= maxPrevLen ? lastBotAnswer : lastBotAnswer.slice(0, maxPrevLen) + "…"
      }
    }
    const response = await fetchWithRetry(CHATBOT_CONFIG.apiUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: currentChatAbortController.signal,
    })
    if (currentChatTimeoutId) {
      clearTimeout(currentChatTimeoutId)
      currentChatTimeoutId = null
    }
    currentChatAbortController = null
    // Remove loading as soon as we have a response so UI never stays stuck (even if body read/parse blocks)
    removeLoadingIndicator()

    // Avoid blocking main thread: read as text (async), yield, then parse on next tick
    const BODY_READ_TIMEOUT_MS = Math.max(95000, CHATBOT_CONFIG.fetchTimeoutMs + 5000)
    let text
    try {
      text = await Promise.race([
        response.text(),
        new Promise(function (_, reject) {
          setTimeout(function () {
            reject(new Error("Response body read timed out. Please try again."))
          }, BODY_READ_TIMEOUT_MS)
        }),
      ])
    } catch (readErr) {
      addMessage((readErr && readErr.message) || "Could not read response. Please try again.", false, false)
      if (typeof scrollToBottom === "function") scrollToBottom()
      return
    }
    await yieldToMain()
    await new Promise(function (r) { return requestAnimationFrame(r) })
    let data
    try {
      data = JSON.parse(text)
    } catch (parseErr) {
      data = {}
      if (!response.ok) {
        const plainText = String(text || "").replace(/<[^>]+>/g, " ").trim()
        const msg = extractBackendErrorMessage(
          plainText || null,
          "Something went wrong on our side. Please try again in a moment—we're here to help.",
        )
        addMessage(msg, false, false)
        if (typeof scrollToBottom === "function") scrollToBottom()
        return
      }
    }
    await yieldToMain()

    if (!response.ok) {
      if (!data || typeof data !== "object") data = {}
      let serverMessage = extractBackendErrorMessage(data, "")
      if (!serverMessage || String(serverMessage).trim() === "") {
        if (response.status === 504) serverMessage = "This question is taking too long. Please try again, or try a shorter or simpler question—I'm here to help."
        else serverMessage = "Something went wrong on our side. Please try again in a moment—we're here to help."
      }
      addMessage(serverMessage, false, false)
      if (typeof scrollToBottom === "function") scrollToBottom()
      if (response.status === 502 || response.status === 503 || response.status === 504) startReconnectionPolling()
      return
    }

    // Handle 200 with invalid/empty body (e.g. proxy returned HTML or backend returned non-JSON)
    if (!data || typeof data !== "object") {
      addMessage("I couldn't get a proper response right now. Please try again in a moment—I'm here to help.", false, false)
      if (typeof scrollToBottom === "function") scrollToBottom()
      return
    }

    // Show all backend answer content: treat as success when success is true OR when answer (or other content) is present
    const hasAnyContent = data.success || (data.answer != null && String(data.answer).trim() !== "") || (data.short || (data.steps && data.steps.length) || data.follow_up)
    if (data.success || hasAnyContent) {
      lastUserQuestion = question
      lastBotAnswer = (data.answer != null) ? String(data.answer) : ""
      setCachedResponse(getResponseCacheKey(question), data)
      await yieldToMain()
      // Yield before heavy render so UI doesn't freeze (avoids stuck page on long answers)
      const ansLen = (data.answer != null) ? String(data.answer).length : 0
      if (ansLen > 1500) {
        await yieldToMain()
        await new Promise(function (r) { return requestAnimationFrame(r) })
      }
      try {
        await addStructuredResponse(data)
        answerShownThisRequest = true
      } catch (renderErr) {
        console.error(renderErr)
        addMessage("I couldn't show that reply properly. Please try again—I'm here to help.", false, false)
        if (typeof scrollToBottom === "function") scrollToBottom()
      }
      saveChatToHistory(question, data.answer || "")
      // Auto-call live Q&A tracker: send only this one question/answer (no history) to avoid duplicates in DB
      if (CHATBOT_CONFIG.liveQaUrl) {
        fetch(CHATBOT_CONFIG.liveQaUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            question,
            answer: data.answer || "",
            is_answered: data.is_answered !== false,
            domain_chatbot: payload.domain_chatbot || "",
            username_chatbot: payload.username_chatbot || "",
      
          }),
        }).catch(function () {})
      }
    } else {
      let msg = extractBackendErrorMessage(
        data,
        "I couldn't put together an answer for that just now. Please try asking in another way or try again in a moment—I'm here to help.",
      )
      addMessage(msg, false, false)
      if (typeof scrollToBottom === "function") scrollToBottom()
    }
  } catch (err) {
    if (cancelRequestedByUser) {
      userCancelled = true
      cancelRequestedByUser = false
    }
    if (currentChatTimeoutId) {
      clearTimeout(currentChatTimeoutId)
      currentChatTimeoutId = null
    }
    currentChatAbortController = null
    removeLoadingIndicator()
    console.error(err)
    if (userCancelled) {
      addMessage("Cancelled. You can ask another question.", false, false)
    } else if (answerShownThisRequest) {
      // Answer was already displayed; don't show generic error (e.g. late throw from follow-up)
      if (typeof scrollToBottom === "function") scrollToBottom()
    } else {
      const msg = (err && err.message) ? String(err.message) : ""
      const errName = (err && err.name) ? String(err.name) : ""
      const isAbort = errName === "AbortError"
      const isSpecificError = isAbort || (
        msg.indexOf("Request timed out") === 0 ||
        msg.indexOf("The server did not respond in time") !== -1 ||
        msg.indexOf("did not respond in time") !== -1 ||
        msg.indexOf("Response body read timed out") !== -1 ||
        msg.indexOf("API error:") === 0 ||
        msg.indexOf("backend") !== -1 ||
        msg.indexOf("timeout") !== -1 ||
        msg.indexOf("timed out") !== -1 ||
        msg.indexOf("Failed to fetch") !== -1 ||
        msg.indexOf("Load failed") !== -1 ||
        msg.indexOf("NetworkError") !== -1
      )
      const message = isAbort
        ? "Request was cancelled or timed out. You can try again."
        : isSpecificError
          ? (msg.indexOf("Failed to fetch") !== -1 || msg.indexOf("Load failed") !== -1 || msg.indexOf("NetworkError") !== -1
              ? "Could not reach the chatbot server. If the server was just restarted, we'll try reconnecting automatically—you can try again in a moment."
              : msg)
          : "I'm sorry, but I'm having trouble reaching the server right now. Please check your internet connection and try again."
      addMessage(message || "Something went wrong. Please try again.", false, false)
      if (isSpecificError) startReconnectionPolling()
    }
    if (typeof scrollToBottom === "function") scrollToBottom()
  } finally {
    currentChatTimeoutId = null
    currentChatAbortController = null
    isAnswerInProgress = false
    questionInput.disabled = false
    setSendButtonCancelMode(false)
    removeLoadingIndicator()
    questionInput.focus()
  }
}

/* ================================================================
   STRUCTURED RESPONSE RENDERING WITH TYPING ANIMATION
   ================================================================ */
async function addStructuredResponse(data) {
  await yieldToMain()
  const typingEnabled = shouldAnimateTyping(data)
  const messageDiv = document.createElement("div")
  messageDiv.className = "message bot-message"
  const body = document.createElement("div")
  body.className = "message-body"

  const contentDiv = document.createElement("div")
  contentDiv.className = "enhanced-reply"
  // Placeholder so the bubble is never empty (avoids stuck empty grey bubble)
  contentDiv.textContent = "Loading answer…"

  body.appendChild(contentDiv)
  messageDiv.appendChild(body)
  messagesContainer.appendChild(messageDiv)
  if (typingEnabled) scrollToBottom()
  await yieldToMain()

  try {
    // Clear placeholder before we fill content
    contentDiv.textContent = ""
    contentDiv.className = "enhanced-reply"

    // Track last answer section so we append video inside it (same card as answer), not as separate block
    let lastAnswerSection = null

  // Summary section with typing
  if (data.short) {
    const summaryBox = document.createElement("div")
    summaryBox.className = "answer-section summary-box"
    const summaryTitle = document.createElement("h3")
    summaryTitle.innerHTML = "&#128203; Summary"
    summaryBox.appendChild(summaryTitle)
    const summaryContent = document.createElement("div")
    summaryContent.className = "typing-content"
    summaryBox.appendChild(summaryContent)
    contentDiv.appendChild(summaryBox)
    if (typingEnabled) {
      scrollToBottom()
      await typeTextInElement(summaryContent, data.short)
    } else {
      await yieldToMain()
      summaryContent.innerHTML = formatMessage(data.short)
    }
    await yieldToMain()
  }

  // Steps section
  const hasSteps = data.steps && Array.isArray(data.steps) && data.steps.length
  if (hasSteps) {
    const stepBox = document.createElement("div")
    stepBox.className = "answer-section steps-box"

    const header = document.createElement("div")
    header.className = "steps-box-header"
    header.style.display = "flex"
    header.style.justifyContent = "space-between"
    header.style.alignItems = "center"
    header.style.marginBottom = "12px"
    header.style.flexWrap = "wrap"
    header.style.gap = "8px"

    const title = document.createElement("h3")
    title.innerHTML = "&#128204; Steps"
    title.style.margin = "0"
    header.appendChild(title)

    const copyBtn = document.createElement("button")
    copyBtn.className = "copy-btn"
    copyBtn.textContent = "Copy steps"
    copyBtn.setAttribute("type", "button")
    copyBtn.onclick = () => {
      const stepText = data.steps.join("\n")
      navigator.clipboard.writeText(stepText)
      copyBtn.textContent = "Copied!"
      setTimeout(() => (copyBtn.textContent = "Copy steps"), 1500)
    }
    header.appendChild(copyBtn)
    stepBox.appendChild(header)

    const ol = document.createElement("ol")
    ol.className = "steps-list typing-content"
    ol.style.marginTop = "0"
    stepBox.appendChild(ol)
    contentDiv.appendChild(stepBox)
    lastAnswerSection = stepBox
    if (typingEnabled) scrollToBottom()
    
    // Type each step
    for (let i = 0; i < data.steps.length; i++) {
      const li = document.createElement("li")
      li.className = "typing-step"
      ol.appendChild(li)
      if (typingEnabled) {
        scrollToBottom()
        await typeTextInElement(li, data.steps[i])
      } else {
        if (i % 2 === 0) await yieldToMain()
        li.innerHTML = formatMessage(data.steps[i])
      }
      if (!typingEnabled && i % 3 === 2) await yieldToMain()
    }
    await yieldToMain()
  }

  // Main answer: always use formatMessage (lightweight) so main thread never blocks – formatAnswer() caused "Page Unresponsive" for e.g. "lead duplicate rule".
  const answerText = data.answer != null ? String(data.answer).trim() : ""
  if (answerText) {
    await yieldToMain()
    const ansBox = document.createElement("div")
    ansBox.className = "answer-section answer-box"
    const ansContent = document.createElement("div")
    ansContent.className = "message-content answer-formatted typing-content"
    ansBox.appendChild(ansContent)
    contentDiv.appendChild(ansBox)
    lastAnswerSection = ansBox
    scrollToBottom()
    await yieldToMain()
    await new Promise(function (r) { return requestAnimationFrame(r) })
    let formatted
    try {
      // Cap length so even formatMessage can't block on huge input
      const safeText = answerText.length > 12000 ? answerText.slice(0, 12000) + "\n\n… (Answer shortened for display.)" : answerText
      formatted = formatMessage(safeText)
    } catch (fmtErr) {
      console.warn("formatMessage fallback:", fmtErr)
      formatted = (answerText || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, "<br>")
    }
    ansContent.innerHTML = formatted
    await yieldToMain()
    scrollToBottom()
  }

  // Clarification: when backend is not confident or question is incomplete, show "Do you mean?" and clickable options (don't guess — avoid wrong results)
  const needsClarification = data.needs_clarification === true
  const clarificationOptions = Array.isArray(data.clarification_options) ? data.clarification_options : []
  if (needsClarification && clarificationOptions.length > 0) {
    await yieldToMain()
    const clarBox = document.createElement("div")
    clarBox.className = "answer-section clarification-box"
    const clarTitle = document.createElement("p")
    clarTitle.className = "clarification-prompt"
    clarTitle.style.marginTop = "10px"
    clarTitle.style.marginBottom = "10px"
    clarTitle.style.fontWeight = "600"
    clarTitle.textContent = "Choose one, reply yes/ok/ha, or rephrase your question:"
    clarBox.appendChild(clarTitle)
    const optsWrap = document.createElement("div")
    optsWrap.className = "clarification-options"
    optsWrap.style.display = "flex"
    optsWrap.style.flexWrap = "wrap"
    optsWrap.style.gap = "8px"
    optsWrap.style.marginTop = "8px"
    for (let i = 0; i < clarificationOptions.length; i++) {
      const optText = String(clarificationOptions[i] || "").trim()
      if (!optText) continue
      const btn = document.createElement("button")
      btn.type = "button"
      btn.className = "clarification-option-btn"
      btn.textContent = optText
      btn.style.cssText = "padding: 8px 12px; border-radius: 8px; border: 1px solid #ccc; background: #f5f5f5; cursor: pointer; font-size: 0.95em; text-align: left; max-width: 100%;"
      btn.addEventListener("click", function () {
        if (questionInput && chatForm) {
          questionInput.value = optText
          questionInput.focus()
          chatForm.dispatchEvent(new Event("submit"))
        }
      })
      optsWrap.appendChild(btn)
    }
    clarBox.appendChild(optsWrap)
    contentDiv.appendChild(clarBox)
    await yieldToMain()
    scrollToBottom()
  }

  // Follow-up tip with typing
  if (data.follow_up) {
    const followBox = document.createElement("div")
    followBox.className = "answer-section followup-box"
    const followTitle = document.createElement("h3")
    followTitle.innerHTML = "&#10024; Tip"
    followBox.appendChild(followTitle)
    const followContent = document.createElement("div")
    followContent.className = "typing-content"
    followBox.appendChild(followContent)
    contentDiv.appendChild(followBox)
    if (typingEnabled) {
      scrollToBottom()
      await typeTextInElement(followContent, data.follow_up)
    } else {
      await yieldToMain()
      followContent.innerHTML = formatMessage(data.follow_up)
    }
    await yieldToMain()
  }

  // Single related video link: dedupe by URL so we never show the same video multiple times
  const rawRelated = data.related_videos && Array.isArray(data.related_videos) ? data.related_videos : (data.related_video_link ? [{ title: "Watch related video", url: data.related_video_link }] : [])
  const seenVideoIds = new Set()
  const relatedList = rawRelated.filter(function (video) {
    const url = (video.url || video.link) ? String(video.url || video.link).trim() : ""
    if (!url) return false
    const id = url.replace(/^https?:\/\/(?:www\.)?(?:youtu\.be\/|youtube\.com\/.*[?&]v=)([a-zA-Z0-9_-]{11}).*/, "$1").toLowerCase() || url
    if (seenVideoIds.has(id)) return false
    seenVideoIds.add(id)
    return true
  })
  const appendTo = lastAnswerSection || contentDiv
  // Show at most one video link per response (only when the bot gave a real answer)
  if (relatedList.length > 0 && !answerIndicatesNoMatch(data.answer)) {
    const video = relatedList[0]
    const url = (video.url || video.link) ? String(video.url || video.link).trim() : ""
    if (url) {
      let title = (video.title && String(video.title).trim()) ? String(video.title).trim() : "Watch related video"
      if (title.startsWith("Video: ")) title = title.slice(7).trim() || title
      const wrap = document.createElement("p")
      wrap.className = "answer-plain answer-video-at-end"
      wrap.appendChild(document.createTextNode("For more details watch this video: "))
      const link = document.createElement("a")
      link.href = url
      link.target = "_blank"
      link.rel = "noopener noreferrer"
      link.className = "answer-video-link"
      link.textContent = title
      link.setAttribute("aria-label", "Open video: " + link.textContent)
      wrap.appendChild(link)
      appendTo.appendChild(wrap)
    }
  }

  const followUps = data.suggested_follow_ups && Array.isArray(data.suggested_follow_ups) ? data.suggested_follow_ups : []
  if (followUps.length > 0) {
    const followUpBlock = document.createElement("div")
    followUpBlock.className = "answer-section suggested-follow-ups"
    const followUpLabel = document.createElement("div")
    followUpLabel.className = "suggested-follow-ups-label"
    followUpLabel.textContent = "Related questions"
    followUpBlock.appendChild(followUpLabel)
    const chipWrap = document.createElement("div")
    chipWrap.className = "suggested-follow-ups-chips"
    followUps.forEach(function (q) {
      const chip = document.createElement("button")
      chip.type = "button"
      chip.className = "suggested-follow-up-chip"
      chip.textContent = q
      chip.setAttribute("aria-label", "Ask: " + q)
      chip.onclick = function () {
        if (questionInput) {
          questionInput.value = q
          updateQuestionCharCount()
          // Validated follow-ups are standalone doc questions — prior turn context causes false refusals.
          lastUserQuestion = ""
          lastBotAnswer = ""
          chatForm.dispatchEvent(new Event("submit"))
        }
      }
      chipWrap.appendChild(chip)
    })
    followUpBlock.appendChild(chipWrap)
    contentDiv.appendChild(followUpBlock)
  }

  // Fallback when response has no structured content: show any message from backend (detail, message, error) with proper format
  const hasContent = data.short || hasSteps || (data.answer != null && String(data.answer).trim() !== "") || data.follow_up || data.related_video_link || (data.related_videos && data.related_videos.length > 0) || (data.suggested_follow_ups && data.suggested_follow_ups.length > 0)
  if (!hasContent) {
    const fallbackBox = document.createElement("div")
    fallbackBox.className = "answer-section answer-box"
    const fallbackContent = document.createElement("div")
    fallbackContent.className = "typing-content"
    const backendMessage = (data.detail != null && String(data.detail).trim()) ? String(data.detail).trim()
      : (data.message != null && String(data.message).trim()) ? String(data.message).trim()
      : (data.error != null && String(data.error).trim()) ? String(data.error).trim()
      : ""
    fallbackContent.innerHTML = backendMessage ? formatMessage(backendMessage) : "I wasn't able to generate a reply for that. Please try rephrasing or ask again in a moment—I'm here to help."
    fallbackBox.appendChild(fallbackContent)
    contentDiv.appendChild(fallbackBox)
  }

  // Optional Create PO CTA + form for PO-related answers (kept in separate module to avoid impacting core chatbot)
  try {
    const target = lastAnswerSection || contentDiv
    // Optional project count chart under count answer (e.g. "how many active project")
    const projectCountPayload = data.project_counts && typeof data.project_counts === "object"
      ? data.project_counts
      : null
    const projectCountItems = (projectCountPayload && Array.isArray(projectCountPayload.items))
      ? projectCountPayload.items
      : []
    const projectCountSeries = (projectCountPayload && Array.isArray(projectCountPayload.series))
      ? projectCountPayload.series
      : []
    const projectCountKind = String((projectCountPayload && projectCountPayload.kind) || "").trim().toLowerCase()
    const isMonthlyGraphKind =
      projectCountKind === "project_monthly_counts" || projectCountKind === "project_monthly_stacked_counts"
    const chartStyle = String((projectCountPayload && projectCountPayload.chart_style) || "").trim().toLowerCase()
    const singleStatusGraph = Boolean(
      projectCountItems.length === 1 &&
      projectCountPayload &&
      projectCountPayload.show_chart &&
      projectCountPayload.status &&
      (projectCountPayload.count != null || projectCountPayload.total_projects != null)
    )
    const shouldRenderProjectChart = Boolean(
      projectCountPayload &&
      (
        isMonthlyGraphKind ||
        projectCountPayload.show_chart ||
        chartStyle === "pie_focus" ||
        (chartStyle === "distribution" && projectCountItems.length >= 2) ||
        projectCountItems.length >= 2 ||
        projectCountSeries.length >= 2 ||
        singleStatusGraph
      )
    )
    if (
      shouldRenderProjectChart &&
      window.ChatbotProject &&
      typeof window.ChatbotProject.renderProjectCountsChart === "function"
    ) {
      window.ChatbotProject.renderProjectCountsChart(target, projectCountPayload)
    }

    // Optional PO list table (render separately from project records)
    const poList = data.po_list && typeof data.po_list === "object"
      ? data.po_list
      : null
    if (
      poList &&
      Array.isArray(poList.poDetails) &&
      window.ChatbotPO &&
      typeof window.ChatbotPO.renderPoListTable === "function"
    ) {
      window.ChatbotPO.renderPoListTable(target, poList)
    }

    // Optional project P&L table
    const projectPnl = data.project_pnl && typeof data.project_pnl === "object"
      ? data.project_pnl
      : null
    if (
      projectPnl &&
      Array.isArray(projectPnl.rows) &&
      window.ChatbotProject &&
      typeof window.ChatbotProject.renderProjectPnlTable === "function"
    ) {
      window.ChatbotProject.renderProjectPnlTable(target, projectPnl)
    }

    const itemCatalogPayload =
      data.item_catalog_projects && typeof data.item_catalog_projects === "object"
        ? data.item_catalog_projects
        : null
    if (
      itemCatalogPayload &&
      Array.isArray(itemCatalogPayload.rows) &&
      window.ChatbotItemCatalog &&
      typeof window.ChatbotItemCatalog.renderItemCatalogTable === "function"
    ) {
      window.ChatbotItemCatalog.renderItemCatalogTable(target, itemCatalogPayload)
    }

    const timesheetList =
      data.timesheet_list && typeof data.timesheet_list === "object"
        ? data.timesheet_list
        : null
    const timesheetRows = timesheetList
      ? (Array.isArray(timesheetList.rows_all) ? timesheetList.rows_all
        : Array.isArray(timesheetList.rows) ? timesheetList.rows
        : null)
      : null
    function renderTimesheetIfPossible() {
      if (
        timesheetList &&
        Array.isArray(timesheetRows) &&
        window.ChatbotTimesheet &&
        typeof window.ChatbotTimesheet.renderTimesheetTable === "function"
      ) {
        window.ChatbotTimesheet.renderTimesheetTable(target, timesheetList)
        return true
      }
      return false
    }
    if (timesheetList && Array.isArray(timesheetRows) && !renderTimesheetIfPossible()) {
      var tsBase =
        (typeof window.QUOTEPLAN_CHATBOT_PUBLIC_URL === "string" && window.QUOTEPLAN_CHATBOT_PUBLIC_URL.trim()) ||
        (window.CHATBOT_ENV && window.CHATBOT_ENV.chatbot_public_url) ||
        (window.location && window.location.origin) ||
        "https://quoteplan.ai"
      var tsSrc = String(tsBase).replace(/\/$/, "") + "/chatbot-timesheet.js?v=2"
      var existing = document.querySelector('script[src*="chatbot-timesheet.js"]')
      if (!existing) {
        var tsScript = document.createElement("script")
        tsScript.src = tsSrc
        tsScript.onload = function () { renderTimesheetIfPossible() }
        document.head.appendChild(tsScript)
      } else if (!window.ChatbotTimesheet) {
        existing.addEventListener("load", function () { renderTimesheetIfPossible() })
      }
    }

    // Optional project list table (date filtered records)
    const projectList = data.project_list && typeof data.project_list === "object"
      ? data.project_list
      : null
    if (
      !poList &&
      !projectPnl &&
      !itemCatalogPayload &&
      projectList &&
      Array.isArray(projectList.projectDetails) &&
      window.ChatbotProject &&
      typeof window.ChatbotProject.renderProjectListTable === "function"
    ) {
      window.ChatbotProject.renderProjectListTable(target, projectList)
    }

    if (window.ChatbotPO && typeof window.ChatbotPO.maybeAttachCreatePoCta === "function") {
      window.ChatbotPO.maybeAttachCreatePoCta(target, data)
    }
    // Optional Create Project CTA + form for project-related answers (separate module)
    if (window.ChatbotProject && typeof window.ChatbotProject.maybeAttachCreateProjectCta === "function") {
      window.ChatbotProject.maybeAttachCreateProjectCta(target, data)
    }
  } catch (e) {
    console.error("Chatbot CTA integration error:", e)
  }

  // Final scroll
  if (typingEnabled) scrollToBottom()
  if (!typingEnabled) incrementUnreadCount()

  } catch (renderErr) {
    console.error("addStructuredResponse error:", renderErr)
    contentDiv.textContent = ""
    contentDiv.innerHTML = "<p class=\"answer-plain\">I couldn't display that reply properly. The answer may be too long or the format wasn't recognized. Please try again or ask in a shorter way.</p>"
    if (typeof scrollToBottom === "function") scrollToBottom()
  } finally {
    scheduleSaveChatHistory()
  }
}

/* ================================================================
   DRAGGABLE CHAT WIDGET
   ================================================================ */
(function enableDraggableChatWidget() {
  const chatHeader = chatWidget && chatWidget.querySelector('.chat-header');
  if (!chatWidget || !chatHeader) return;

  let isDragging = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let startLeft = 0;
  let startTop = 0;

  function onMouseDown(e) {
    if (chatWidget.classList.contains("chat-widget-fullscreen")) return
    if (e.button !== 0) return; // only left click
    isDragging = true;
    chatWidget.style.transition = 'none';
    dragStartX = e.clientX;
    dragStartY = e.clientY;
    // calculate initial widget position
    const rect = chatWidget.getBoundingClientRect();
    startLeft = rect.left;
    startTop = rect.top;
    document.body.style.userSelect = 'none';
    chatWidget.style.cursor = 'grabbing';
    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
  }
  function onMouseMove(e) {
    if (!isDragging) return;
    let deltaX = e.clientX - dragStartX;
    let deltaY = e.clientY - dragStartY;
    let newLeft = startLeft + deltaX;
    let newTop = startTop + deltaY;
    // Clamp position to viewport
    const w = chatWidget.offsetWidth;
    const h = chatWidget.offsetHeight;
    const minLeft = 0, minTop = 0;
    const maxLeft = window.innerWidth - w;
    const maxTop = window.innerHeight - h;
    newLeft = Math.max(minLeft, Math.min(newLeft, maxLeft));
    newTop = Math.max(minTop, Math.min(newTop, maxTop));
    chatWidget.style.left = newLeft + 'px';
    chatWidget.style.top = newTop + 'px';
    chatWidget.style.right = 'auto';
    chatWidget.style.bottom = 'auto';
  }
  function onMouseUp() {
    isDragging = false;
    chatWidget.style.transition = '';
    chatWidget.style.cursor = '';
    document.body.style.userSelect = '';
    window.removeEventListener('mousemove', onMouseMove);
    window.removeEventListener('mouseup', onMouseUp);
  }
  chatHeader.addEventListener('mousedown', onMouseDown);

  // Touch support
  chatHeader.addEventListener('touchstart', function(e) {
    if (chatWidget.classList.contains("chat-widget-fullscreen")) return
    if (e.touches.length !== 1) return;
    isDragging = true;
    chatWidget.style.transition = 'none';
    dragStartX = e.touches[0].clientX;
    dragStartY = e.touches[0].clientY;
    const rect = chatWidget.getBoundingClientRect();
    startLeft = rect.left;
    startTop = rect.top;
    chatWidget.style.cursor = 'grabbing';
    window.addEventListener('touchmove', onTouchMove, {passive: false});
    window.addEventListener('touchend', onTouchEnd);
  });
  function onTouchMove(e) {
    if (!isDragging || e.touches.length !== 1) return;
    e.preventDefault(); // prevent scroll
    let deltaX = e.touches[0].clientX - dragStartX;
    let deltaY = e.touches[0].clientY - dragStartY;
    let newLeft = startLeft + deltaX;
    let newTop = startTop + deltaY;
    const w = chatWidget.offsetWidth;
    const h = chatWidget.offsetHeight;
    newLeft = Math.max(0, Math.min(newLeft, window.innerWidth-w));
    newTop = Math.max(0, Math.min(newTop, window.innerHeight-h));
    chatWidget.style.left = newLeft + 'px';
    chatWidget.style.top = newTop + 'px';
    chatWidget.style.right = 'auto';
    chatWidget.style.bottom = 'auto';
  }
  function onTouchEnd() {
    isDragging = false;
    chatWidget.style.transition = '';
    chatWidget.style.cursor = '';
    window.removeEventListener('touchmove', onTouchMove);
    window.removeEventListener('touchend', onTouchEnd);
  }
})();

/* ================================================================
   EVENT LISTENERS
   ================================================================ */
if (chatForm) {
  chatForm.addEventListener("submit", function (e) {
    e.preventDefault()
    e.stopPropagation()
    sendMessage(e)
  })
}
if (messagesContainer) {
  messagesContainer.addEventListener("click", function (e) {
    const btn = e.target.closest(".quick-prompt-btn")
    if (!btn) return
    handleQuickPromptClick(btn)
  })
}
var questionInputEl = document.getElementById("questionInput")
if (questionInputEl) {
  questionInputEl.addEventListener("keypress", function (e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault()
      sendMessage()
    }
  })
  questionInputEl.addEventListener("input", updateQuestionCharCount)
}
window.sendMessage = sendMessage

/* Auto-focus on load; set greeting from username; clear any stuck loading state (e.g. from bfcache or previous crash) */
window.addEventListener("load", () => {
  resetChatbotRequestState()
  var stale = document.getElementById("loading-indicator")
  if (stale) stale.remove()
  // On hard refresh / reload, start with a clean chat (clear messages + Recent chats).
  if (isBrowserReload()) {
    clearChatHistoryStorage()
    chatHistoryState = null
    // Also force non-fullscreen UI first (avoid reopening ChatGPT fullscreen on restart).
    try {
      localStorage.setItem(FULLSCREEN_PREF_KEY, "0")
    } catch (_) {}
    try {
      if (chatWidget) chatWidget.classList.remove("chat-widget-fullscreen")
      document.body.classList.remove("quoteplan-chat-fullscreen-open")
    } catch (_) {}
  }
  tryRestoreChatHistory()
  updateGreetingWithUsername()
  if (questionInput) {
    updateQuestionCharCount()
    questionInput.focus()
    scrollToBottom()
  }
  setTimeout(function () {
    scrollToBottom()
  }, 200)
})

/* When user refreshes or returns to the page (including bfcache), force-clear loading so page never stays stuck */
window.addEventListener("pageshow", function (event) {
  if (event.persisted) resetChatbotRequestState()
  var stale = document.getElementById("loading-indicator")
  if (stale) stale.remove()
})

/* When leaving or refreshing: abort in-flight request and clear loading so next load is clean */
window.addEventListener("pagehide", function () { resetChatbotRequestState() })
window.addEventListener("beforeunload", function () { resetChatbotRequestState() })

/* Update greeting when username field changes */
const usernameChatbotEl = document.getElementById("username_chatbot")
if (usernameChatbotEl) {
  usernameChatbotEl.addEventListener("input", updateGreetingWithUsername)
  usernameChatbotEl.addEventListener("change", updateGreetingWithUsername)
}
const fullnameChatbotEl = document.getElementById("fullname_chatbot")
if (fullnameChatbotEl) {
  fullnameChatbotEl.addEventListener("input", updateGreetingWithUsername)
  fullnameChatbotEl.addEventListener("change", updateGreetingWithUsername)
}
