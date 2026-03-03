/* ================================================================
   QUOTEPLAN AI ASSISTANT - MODERN UI JAVASCRIPT
   Updated to use PHP proxy endpoint
   ================================================================ */

/* Global Elements */
const messagesContainer = document.getElementById("messagesContainer")
const questionInput = document.getElementById("questionInput")
const chatForm = document.getElementById("chatForm")
const sendBtn = document.getElementById("sendBtn")
const chatToggleBtn = document.getElementById("chatToggleBtn")
const chatWidget = document.getElementById("chatWidget")
const chatCloseBtn = document.getElementById("chatCloseBtn")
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
const QUESTION_MAX_LENGTH = 2000

let conversationCount = 0
let unreadCount = 0
let isAnswerInProgress = false

const DEFAULT_TOP_K = 15
const SESSION_STORAGE_KEY = "quoteplan_session_id"

// Live server: set window.QUOTEPLAN_CHATBOT_API_URL before script loads (e.g. "/api/chat" when served by FastAPI)
// so the proxy is called on the correct path from any page.
const CHATBOT_CONFIG = {
  apiUrl: typeof window !== "undefined" && window.CHATBOT_API_URL
    ? window.CHATBOT_API_URL
    : "/api/chat",
  fetchTimeoutMs: 120000,
  feedbackUrl: typeof window !== "undefined" && window.location && window.location.origin ? window.location.origin + "/api/feedback" : "/api/feedback"
}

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
  closeChatModal.classList.add("show")
}

function hideCloseChatModal() {
  closeChatModal.classList.remove("show")
}

/* ---------- Feedback screen (before close) ---------- */
let selectedFeedbackStars = 0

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
  const stars = feedbackStars.querySelectorAll(".feedback-star")
  stars.forEach((btn) => {
    const value = parseInt(btn.getAttribute("data-star"), 10)
    btn.classList.toggle("filled", value <= selectedFeedbackStars)
    btn.classList.toggle("active", value === selectedFeedbackStars)
  })
}

function sendFeedbackToBackend(stars) {
  const url = CHATBOT_CONFIG.feedbackUrl || "/api/feedback"
  const body = JSON.stringify({
    stars: stars,
    session_id: getSessionId()
  })
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body
  }).catch(() => null)
}

function onFeedbackSubmit() {
  if (selectedFeedbackStars < 1 || selectedFeedbackStars > 5) return
  feedbackSubmitBtn.disabled = true
  sendFeedbackToBackend(selectedFeedbackStars).then(() => {
    hideFeedbackScreen()
    showCloseChatModal()
  }).finally(() => {
    if (feedbackSubmitBtn) feedbackSubmitBtn.disabled = false
  })
}

function onFeedbackSkip() {
  hideFeedbackScreen()
  showCloseChatModal()
}

