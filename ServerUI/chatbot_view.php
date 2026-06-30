<?php
$quoteplan_username = isset($quoteplan_chatbot_username) ? (string) $quoteplan_chatbot_username : (isset($username) ? (string) $username : '');
$quoteplan_user_fullname = isset($quoteplan_chatbot_user_fullname) ? (string) $quoteplan_chatbot_user_fullname : (isset($full_name) ? (string) $full_name : '');
$quoteplan_domain   = isset($quoteplan_chatbot_domain)  ? (string) $quoteplan_chatbot_domain  : (isset($instance_name) ? (string) $instance_name : (isset($_SERVER['HTTP_HOST']) ? (string) $_SERVER['HTTP_HOST'] : 'quoteplan.ai'));
$quoteplan_api_key  = isset($quoteplan_chatbot_api_key) ? (string) $api_key : (isset($api_key) ? (string) $api_key : '');
$quoteplan_username = trim($quoteplan_username,"'");
$quoteplan_user_fullname = trim($quoteplan_user_fullname);
$quoteplan_api_key  = trim($quoteplan_api_key);
$quoteplan_domain   = trim($quoteplan_domain) ?: 'quoteplan.ai';

?>
<!-- chatbot embed: widget fragment only (loaded inside combined_view.php) -->
<link rel="stylesheet" href="<?php echo base_url(); ?>Chatbot/chatbot-style.css?v=12">

<input type="hidden" id="username_chatbot" name="username" value="<?php echo htmlspecialchars($quoteplan_username, ENT_QUOTES, 'UTF-8'); ?>">
<input type="hidden" id="fullname_chatbot" name="fullname" value="<?php echo htmlspecialchars($quoteplan_user_fullname, ENT_QUOTES, 'UTF-8'); ?>">
<input type="hidden" id="domain_chatbot" name="domain" value="<?php echo htmlspecialchars($quoteplan_domain, ENT_QUOTES, 'UTF-8'); ?>">
<input type="hidden" id="api_key_chatbot" name="api_key" value="<?php echo htmlspecialchars(isset($api_key) ? $api_key : $quoteplan_api_key, ENT_QUOTES, 'UTF-8'); ?>">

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
            <div class="chat-header-side-buttons">
                <button type="button" id="chatFullscreenBtn" class="chat-fullscreen-btn chat-minimize-btn" aria-label="Full screen" title="Full screen">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z" fill="currentColor"/></svg>
                </button>
                <button id="chatMinimizeBtn" class="chat-minimize-btn" aria-label="Minimize chatbot" title="Minimize">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M19 13H5v-2h14v2z" fill="currentColor"/>
                    </svg>
                </button>
                <button id="chatCloseBtn" class="chat-close-btn" aria-label="Close chatbot" title="Close">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M19 6.41L17.59 5L12 10.59L6.41 5L5 6.41L10.59 12L5 17.59L6.41 19L12 13.41L17.59 19L19 17.59L13.41 12L19 6.41Z" fill="currentColor"/>
                    </svg>
                </button>
            </div>
        </div>
    </div>

    <div class="chat-messages-wrapper">
        <div class="messages" id="messagesContainer">
            <div class="message-greeting" id="greetingMessage">
                <div class="greeting-icon" id="greetingGif">
                    <img src="https://www.bacancytechnology.com/blog/wp-content/uploads/2019/08/ezgif.com-optimize-5.gif" alt="Welcome" class="greeting-gif" />
                </div>
                <h2><?php echo $quoteplan_user_fullname !== '' ? 'Hi ' . htmlspecialchars($quoteplan_user_fullname, ENT_QUOTES, 'UTF-8') . '! I\'m Eva AI' : 'Hi! I\'m Eva AI'; ?></h2>     
                <p>What can I help you with today?</p>
            </div>
        </div>
    </div>

    <div class="chat-input-area">
        <form id="chatForm" action="javascript:void(0)" method="get">
            <div class="input-wrapper">
                <div class="input-with-count">
                    <button type="button" id="chatMenuBtn" class="header-btn chat-menu-btn" aria-label="Chat menu" title="Menu">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                            <path d="M4 7h16v2H4V7zm0 4h16v2H4v-2zm0 4h16v2H4v-2z" fill="currentColor"/>
                        </svg>
                    </button>
                    <input type="text" id="questionInput"
                           placeholder="Ask me anything..."
                           autocomplete="off"
                           maxlength="100"
                           aria-label="Message input">
                    <span class="char-count" id="charCount" aria-live="polite">0/100</span>
                </div>
                <div class="send-actions">
                    <button type="submit" id="sendBtn" class="send-btn" aria-label="Send message" title="Send message">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                            <path d="M16.6915026,12.4744748 L3.50612381,13.2599618 C3.19218622,13.2599618 3.03521743,13.4170592 3.03521743,13.5741566 L1.15159189,20.0151496 C0.8376543,20.8006365 0.99,21.89 1.77946707,22.52 C2.41,22.99 3.50612381,23.1 4.13399899,22.8429026 L21.714504,14.0454487 C22.6563168,13.5741566 23.1272231,12.6315722 22.9702544,11.6889879 L4.13399899,1.16346272 C3.34915502,0.9 2.40734225,1.00636533 1.77946707,1.4776575 C0.994623095,2.10604706 0.837654326,3.0486314 1.15159189,3.99021575 L3.03521743,10.4311088 C3.03521743,10.5882061 3.19218622,10.7453035 3.50612381,10.7453035 L16.6915026,11.5307904 C16.6915026,11.5307904 17.1624089,11.5307904 17.1624089,12.0020826 C17.1624089,12.4744748 16.6915026,12.4744748 16.6915026,12.4744748 Z" fill="currentColor"/>
                        </svg>
                    </button>
                </div>
            </div>
        </form>
    </div>

    <div class="chat-input-footer" aria-live="polite">
        <p class="chat-disclaimer">Powered by AI. Surprises and mistakes are possible.</p>
        <div class="chat-footer-responsible-ai">
            <span class="greeting-responsible-label">Responsible AI:</span>
            <button type="button" class="responsible-ai-trigger-btn" data-responsible-ai-trigger="true">how Quoteplan uses AI?</button>
        </div>
    </div>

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
            </div>
            <button id="cancelCloseBtn" class="close-chat-cancel-btn">Cancel</button>
        </div>
    </div>

    <div id="responsibleAiModal" class="responsible-ai-modal" role="dialog" aria-modal="true" aria-labelledby="responsibleAiTitle">
        <div class="responsible-ai-modal-content">
            <div class="responsible-ai-modal-header">
                <h3 id="responsibleAiTitle">How&rsquo;s Quoteplan using AI?</h3>
                <button type="button" id="responsibleAiCloseBtn" class="responsible-ai-modal-close" aria-label="Close Responsible AI popup">Close</button>
            </div>
            <div class="responsible-ai-modal-body">
                <p>We use AI to uncover insights, answer business-related questions, or propose work we can do for you.</p>
                <p>We don&rsquo;t send your data to publicly accessible models. We train our AI as described in our Global Privacy Statement.</p>
                <h4>What you should know</h4>
                <ul>
                    <li>AI can do work for you, but you&rsquo;re always in control.</li>
                    <li>Rutamsoft safeguards customer data and protects privacy using industry-leading technology and practices, and adheres to Responsible AI Principles and Data Stewardship Principles.</li>
                    <li>Human reviewers may provide quality assurance to improve accuracy on the answers you receive.</li>
                    <li>If you need extra help, have questions, or if something looks off, get in touch with Rutamsoft support team.</li>
                    <li>Some AI features may currently be in beta. Pricing, terms, conditions, special features, and service options are subject to change.</li>
                </ul>
                <h4>Remember</h4>
                <ul>
                    <li>You know your business best, so don&rsquo;t make important business or financial decisions based solely on answers generated by AI.</li>
                    <li>Remember to review all of your work, even if generated by AI, prior to sharing or sending. You are responsible for anything sent through our platform.</li>
                    <li>Don&rsquo;t rely on Quoteplan Intelligence Chat for legal, financial, or compliance decisions. Please confirm with a qualified professional as needed.</li>
                    <li>Some actions may require disclosures or terms not shown here.</li>
                    <li>Feedback is key to improving AI. Tell us what you think.</li>
                </ul>
            </div>
        </div>
    </div>
