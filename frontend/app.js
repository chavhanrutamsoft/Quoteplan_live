(function () {
  const chatEl = document.getElementById('chat');
  const welcomeEl = document.getElementById('welcome');
  const inputEl = document.getElementById('input');
  const sendBtn = document.getElementById('send');

  /** Normalize extra spaces and line breaks so answers display cleanly. */
  function normalizeWhitespace(text) {
    if (text == null || typeof text !== 'string') return '';
    return String(text)
      .replace(/\n{3,}/g, '\n\n')
      .replace(/[ \t]+/g, ' ')
      .split('\n')
      .map(function (line) { return line.trimRight(); })
      .join('\n')
      .trim();
  }

  /** Escape HTML, then format answer with paragraphs, headings, lists, nested lists, indentation. */
  function formatAnswer(text) {
    if (!text || typeof text !== 'string') return '';
    var normalized = normalizeWhitespace(text);
    function escape(s) {
      return s
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }
    function styleInline(s) {
      return s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\*([^*]+)\*/g, '<em>$1</em>');
    }
    var escaped = escape(normalized);
    escaped = styleInline(escaped);
    var blocks = escaped.split(/\n\n+/);
    var out = [];

    function getIndent(line) {
      var m = line.match(/^(\s+)/);
      return m ? m[1].length : 0;
    }
    function stripIndent(line) { return line.replace(/^\s+/, ''); }

    for (var b = 0; b < blocks.length; b++) {
      var block = blocks[b];
      var lines = block.split('\n');
      var i = 0;
      while (i < lines.length) {
        var line = lines[i];
        var trimmed = line.trim();
        if (!trimmed) { i++; continue; }
        var indent = getIndent(line);
        var content = stripIndent(line);
        // Top-level numbered: 1. 2. 1) 2)
        if (indent === 0 && /^\d+[.)]\s/.test(content)) {
          var listItems = [];
          while (i < lines.length && /^\d+[.)]\s/.test(stripIndent(lines[i])) && getIndent(lines[i]) === 0) {
            var numMatch = stripIndent(lines[i]).match(/^\d+[.)]\s*(.*)/);
            listItems.push(numMatch ? numMatch[1].trim() : '');
            i++;
          }
          out.push('<ol class="list-top">');
          listItems.forEach(function (item) {
            out.push('<li>' + styleInline(item) + '</li>');
          });
          out.push('</ol>');
          // Sub-steps or indented lines right after the list -> one indented block
          var indentLines = [];
          while (i < lines.length && (getIndent(lines[i]) > 0 || /^\s*\d+\.\d+/.test(lines[i]))) {
            indentLines.push(styleInline(stripIndent(lines[i])));
            i++;
          }
          if (indentLines.length) out.push('<div class="answer-indent">' + indentLines.join('<br>') + '</div>');
          continue;
        }
        // Top-level bullet
        if (indent === 0 && /^[-•*]\s/.test(content)) {
          var bulletItems = [];
          while (i < lines.length && (getIndent(lines[i]) === 0 && /^[-•*]\s/.test(stripIndent(lines[i])) || getIndent(lines[i]) > 0)) {
            var bl = lines[i];
            var blIndent = getIndent(bl);
            var blContent = stripIndent(bl);
            if (blIndent > 0) {
              var inner = blContent.replace(/^[-•*]\s*/, '');
              bulletItems.push('<li class="indent">' + styleInline(inner) + '</li>');
            } else {
              var bulletM = blContent.match(/^[-•*]\s*(.*)/);
              bulletItems.push('<li>' + styleInline((bulletM ? bulletM[1] : blContent).trim()) + '</li>');
            }
            i++;
          }
          out.push('<ul class="list-top">' + bulletItems.join('') + '</ul>');
          continue;
        }
        // Sub-numbered block at start of line (1.1, 1.2, 2.1) without leading spaces
        if (indent === 0 && /^\d+\.\d+[.)]?\s*/.test(content)) {
          var subNumLines = [];
          while (i < lines.length && (getIndent(lines[i]) > 0 || /^\d+\.\d+[.)]?\s*/.test(stripIndent(lines[i])) || /^[-•*]\s/.test(stripIndent(lines[i])))) {
            subNumLines.push(styleInline(stripIndent(lines[i])));
            i++;
          }
          out.push('<div class="answer-indent">' + subNumLines.join('<br>') + '</div>');
          continue;
        }
        // Indented line (sub-step or continuation)
        if (indent >= 2) {
          var indentGroup = [];
          while (i < lines.length && getIndent(lines[i]) >= 2) {
            indentGroup.push(styleInline(stripIndent(lines[i])));
            i++;
          }
          out.push('<div class="answer-indent">' + indentGroup.join('<br>') + '</div>');
          continue;
        }
        // Section/step heading (e.g. "Step 1:", "Section 2: Approval", "Overview:")
        if (indent === 0 && trimmed.length < 100 && (trimmed.slice(-1) === ':' || /^(Step|Section|Part|Overview)\s*\d*/i.test(trimmed))) {
          out.push('<p class="answer-heading">' + styleInline(trimmed) + '</p>');
          i++;
          continue;
        }
        // Plain paragraph
        var paraLines = [];
        while (i < lines.length && getIndent(lines[i]) === 0 && !/^\d+[.)]\s/.test(stripIndent(lines[i])) && !/^[-•*]\s/.test(stripIndent(lines[i]))) {
          if (lines[i].trim()) paraLines.push(styleInline(lines[i].trim()));
          i++;
        }
        if (paraLines.length) out.push('<p>' + paraLines.join('<br>') + '</p>');
      }
    }
    return out.length ? out.join('') : '<p>' + escaped.replace(/\n/g, '<br>') + '</p>';
  }

  function hideWelcome() {
    if (welcomeEl) welcomeEl.classList.add('hidden');
  }

  function showWelcome() {
    if (welcomeEl) welcomeEl.classList.remove('hidden');
  }

  function scrollToBottom() {
    chatEl.scrollTop = chatEl.scrollHeight;
  }

  function createTypingBubble() {
    const wrap = document.createElement('div');
    wrap.className = 'message bot';
    wrap.setAttribute('data-typing', 'true');
    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.innerHTML = '◆';
    const body = document.createElement('div');
    body.className = 'message-body';
    const bubble = document.createElement('div');
    bubble.className = 'bubble loading';
    bubble.innerHTML = '<div class="typing-dots"><span></span><span></span><span></span></div>';
    body.appendChild(bubble);
    wrap.appendChild(avatar);
    wrap.appendChild(body);
    return { wrap, bubble };
  }

  function appendMessage(role, content, isPlaceholder) {
    hideWelcome();
    const wrap = document.createElement('div');
    wrap.className = 'message ' + (role === 'user' ? 'user' : 'bot');
    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.textContent = role === 'user' ? 'You' : '◆';
    const body = document.createElement('div');
    body.className = 'message-body';
    const bubble = document.createElement('div');
    bubble.className = 'bubble' + (isPlaceholder ? ' loading' : '');
    bubble.textContent = content;
    body.appendChild(bubble);
    wrap.appendChild(avatar);
    wrap.appendChild(body);
    chatEl.appendChild(wrap);
    scrollToBottom();
    return bubble;
  }

  function setBubbleContent(bubble, content, isLoading) {
    bubble.textContent = content;
    bubble.classList.toggle('loading', !!isLoading);
    bubble.innerHTML = '';
    bubble.appendChild(document.createTextNode(content));
    scrollToBottom();
  }

  function showError(message) {
    hideWelcome();
    const wrap = document.createElement('div');
    wrap.className = 'message bot';
    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.textContent = '◆';
    const body = document.createElement('div');
    body.className = 'message-body';
    const bubble = document.createElement('div');
    bubble.className = 'bubble error';
    bubble.textContent = message;
    body.appendChild(bubble);
    wrap.appendChild(avatar);
    wrap.appendChild(body);
    chatEl.appendChild(wrap);
    scrollToBottom();
  }

  function removeTypingIndicator() {
    const typing = chatEl.querySelector('[data-typing="true"]');
    if (typing) typing.remove();
  }

  async function send() {
    const message = (inputEl.value || '').trim();
    if (!message) return;

    inputEl.value = '';
    sendBtn.disabled = true;
    hideWelcome();

    appendMessage('user', message);
    const { wrap: typingWrap, bubble: typingBubble } = createTypingBubble();
    chatEl.appendChild(typingWrap);
    scrollToBottom();

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message }),
      });
      const data = await res.json();

      removeTypingIndicator();

      if (!res.ok) {
        const errWrap = document.createElement('div');
        errWrap.className = 'message bot';
        const errAvatar = document.createElement('div');
        errAvatar.className = 'message-avatar';
        errAvatar.textContent = '◆';
        const errBody = document.createElement('div');
        errBody.className = 'message-body';
        const errBubble = document.createElement('div');
        errBubble.className = 'bubble error';
        errBubble.textContent = data.detail || 'Something went wrong.';
        errBody.appendChild(errBubble);
        errWrap.appendChild(errAvatar);
        errWrap.appendChild(errBody);
        chatEl.appendChild(errWrap);
        scrollToBottom();
        return;
      }

      const wrap = document.createElement('div');
      wrap.className = 'message bot';
      const avatar = document.createElement('div');
      avatar.className = 'message-avatar';
      avatar.textContent = '◆';
      const body = document.createElement('div');
      body.className = 'message-body';
      const bubble = document.createElement('div');
      bubble.className = 'bubble answer-formatted';
      bubble.innerHTML = formatAnswer(data.answer || 'No answer returned.');
      body.appendChild(bubble);
      const followUps = data.suggested_follow_ups && Array.isArray(data.suggested_follow_ups) ? data.suggested_follow_ups : [];
      if (followUps.length > 0) {
        const followUpBlock = document.createElement('div');
        followUpBlock.className = 'suggested-follow-ups';
        const followUpLabel = document.createElement('div');
        followUpLabel.className = 'suggested-follow-ups-label';
        followUpLabel.textContent = 'Related questions';
        followUpBlock.appendChild(followUpLabel);
        const chipWrap = document.createElement('div');
        chipWrap.className = 'suggested-follow-ups-chips';
        followUps.forEach(function (q) {
          const chip = document.createElement('button');
          chip.type = 'button';
          chip.className = 'suggested-follow-up-chip';
          chip.textContent = q;
          chip.onclick = function () {
            inputEl.value = q;
            send();
          };
          chipWrap.appendChild(chip);
        });
        followUpBlock.appendChild(chipWrap);
        body.appendChild(followUpBlock);
      }
      wrap.appendChild(avatar);
      wrap.appendChild(body);
      chatEl.appendChild(wrap);
      scrollToBottom();
    } catch (err) {
      removeTypingIndicator();
      showError('Network error: ' + err.message);
    } finally {
      sendBtn.disabled = false;
    }
  }

  sendBtn.addEventListener('click', send);
  inputEl.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });

  inputEl.addEventListener('input', function () {
    this.style.height = 'auto';
    this.style.height = Math.min(this.scrollHeight, 140) + 'px';
  });
})();