function setupFeedbackStars() {
  if (!feedbackStars) return
  feedbackStars.querySelectorAll(".feedback-star").forEach((btn) => {
    btn.addEventListener("click", () => {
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
  // Reset conversation context so next message doesn't send stale previous_* to API
  lastQuestion = ""
  lastBotAnswer = ""
  // Reset conversation count
  conversationCount = 0
  
  if (!messagesContainer.querySelector(".message-greeting")) {
    const greetingDiv = document.createElement("div")
    greetingDiv.className = "message-greeting"
    greetingDiv.id = "greetingMessage"
    const greetingIcon = document.createElement("div")
    greetingIcon.className = "greeting-icon"
    const emoji = document.createElement("span")
    emoji.className = "greeting-emoji"
    emoji.textContent = "◆"
    greetingIcon.appendChild(emoji)
    greetingDiv.appendChild(greetingIcon)
    const p = document.createElement("p")
    p.textContent = "Hi! I'm your Document Assistant. Ask me anything from your document and I'll answer with the exact steps and sections."
    greetingDiv.appendChild(p)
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

chatToggleBtn.addEventListener("click", () => {
  hideFeedbackScreen()
  openChat()
})
chatCloseBtn.addEventListener("click", showFeedbackScreen)
clearAndCloseBtn.addEventListener("click", clearChatAndClose)
keepAndCloseBtn.addEventListener("click", keepChatAndClose)
cancelCloseBtn.addEventListener("click", hideCloseChatModal)

if (feedbackSubmitBtn) feedbackSubmitBtn.addEventListener("click", onFeedbackSubmit)
if (feedbackSkipBtn) feedbackSkipBtn.addEventListener("click", onFeedbackSkip)
setupFeedbackStars()

// Close modal when clicking outside (but keep it inside chatbot)
closeChatModal.addEventListener("click", (e) => {
  if (e.target === closeChatModal) {
    hideCloseChatModal()
  }
})

// Close modal or feedback screen with Escape key
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return
  if (feedbackScreen && !feedbackScreen.hasAttribute("hidden")) {
    hideFeedbackScreen()
    return
  }
  if (closeChatModal.classList.contains("show")) {
    hideCloseChatModal()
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

/** Normalize extra spaces and line breaks so answers display cleanly. */
function normalizeWhitespace(text) {
  if (text == null || typeof text !== "string") return ""
  return text
    .replace(/\n{3,}/g, "\n\n")
    .replace(/[ \t]+/g, " ")
    .split("\n")
    .map((line) => line.trimRight())
    .join("\n")
    .trim()
}

/**
 * Format bot message for professional display:
 * - ## Heading (main), ### Subheading
 * - **bold**, *italic*, __italic__, `code`
 * - Bullet lists: - or • at line start
 * - Paragraph spacing, links, clean layout
 */
function formatMessage(text) {
  const normalized = normalizeWhitespace(String(text || ""))
  const escaped = escapeHtml(normalized)
  const lines = escaped.split("\n")
  const fragments = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]
    // Main heading (## …)
    if (/^## .+/.test(line)) {
      fragments.push('<p class="answer-intro">' + line.slice(3).trim() + "</p>")
      i++
      continue
    }
    // Subheading (### …)
    if (/^### .+/.test(line)) {
      fragments.push('<p class="answer-subhead">' + line.slice(4).trim() + "</p>")
      i++
      continue
    }
    // Bullet list (- or • at start of line)
    if (/^[-•]\s+/.test(line)) {
      const items = []
      while (i < lines.length && /^[-•]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^[-•]\s+/, "").trim())
        i++
      }
      const lis = items.map((t) => "<li>" + t + "</li>").join("")
      fragments.push('<ul class="answer-list">' + lis + "</ul>")
      continue
    }
    // Numbered list (1. 2. 3. at start)
    if (/^\d+\.\s+/.test(line)) {
      const items = []
      while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\d+\.\s+/, "").trim())
        i++
      }
      const lis = items.map((t) => "<li>" + t + "</li>").join("")
      fragments.push('<ol class="answer-list answer-list-num">' + lis + "</ol>")
      continue
    }
    // Plain paragraph line (keep newline for later \n -> <br>)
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
  // URLs → clickable links
  const urlPattern = /(https?:\/\/[^\s<>"']+|www\.[^\s<>"']+)/gi
  full = full.replace(urlPattern, (url) => {
    const href = url.startsWith("http") ? url : "http://" + url
    return '<a href="' + href + '" target="_blank" rel="noopener noreferrer">' + url + "</a>"
  })
  // Line breaks
  full = full.replace(/\n/g, "<br>")
  return full
}

/** Format bot answers: display OpenAI text with proper structure and indentation preserved. */
function formatAnswer(text) {
  if (!text || typeof text !== "string") return ""
  const normalized = normalizeWhitespace(text)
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
  /** Render indented lines with padding so hierarchy is visible (2 spaces = 0.5em, 4 = 1em). */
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
    // Numbered steps: show full line as sent (e.g. "1. First step")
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
    // Headings: short title ending with colon (rendered bold via CSS)
    if (indent === 0 && trimmed.length < 120 && trimmed.slice(-1) === ":") {
      out.push("<p class=\"answer-heading answer-heading-bold\">" + trimmed + "</p>")
      i++
      continue
    }
    // Paragraphs: collect consecutive non-step, non-bullet lines
    const paraLines = []
    while (i < lines.length && getIndent(lines[i]) === 0 && !/^\d+[.)]\s/.test(stripIndent(lines[i])) && !/^[-•*]\s/.test(stripIndent(lines[i]))) {
      if (lines[i].trim()) paraLines.push(lines[i].trim())
      i++
    }
    if (paraLines.length) out.push("<p>" + paraLines.join("<br>") + "</p>")
  }
  return out.length ? out.join("") : "<p class=\"answer-plain\">" + escaped.replace(/\n/g, "<br>") + "</p>"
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
      requestAnimationFrame(typeChunk)
      return
    }

    const endIndex = Math.min(currentIndex + TYPING.chunkSize, text.length)
    displayText += text.slice(currentIndex, endIndex)
    currentIndex = endIndex
    element.innerHTML = formatMessage(displayText) + '<span class="typing-cursor">|</span>'
    scrollToBottom()

    const lastChar = text[currentIndex - 1]
    nextDelay = getTypingDelay(lastChar, speed)
    lastTick = now
    requestAnimationFrame(typeChunk)
  }

  requestAnimationFrame(typeChunk)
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
        requestAnimationFrame(typeChunk)
        return
      }

      const endIndex = Math.min(currentIndex + TYPING.chunkSize, text.length)
      displayText += text.slice(currentIndex, endIndex)
      currentIndex = endIndex
      element.innerHTML = formatMessage(displayText) + '<span class="typing-cursor">|</span>'
      scrollToBottom()

      const lastChar = text[currentIndex - 1]
      nextDelay = getTypingDelay(lastChar, speed)
      lastTick = now
      requestAnimationFrame(typeChunk)
    }

    requestAnimationFrame(typeChunk)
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

  // Production: show answers immediately (no typing) for speed and clarity
  const typingEnabled = useTyping && isChatOpen() && isPageVisible() && text.length <= TYPING_LIMITS.maxChars

  // For bot messages with typing animation (only when explicitly requested and short)
  if (!isUser && typingEnabled) {
    contentDiv.innerHTML = '<span class="typing-cursor">|</span>'
    messagesContainer.appendChild(messageDiv)
    body.appendChild(contentDiv)
    messageDiv.appendChild(body)
    scrollToBottom()
    typeText(contentDiv, text, TYPING.baseSpeed, () => scrollToBottom())
  } else {
    if (isUser) {
      contentDiv.innerHTML = formatMessage(text)
    } else {
      contentDiv.className = "message-content answer-formatted"
      contentDiv.innerHTML = formatAnswer(text)
    }
    body.appendChild(contentDiv)
    messageDiv.appendChild(body)
    messagesContainer.appendChild(messageDiv)
    if (isChatOpen() && isPageVisible()) scrollToBottom()
  }

  if (isUser) conversationCount++
  if (!isUser && (!isChatOpen() || !isPageVisible())) incrementUnreadCount()
}

