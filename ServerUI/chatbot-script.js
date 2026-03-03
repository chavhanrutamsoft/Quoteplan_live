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

/** Max characters allowed for the question input (must match input maxlength). */
const QUESTION_MAX_LENGTH = 100

let conversationCount = 0
let unreadCount = 0
let isAnswerInProgress = false

const DEFAULT_TOP_K = 15
const SESSION_STORAGE_KEY = "quoteplan_session_id"

// Set window.QUOTEPLAN_CHATBOT_API_URL, HEALTH_URL, FEEDBACK_URL before script load (e.g. /api, /health, /api/feedback).
// No proxy: direct same-origin API.
const CHATBOT_CONFIG = (function () {
  var loc = typeof window !== "undefined" && window.location
  var origin = loc && loc.origin ? loc.origin : ""
  return {
    apiUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_API_URL)
      ? window.QUOTEPLAN_CHATBOT_API_URL
      : (origin + "/api/chat"),
    healthUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_HEALTH_URL)
      ? window.QUOTEPLAN_CHATBOT_HEALTH_URL
      : (origin + "/api/health"),
    fetchTimeoutMs: 180000,
    feedbackUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_FEEDBACK_URL)
      ? window.QUOTEPLAN_CHATBOT_FEEDBACK_URL
      : (origin + "/api/feedback"),
    liveQaUrl: (typeof window !== "undefined" && window.QUOTEPLAN_CHATBOT_LIVE_QA_URL)
      ? window.QUOTEPLAN_CHATBOT_LIVE_QA_URL
      : (origin + "/api/live_qa")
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

function getSessionId() {
  try {
    const existing = localStorage.getItem(SESSION_STORAGE_KEY)
    if (existing) return existing
    const generated = `web_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
    localStorage.setItem(SESSION_STORAGE_KEY, generated)
    return generated
  } catch (err) {
    return `web_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
  }
}

