<?php
/**
 * QuotePlan Chatbot embed for quoteplan.net
 * Uses LIVE username_chatbot and domain_chatbot from your app (no dummy values).
 *
 * Before including this file, set in your app:
 *   $quoteplan_chatbot_username = 'current logged-in user name';  // or '' for guest
 *   (optional) $quoteplan_chatbot_domain = $_SERVER['HTTP_HOST'] ?? 'quoteplan.net';
 *
 * Or use session: $quoteplan_chatbot_username = $_SESSION['user_name'] ?? '';
 */
$quoteplan_username = isset($quoteplan_chatbot_username) ? (string) $quoteplan_chatbot_username : '';
$quoteplan_domain  = isset($quoteplan_chatbot_domain)  ? (string) $quoteplan_chatbot_domain  : (isset($_SERVER['HTTP_HOST']) ? (string) $_SERVER['HTTP_HOST'] : 'quoteplan.net');
$quoteplan_username = trim($quoteplan_username);
$quoteplan_domain   = trim($quoteplan_domain) ?: 'quoteplan.net';
?>
<!-- chatbot code -->
<!-- ================================================================
     QUOTEPLAN AI CHATBOT - EMBEDDED WIDGET (live username + domain from server)
     ================================================================ -->

<link rel="stylesheet" href="https://quoteplan.net/Chatbot/chatbot-style.css?v=6">

<!-- Live values: read by chatbot-script.js from these hidden inputs -->
<input type="hidden" id="username_chatbot" name="username" value="<?php echo $full_name; ?>">
    <input type="hidden" id="domain_chatbot" name="username" value="<?php echo $instance_name;?>">

<button id="chatToggleBtn" class="chat-toggle-btn" aria-label="Open chatbot" title="Open AI Assistant">
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
        <path d="M20 2H4C2.9 2 2.01 2.9 2.01 4L2 22l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zm-2 12H6v-2h12v2zm0-3H6V9h12v2zm0-3H6V6h12v2z" fill="currentColor"/>
    </svg>
    <span class="unread-badge" id="unreadBadge" style="display:none;">1</span>
</button>