/**
 * Add a full bot response from the API: answer text and optional related video link below.
 */
function addBotResponseFromApi(data) {
  if (conversationCount === 0) {
    const greeting = messagesContainer.querySelector(".message-greeting")
    const prompts = messagesContainer.querySelector(".quick-prompts")
    if (greeting) greeting.remove()
    if (prompts) prompts.remove()
  }

  const messageDiv = document.createElement("div")
  messageDiv.className = "message bot-message"

  const body = document.createElement("div")
  body.className = "message-body"

  const contentDiv = document.createElement("div")
  contentDiv.className = "message-content answer-formatted"
  let answerHtml = formatAnswer(data.answer || "")
  // Format: "For more details watch this video: " then video title as clickable link
  const relatedList = data.related_videos && Array.isArray(data.related_videos) ? data.related_videos : (data.related_video_link ? [{ title: "Related video", url: data.related_video_link }] : [])
  relatedList.forEach(function (video) {
    const url = (video.url || video.link) ? String(video.url || video.link).trim() : ""
    if (url) {
      let title = (video.title && String(video.title).trim()) ? String(video.title).trim() : "Watch related video"
      if (title.startsWith("Video: ")) title = title.slice(7).trim() || title
      const safeUrl = url.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      const safeTitle = title.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      answerHtml += '<p class="answer-plain answer-video-at-end">For more details watch this video: <a class="answer-video-link" href="' + safeUrl + '" target="_blank" rel="noopener noreferrer">' + safeTitle + '</a></p>'
    }
  })
  contentDiv.innerHTML = answerHtml
  const followUps = data.suggested_follow_ups && Array.isArray(data.suggested_follow_ups) ? data.suggested_follow_ups : []
  if (followUps.length > 0) {
    const followUpBlock = document.createElement("div")
    followUpBlock.className = "suggested-follow-ups"
    const followUpLabel = document.createElement("div")
    followUpLabel.className = "suggested-follow-ups-label"
    followUpLabel.textContent = "Related questions"
    followUpBlock.appendChild(followUpLabel)
    const chipWrap = document.createElement("div")
    chipWrap.className = "suggested-follow-ups-chips"
    followUps.forEach((q) => {
      const chip = document.createElement("button")
      chip.type = "button"
      chip.className = "suggested-follow-up-chip"
      chip.textContent = q
      chip.setAttribute("aria-label", "Ask: " + q)
      chip.onclick = () => {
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
  body.appendChild(contentDiv)

  messageDiv.appendChild(body)
  messagesContainer.appendChild(messageDiv)
  if (isChatOpen() && isPageVisible()) scrollToBottom()
  if (!isChatOpen() || !isPageVisible()) incrementUnreadCount()
}

/** Build video link: "For more details watch this video: " then title (clickable). */
function buildRelatedVideoLink(url, title) {
  if (!url || typeof url !== "string") return null
  const trimmed = url.trim()
  if (!trimmed) return null
  const wrap = document.createElement("p")
  wrap.className = "answer-video-link-wrap"
  wrap.appendChild(document.createTextNode("For more details watch this video: "))
  const link = document.createElement("a")
  link.className = "answer-video-link"
  link.href = trimmed
  link.target = "_blank"
  link.rel = "noopener noreferrer"
  let t = (title && String(title).trim()) ? String(title).trim() : "Watch related video"
  if (t.startsWith("Video: ")) t = t.slice(7).trim() || t
  link.textContent = t
  link.setAttribute("aria-label", "Open video: " + link.textContent)
  wrap.appendChild(link)
  return wrap
}

function addCopyButtonToMessage(bodyEl, rawText) {
  if (!rawText || typeof rawText !== "string") return
  const wrap = document.createElement("div")
  wrap.className = "message-body-actions"
  const copyBtn = document.createElement("button")
  copyBtn.type = "button"
  copyBtn.className = "copy-answer-btn"
  copyBtn.setAttribute("aria-label", "Copy answer")
  copyBtn.textContent = "Copy"
  copyBtn.onclick = () => {
    navigator.clipboard.writeText(rawText).then(() => {
      copyBtn.textContent = "Copied"
      copyBtn.classList.add("copied")
      setTimeout(() => {
        copyBtn.textContent = "Copy"
        copyBtn.classList.remove("copied")
      }, 2000)
    }).catch(() => { copyBtn.textContent = "Copy" })
  }
  wrap.appendChild(copyBtn)
  bodyEl.appendChild(wrap)
}

/* ================================================================
   LOADING INDICATOR
   ================================================================ */
let loadingLongWaitTimeoutId = null

function showLoadingIndicator() {
  if (loadingLongWaitTimeoutId) {
    clearTimeout(loadingLongWaitTimeoutId)
    loadingLongWaitTimeoutId = null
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
  body.appendChild(loadingMessage)

  messageDiv.appendChild(body)
  messagesContainer.appendChild(messageDiv)
  scrollToBottom()

  loadingLongWaitTimeoutId = setTimeout(() => {
    loadingLongWaitTimeoutId = null
    const el = document.getElementById("loading-message")
    if (el && document.getElementById("loading-indicator")) el.textContent = "Still thinking… This can take a moment."
  }, 15000)
}

function removeLoadingIndicator() {
  if (loadingLongWaitTimeoutId) {
    clearTimeout(loadingLongWaitTimeoutId)
    loadingLongWaitTimeoutId = null
  }
  const loadingIndicator = document.getElementById("loading-indicator")
  if (loadingIndicator) loadingIndicator.remove()
}

/* ================================================================
   API CALL & MESSAGE SENDING
   ================================================================ */
let lastQuestion = ""
let lastBotAnswer = ""

async function fetchWithRetry(url, options, retries = 2) {
  const timeoutMs = (options && options.timeoutMs) != null ? options.timeoutMs : CHATBOT_CONFIG.fetchTimeoutMs
  let lastError = null
  for (let attempt = 0; attempt <= retries; attempt++) {
    const controller = new AbortController()
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs)
    const { timeoutMs: _tm, ...restOptions } = options || {}
    const fetchOptions = { ...restOptions, signal: controller.signal }
    try {
      const response = await fetch(url, fetchOptions)
      clearTimeout(timeoutId)
      if (response.ok) return response

      if ([502, 503, 504].includes(response.status) && attempt < retries) {
        await new Promise((resolve) => setTimeout(resolve, 800 * (attempt + 1)))
        continue
      }
      return response
    } catch (err) {
      clearTimeout(timeoutId)
      lastError = err
      if (err.name === "AbortError") {
        lastError = new Error("Request timed out. The server is taking too long to respond. Please try again.")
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
  if (event) event.preventDefault()
  const raw = questionInput.value.trim()
  const question = raw.slice(0, QUESTION_MAX_LENGTH).trim()
  if (!question) return

  // Use previous turn for context (set lastQuestion after building payload so "method 1" sends original question)
  const prevUser = lastQuestion
  const prevBot = lastBotAnswer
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
  sendBtn.disabled = true

  try {
    const payload = {
      message: question,
      ...(prevUser && { previous_user_question: prevUser }),
      ...(prevBot && { previous_bot_answer: prevBot }),
    }
    const response = await fetchWithRetry(CHATBOT_CONFIG.apiUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })

    const data = await response.json()
    removeLoadingIndicator()

    if (response.ok && data.answer) {
      lastBotAnswer = data.answer || ""
      addBotResponseFromApi(data)
    } else {
      addMessage(data.detail || data.error || "Unable to fetch response. Please try again.", false, false)
    }
  } catch (err) {
    removeLoadingIndicator()
    console.error(err)
    addMessage(
      "I'm sorry, but I'm having trouble reaching the server right now.\n\n" +
        "This is usually temporary. Please check your internet connection and try again in a moment.\n\n" +
        "If the problem keeps happening, please contact your system administrator or IT support.",
      false,
      false,
    )
  } finally {
    isAnswerInProgress = false
    questionInput.disabled = false
    sendBtn.disabled = false
    questionInput.focus()
  }
}

/* ================================================================
   STRUCTURED RESPONSE RENDERING WITH TYPING ANIMATION
   ================================================================ */
async function addStructuredResponse(data) {
  const typingEnabled = shouldAnimateTyping(data)
  const messageDiv = document.createElement("div")
  messageDiv.className = "message bot-message"

  const body = document.createElement("div")
  body.className = "message-body"

  const contentDiv = document.createElement("div")
  contentDiv.className = "enhanced-reply"

  // Add container to DOM first for smooth animation
  body.appendChild(contentDiv)
  messageDiv.appendChild(body)
  messagesContainer.appendChild(messageDiv)
  if (typingEnabled) scrollToBottom()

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
      summaryContent.innerHTML = formatMessage(data.short)
    }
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
        li.innerHTML = formatMessage(data.steps[i])
      }
    }
  }

  // Full answer (if no steps) with typing
  if (!hasSteps && data.answer) {
    const ansBox = document.createElement("div")
    ansBox.className = "answer-section answer-box"
    const ansContent = document.createElement("div")
    ansContent.className = "typing-content"
    ansBox.appendChild(ansContent)
    contentDiv.appendChild(ansBox)
    if (typingEnabled) {
      scrollToBottom()
      await typeTextInElement(ansContent, data.answer)
    } else {
      ansContent.innerHTML = formatMessage(data.answer)
    }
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
      followContent.innerHTML = formatMessage(data.follow_up)
    }
  }

  // Final scroll
  if (typingEnabled) scrollToBottom()
  if (!typingEnabled) incrementUnreadCount()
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
chatForm.addEventListener("submit", sendMessage)

questionInput.addEventListener("keypress", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault()
    sendMessage()
  }
})
if (questionInput) questionInput.addEventListener("input", updateQuestionCharCount)

/* Auto-focus on load */
window.addEventListener("load", () => {
  if (questionInput) {
    updateQuestionCharCount()
    questionInput.focus()
    // Initial scroll to bottom
    scrollToBottom()
  }
})