/** Get display name for greeting (from #username_chatbot or window). Returns "" if empty or placeholder. */
function getChatbotDisplayName() {
  const el = document.getElementById("username_chatbot")
  const val = (el && el.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || ""
  const name = String(val).trim()
  if (!name || /^(username_chatbot|guest-user|guest)$/i.test(name)) return ""
  return name
}

/** Greeting title and subtitle based on current username (e.g. "Hi Pramod! I'm Eva AI"). */
function getGreetingLines() {
  const name = getChatbotDisplayName()
  const title = name ? "Hi " + name + "! I'm Eva AI" : "Hi! I'm Eva AI"
  const subtitle = "Ask me anything about QuotePlan and I'll help you."
  return { title, subtitle }
}

/** Update the on-screen greeting message and header with current username. */
function updateGreetingWithUsername() {
  const name = getChatbotDisplayName()
  const lines = getGreetingLines()
  const greetingEl = document.getElementById("greetingMessage")
  if (greetingEl) {
    const h2 = greetingEl.querySelector("h2")
    const p = greetingEl.querySelector("p")
    if (h2) h2.textContent = lines.title
    if (p) p.textContent = lines.subtitle
  }
  const headerNameEl = document.getElementById("chatHeaderUserName")
  if (headerNameEl) headerNameEl.textContent = name ? name + " · " : ""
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
  questionInput.focus()
  // Auto-scroll to bottom when chat opens (and again after layout)
  scrollToBottom()
  setTimeout(() => scrollToBottom(), 100)
  setTimeout(() => scrollToBottom(), 350)
}

function closeChat() {
  // Minimize: slide widget to the right (off-screen), show floating button
  chatWidget.classList.remove("visible")
  chatToggleBtn.style.display = "flex"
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
  var domain_chatbot = (domainEl && domainEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) || "domain_chatbot"
  var username_chatbot = (userEl && userEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || "username_chatbot"
  return { domain_chatbot: domain_chatbot || "domain_chatbot", username_chatbot: username_chatbot || "username_chatbot" }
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
  
  // Restore greeting if it doesn't exist (use current username)
  if (!messagesContainer.querySelector(".message-greeting")) {
    const lines = getGreetingLines()
    const greetingDiv = document.createElement("div")
    greetingDiv.className = "message-greeting"
    greetingDiv.id = "greetingMessage"
    const greetingIcon = document.createElement("div")
    greetingIcon.className = "greeting-icon"
    greetingIcon.id = "greetingGif"
    const greetingImg = document.createElement("img")
    greetingImg.src = "https://www.bacancytechnology.com/blog/wp-content/uploads/2019/08/ezgif.com-optimize-5.gif"
    greetingImg.alt = "Welcome"
    greetingImg.className = "greeting-gif"
    greetingIcon.appendChild(greetingImg)
    greetingDiv.appendChild(greetingIcon)
    const greetingTitle = document.createElement("h2")
    greetingTitle.textContent = lines.title
    greetingDiv.appendChild(greetingTitle)
    const greetingText = document.createElement("p")
    greetingText.textContent = lines.subtitle
    greetingDiv.appendChild(greetingText)
    messagesContainer.appendChild(greetingDiv)
  }
  
  // Clear input
  questionInput.value = ""
  updateQuestionCharCount()

  // Scroll to top
  chatMessagesWrapper.scrollTo({
    top: 0,
    behavior: 'smooth'
  })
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

chatToggleBtn.addEventListener("click", function () {
  hideFeedbackScreen()
  openChat()
})
if (chatMinimizeBtn) chatMinimizeBtn.addEventListener("click", function () {
  closeChat()
})
if (chatCloseBtn) chatCloseBtn.addEventListener("click", showFeedbackScreen)
if (clearAndCloseBtn) clearAndCloseBtn.addEventListener("click", clearChatAndClose)
if (keepAndCloseBtn) keepAndCloseBtn.addEventListener("click", keepChatAndClose)
if (cancelCloseBtn) cancelCloseBtn.addEventListener("click", hideCloseChatModal)
if (feedbackSubmitBtn) feedbackSubmitBtn.addEventListener("click", onFeedbackSubmit)
if (feedbackSkipBtn) feedbackSkipBtn.addEventListener("click", onFeedbackSkip)
setupFeedbackStars()

// Close modal when clicking outside (but keep it inside chatbot)
if (closeChatModal) closeChatModal.addEventListener("click", function (e) {
  if (e.target === closeChatModal) hideCloseChatModal()
})

// Close feedback screen or modal with Escape key
document.addEventListener("keydown", function (e) {
  if (e.key !== "Escape") return
  if (feedbackScreen && !feedbackScreen.hasAttribute("hidden")) {
    hideFeedbackScreen()
    return
  }
  if (closeChatModal && closeChatModal.classList.contains("show")) hideCloseChatModal()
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
 * - Paragraph spacing, links, clean layout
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
      if (lastWasStep && nextIsList) { i++; continue }
      fragments.push("\n\n")
      i++
      continue
    }
    // Main heading (## …)
    if (/^##\s+.+/.test(trimmed)) {
      fragments.push('<p class="answer-intro">' + trimmed.replace(/^##\s+/, "") + "</p>")
      lastWasHeading = true
      i++
      continue
    }
    // Subheading (### …)
    if (/^###\s+.+/.test(trimmed)) {
      fragments.push('<p class="answer-subhead">' + trimmed.replace(/^###\s+/, "") + "</p>")
      lastWasHeading = true
      i++
      continue
    }
    // Section heading: short line ending with ":" (e.g. "Steps to create BOM...", "Result and Notes:")
    if (trimmed.length < 120 && trimmed.endsWith(":") && !/^\d+\.?\s/.test(trimmed) && !/^[-•]\s/.test(trimmed)) {
      fragments.push('<p class="answer-subhead answer-section-head">' + trimmed + "</p>")
      lastWasHeading = true
      i++
      continue
    }
    lastWasHeading = false
    lastWasStep = false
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
      }
      continue
    }

    // Plain paragraph line (keep newline for later \n -> <br>)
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
  // Line breaks (double \n → paragraph break for spacing)
  full = full.replace(/\n\n+/g, "<br><br>").replace(/\n/g, "<br>")
  // Remove double br between step and list/indent (no extra gap after answer-step)
  full = full.replace(/<\/p><br><br><ul class="answer-list"/g, '</p><ul class="answer-list"')
  full = full.replace(/<\/p><br><br><div class="answer-indent"/g, '</p><div class="answer-indent"')
  full = full.replace(/<\/p><br><br><p class="answer-step"/g, '</p><p class="answer-step"')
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
}

/* ================================================================
   LOADING INDICATOR & STUCK-STATE RECOVERY
   ================================================================ */
let loadingLongWaitTimeoutId = null
/** Safety timer: force-remove loading if fetch never resolves (so refresh always recovers). */
let loadingSafetyTimerId = null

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

  const loadingDiv = document.createElement("div")
  loadingDiv.className = "loading"
  loadingDiv.innerHTML = '<div class="loading-dot"></div><div class="loading-dot"></div><div class="loading-dot"></div>'
  body.appendChild(loadingDiv)

  const loadingMessage = document.createElement("div")
  loadingMessage.className = "loading-message"
  loadingMessage.id = "loading-message"
  loadingMessage.style.cssText = "font-size:11px;color:#666;margin-top:6px;"
  loadingMessage.textContent = "Eva is typing…"
  body.appendChild(loadingMessage)

  messageDiv.appendChild(body)
  if (messagesContainer) messagesContainer.appendChild(messageDiv)
  scrollToBottom()

  loadingLongWaitTimeoutId = setTimeout(() => {
    loadingLongWaitTimeoutId = null
    const el = document.getElementById("loading-message")
    if (el && document.getElementById("loading-indicator")) el.textContent = "Still thinking… Complex questions can take up to 1 minute. Tap the ✕ button to stop."
  }, 6000)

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
        if (messagesContainer && isChatOpen && isChatOpen()) {
          addMessage("Back online. You can send a message now.", false, false)
          if (typeof scrollToBottom === "function") scrollToBottom()
        }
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

  // Animate greeting GIF to corner on first message
  if (conversationCount === 0) {
    const greeting = messagesContainer.querySelector(".message-greeting")
    if (greeting) {
      greeting.classList.add("animating")
      // Remove greeting after animation completes
      setTimeout(() => {
        const prompts = messagesContainer.querySelector(".quick-prompts")
        if (greeting) greeting.remove()
        if (prompts) prompts.remove()
      }, 800)
    }
  }

  addMessage(question, true)
  questionInput.value = ""
  updateQuestionCharCount()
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
    const domain_chatbot = (domainEl && domainEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_DOMAIN_CHATBOT) || ""
    const username_chatbot = (userEl && userEl.value) || (typeof window !== "undefined" && window.QUOTEPLAN_USERNAME_CHATBOT) || ""
    const payload = {
      question,
      top_k: DEFAULT_TOP_K,
      domain_chatbot: domain_chatbot || "domain_chatbot",
      username_chatbot: username_chatbot || "username_chatbot",
    }
    // When user asks the exact same question again, don't send previous context (avoids huge payload and backend treating it as follow-up). Fixes UI stuck on repeat "how to reimburse..." etc.
    const isRepeatSameQuestion = lastUserQuestion && question.trim().toLowerCase() === lastUserQuestion.trim().toLowerCase()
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
        addMessage("Something went wrong on our side. Please try again in a moment—we're here to help.", false, false)
        if (typeof scrollToBottom === "function") scrollToBottom()
        return
      }
    }
    await yieldToMain()

    if (!response.ok) {
      if (!data || typeof data !== "object") data = {}
      let serverMessage = data.error || data.detail || data.details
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
            domain_chatbot: payload.domain_chatbot || "domain_chatbot",
            username_chatbot: payload.username_chatbot || "username_chatbot",
      
          }),
        }).catch(function () {})
      }
    } else {
      let msg = data.error || data.answer || data.details
      if (msg == null && data.detail != null) msg = Array.isArray(data.detail) ? (data.detail[0] && data.detail[0].msg) || String(data.detail[0]) : data.detail
      if (msg == null || String(msg).trim() === "") msg = "I couldn't put together an answer for that just now. Please try asking in another way or try again in a moment—I'm here to help."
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
    clarTitle.textContent = "Choose one or rephrase your question:"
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

  // All related video links inside same answer section (ansBox/stepBox), not below as separate block; title as clickable link
  const relatedList = data.related_videos && Array.isArray(data.related_videos) ? data.related_videos : (data.related_video_link ? [{ title: "Watch related video", url: data.related_video_link }] : [])
  const appendTo = lastAnswerSection || contentDiv
  relatedList.forEach(function (video) {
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
  })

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

  // Final scroll
  if (typingEnabled) scrollToBottom()
  if (!typingEnabled) incrementUnreadCount()

  } catch (renderErr) {
    console.error("addStructuredResponse error:", renderErr)
    contentDiv.textContent = ""
    contentDiv.innerHTML = "<p class=\"answer-plain\">I couldn't display that reply properly. The answer may be too long or the format wasn't recognized. Please try again or ask in a shorter way.</p>"
    if (typeof scrollToBottom === "function") scrollToBottom()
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
  updateGreetingWithUsername()
  if (questionInput) {
    updateQuestionCharCount()
    questionInput.focus()
    scrollToBottom()
  }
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