</div>

<script>
(function(){
  var origin = window.location.origin || '';
  window.QUOTEPLAN_CHATBOT_API_URL = "https://quoteplan.ai/api/chat";
  window.QUOTEPLAN_CHATBOT_INTENT_URL = "https://quoteplan.ai/api/intent";
  window.QUOTEPLAN_CHATBOT_HEALTH_URL = "https://quoteplan.ai/api/health";
  window.QUOTEPLAN_CHATBOT_FEEDBACK_URL = "https://quoteplan.ai/api/feedback";
  var d = document.getElementById("domain_chatbot");
  var u = document.getElementById("username_chatbot");  
  var f = document.getElementById("fullname_chatbot");  
  var a = document.getElementById("api_key_chatbot");
  if (u && u.value) window.QUOTEPLAN_USERNAME_CHATBOT = u.value;
  if (f && f.value) window.QUOTEPLAN_USER_FULLNAME_CHATBOT = f.value;
  if (d && d.value) window.QUOTEPLAN_DOMAIN_CHATBOT = d.value;
  if (a && a.value) window.QUOTEPLAN_API_KEY_CHATBOT = a.value;
  // Keep domain as real instance value from server; avoid hostname/dummy fallback.
  if (d) d.value = d.value || "";
})();
</script>
<script src="<?php echo base_url(); ?>Chatbot/chatbot-script.js?v=11"></script>
<script src="<?php echo base_url(); ?>Chatbot/chatbot-po.js?v=1"></script>
<script src="<?php echo base_url(); ?>Chatbot/chatbot-project.js?v=5"></script>
<script src="<?php echo base_url(); ?>Chatbot/chatbot-item-catalog.js?v=2"></script>
</body>
</html>