<div id="chatWidget" class="chat-widget">
    <div class="chat-header">
        <div class="chat-header-content">
            <div class="chat-title-group">
                <a href="https://rutamsoft.com/" target="_blank" rel="noopener noreferrer" class="chat-icon-link">
                    <div class="chat-icon">
                        <img src="https://quoteplan.net/assets/newimages/logo-quoteplan.png" alt="QuotePlan Logo" style="height: 32px; width: 37px; vertical-align: middle;" />
                    </div>
                </a>
                <div class="chat-title-info">
                    <h1>Eva AI</h1>
                    <div class="chat-subtitle">
                        <span id="chatHeaderUserName" class="chat-header-username" aria-hidden="true"></span>
                        <span class="status-indicator">
                            <span class="status-dot"></span>
                            <span>Online</span>
                        </span>
                    </div>
                </div>
            </div>
        </div>
        <div class="chat-header-actions">
            <button id="chatMinimizeBtn" class="chat-minimize-btn" aria-label="Minimize chatbot" title="Minimize">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                    <path d="M19 13H5v-2h14v2z" fill="currentColor"/>
                </svg>
            </button>
            <button id="chatCloseBtn" class="chat-close-btn" aria-label="Close chatbot" title="Close">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                    <path d="M19 6.41L17.59 5L12 10.59L6.41 5L5 6.41L10.59 12L5 17.59L6.41 19L12 13.41L17.59 19L19 17.59L13.41 12L19 6.41Z" fill="currentColor"/>
                </svg>
            </button>
        </div>
    </div>

    <div class="chat-messages-wrapper">
        <div class="messages" id="messagesContainer">
            <div class="message-greeting" id="greetingMessage">
                <div class="greeting-icon" id="greetingGif">
                    <img src="https://www.bacancytechnology.com/blog/wp-content/uploads/2019/08/ezgif.com-optimize-5.gif" alt="Welcome" class="greeting-gif" />
                </div>
                <h2>Hi! I'm Eva AI</h2>
                <p>Ask me anything about QuotePlan and I'll help you.</p>
            </div>
        </div>
    </div>

    <div class="chat-input-area">
        <form id="chatForm" action="javascript:void(0)" method="get">
            <div class="input-wrapper">
                <div class="input-with-count">
                    <input type="text" id="questionInput"
                           placeholder="Ask me anything..."
                           autocomplete="off"
                           maxlength="100"
                           aria-label="Message input">
                    <span class="char-count" id="charCount" aria-live="polite">0/100</span>
                </div>
                <button type="submit" id="sendBtn" class="send-btn" aria-label="Send message" title="Send message">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M16.6915026,12.4744748 L3.50612381,13.2599618 C3.19218622,13.2599618 3.03521743,13.4170592 3.03521743,13.5741566 L1.15159189,20.0151496 C0.8376543,20.8006365 0.99,21.89 1.77946707,22.52 C2.41,22.99 3.50612381,23.1 4.13399899,22.8429026 L21.714504,14.0454487 C22.6563168,13.5741566 23.1272231,12.6315722 22.9702544,11.6889879 L4.13399899,1.16346272 C3.34915502,0.9 2.40734225,1.00636533 1.77946707,1.4776575 C0.994623095,2.10604706 0.837654326,3.0486314 1.15159189,3.99021575 L3.03521743,10.4311088 C3.03521743,10.5882061 3.19218622,10.7453035 3.50612381,10.7453035 L16.6915026,11.5307904 C16.6915026,11.5307904 17.1624089,11.5307904 17.1624089,12.0020826 C17.1624089,12.4744748 16.6915026,12.4744748 16.6915026,12.4744748 Z" fill="currentColor"/>
                    </svg>
                </button>
            </div>
        </form>
    </div>

    <p class="chat-disclaimer" aria-live="polite">Powered by AI. Surprises and mistakes are possible.</p>

    <div id="feedbackScreen" class="feedback-screen" aria-live="polite" hidden>
        <div class="feedback-screen-content">
            <p class="feedback-screen-message">Before you go, please take a moment to provide me feedback.</p>
            <div class="feedback-stars" id="feedbackStars" role="group" aria-label="Rate your experience">
                <button type="button" class="feedback-star" data-star="1" aria-label="1 star"><span class="star-icon">★</span></button>
                <button type="button" class="feedback-star" data-star="2" aria-label="2 stars"><span class="star-icon">★</span></button>
                <button type="button" class="feedback-star" data-star="3" aria-label="3 stars"><span class="star-icon">★</span></button>
                <button type="button" class="feedback-star" data-star="4" aria-label="4 stars"><span class="star-icon">★</span></button>
                <button type="button" class="feedback-star" data-star="5" aria-label="5 stars"><span class="star-icon">★</span></button>
            </div>
            <p class="feedback-rating-text" id="feedbackRatingText" aria-live="polite">Tap to rate</p>
            <div class="feedback-screen-actions">
                <button type="button" id="feedbackSubmitBtn" class="feedback-submit-btn" disabled>Submit & Close</button>
                <button type="button" id="feedbackSkipBtn" class="feedback-skip-btn">Skip</button>
            </div>
        </div>
    </div>

    <div id="closeChatModal" class="close-chat-modal">
        <div class="close-chat-modal-content" style="margin-top: 140px;margin-left: 32px;">
            <div class="close-chat-modal-header">
                <h3>Close Chat</h3>
            </div>
            <div class="close-chat-modal-body">
                <p>What would you like to do?</p>
            </div>
            <div class="close-chat-modal-actions">
                <button id="clearAndCloseBtn" class="close-chat-btn clear-btn">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z" fill="currentColor"/>
                    </svg>
                    Clear Chat & Close
                </button>
                <button id="keepAndCloseBtn" class="close-chat-btn keep-btn">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41L9 16.17z" fill="currentColor"/>
                    </svg>
                    Keep Chat & Close
                </button>
            </div>
            <button id="cancelCloseBtn" class="close-chat-cancel-btn">Cancel</button>
        </div>
    </div>
</div>

<!-- Config: chat from quoteplan.ai, live QA log on quoteplan.net. Script reads username/domain from #username_chatbot, #domain_chatbot above. -->
<script>
window.QUOTEPLAN_CHATBOT_API_URL = "https://quoteplan.ai/api/chat";
window.QUOTEPLAN_CHATBOT_HEALTH_URL = "https://quoteplan.ai/api/health";
window.QUOTEPLAN_CHATBOT_FEEDBACK_URL = "https://quoteplan.ai/api/feedback";
window.QUOTEPLAN_CHATBOT_LIVE_QA_URL = "https://quoteplan.net/Chatbot/live-qa-track.php";
(function(){
  var u = document.getElementById("username_chatbot"); var d = document.getElementById("domain_chatbot");
  if (u && u.value) window.QUOTEPLAN_USERNAME_CHATBOT = u.value;
  if (d && d.value) window.QUOTEPLAN_DOMAIN_CHATBOT = d.value;
})();
</script>
<script src="https://quoteplan.net/Chatbot/chatbot-script.js?v=3"></script>
<!-- end chatbot -->
