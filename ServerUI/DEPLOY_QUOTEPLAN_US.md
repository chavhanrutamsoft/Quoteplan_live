# QuotePlan Chatbot – quoteplan.us par deploy

Yeh guide batati hai ki **quoteplan.us** par chatbot UI (quoteplan.ai jaisa) dikhane ke liye kaunsi files chahiye aur kaise set karein.

---

## ⚠️ Agar https://quoteplan.us/Chatbot/ pe chat error de (message send nahi ho raha)

**Reason:** Server default **index.html** load karta hai, jo `/api/chat` (quoteplan.us par) call karta hai — ye endpoint quoteplan.us par **nahi hota**, isliye chat fail.

**Fix:** Quoteplan.us ke **Chatbot** folder mein **index.html ko replace karein** — is repo se **index-quoteplan-us.html** ki **poori content copy karke** wahi **index.html** ke naam se save/upload karein. Ya upload karte waqt **index-quoteplan-us.html** ko **index.html** ke naam se upload karein (purana index.html overwrite).  
Isse default URL `https://quoteplan.us/Chatbot/` wahi sahi config use karega (chat = quoteplan.ai, log = live-qa-track.php).

---

## 1. quoteplan.us par ye files upload karein

Quoteplan.us ke project mein ek folder banao, jaise `ChatbotUI/` ya `ServerUI/`, aur usme ye files rakhein:

| File | Kaam |
|------|------|
| `index.html` **ya** `index-quoteplan-us.html` | Chatbot widget ka HTML (index-quoteplan-us.html quoteplan.us ke liye pre-configured hai) |
| `chatbot-script.js` | Chatbot logic |
| `chatbot-style.css` | Chatbot styling |
| `live-qa-track.php` | Q&A log receive karta hai, `domain_chatbot` + `username_chatbot` ke saath `live_qa_log.json` mein save karta hai |
| `live_qa_log.json` | Empty array `[]` se start karein (ya file pehli POST par auto create ho sakti hai agar PHP ko write permission ho) |

**Suggested path on quoteplan.us:**  
`https://quoteplan.us/ChatbotUI/`  
Is case mein:
- Chatbot page: `https://quoteplan.us/ChatbotUI/index-quoteplan-us.html`
- Live QA endpoint: `https://quoteplan.us/ChatbotUI/live-qa-track.php`

---

## 2. `domain_chatbot` aur `username_chatbot` kaise aate hain

- **domain_chatbot:**  
  `live-qa-track.php` request body mein `domain_chatbot` na bhejein to PHP automatically **current domain** use karta hai (`$_SERVER['HTTP_HOST']`), jaisa quoteplan.us par **quoteplan.us**.
- **username_chatbot:**  
  Frontend se bheja jata hai. Agar aap quoteplan.us ke kisi page par chatbot embed karte ho, to wahi page **username** set kare (niche option A/B).

---

## 3. quoteplan.us par chatbot ka config

Chatbot ko do cheezein chahiye:

1. **Chat API** – answers ke liye (abhi quoteplan.ai backend use ho sakta hai).
2. **Live QA URL** – Q&A log quoteplan.us par save karne ke liye (yani `live-qa-track.php`).

### Option A: Standalone chatbot page (e.g. `ChatbotUI/index-quoteplan-us.html`)

`index-quoteplan-us.html` use karein. Usme already set hai:

- Chat API → quoteplan.ai (ya jo aapka backend URL hai)
- Live QA → `https://quoteplan.us/ChatbotUI/live-qa-track.php` (same folder)
- Domain → `quoteplan.us`

Username aap server-side ya client-side set kar sakte ho (niche).

### Option B: Kisi aur quoteplan.us page par embed (iframe / script)

Jis page par chatbot dikhana hai (e.g. dashboard), us page par **script se** config set karke chatbot script load karein. Example:

```html
<script>
  window.QUOTEPLAN_CHATBOT_API_URL = "https://quoteplan.ai/api/chat";
  window.QUOTEPLAN_CHATBOT_HEALTH_URL = "https://quoteplan.ai/api/health";
  window.QUOTEPLAN_CHATBOT_FEEDBACK_URL = "https://quoteplan.ai/api/feedback";
  window.QUOTEPLAN_CHATBOT_LIVE_QA_URL = "https://quoteplan.us/ChatbotUI/live-qa-track.php";
  window.QUOTEPLAN_DOMAIN_CHATBOT = "quoteplan.us";
  window.QUOTEPLAN_USERNAME_CHATBOT = "CURRENT_USER_NAME";  // yahan logged-in user daalein
</script>
<script src="https://quoteplan.us/ChatbotUI/chatbot-script.js"></script>
```

`CURRENT_USER_NAME` ko aap server se replace karein (e.g. PHP: `<?php echo json_encode($current_username); ?>`).

---

## 4. `live_qa_log.json` format (sirf ye 6 fields)

Log file mein **sirf** ye keys store hoti hain:

- `question`
- `answer`
- `is_answered`
- `timestamp`
- `domain_chatbot`
- `username_chatbot`

`live-qa-track.php` inhi 6 fields ko save karta hai; baaki (jaise `session_id`, `retrieved_chunks`, `date`) hata diye gaye hain.

---

## 5. Summary – quoteplan.us par kya kya daalein

1. **Files to upload on quoteplan.us** (e.g. `ChatbotUI/`):
   - `index-quoteplan-us.html` (ya config ke saath `index.html`)
   - `chatbot-script.js`
   - `chatbot-style.css`
   - `live-qa-track.php`
   - `live_qa_log.json` → `[]`

2. **Domain:**  
   `live-qa-track.php` quoteplan.us par chalega to `domain_chatbot` automatically **quoteplan.us** ho jayega (request host se).

3. **Username:**  
   Quoteplan.us ke page se `window.QUOTEPLAN_USERNAME_CHATBOT` ya hidden input `#username_chatbot` se pass karein; wahi `username_chatbot` log mein jayega.

4. **Chat backend:**  
   Agar chat answers abhi bhi quoteplan.ai se aa rahe hon to quoteplan.ai par CORS mein `https://quoteplan.us` allow karein.

Is setup se chatbot **directly quoteplan.us** par dikhega aur Q&A log **quoteplan.us** ke `live_qa_log.json` mein hi `domain_chatbot` = quoteplan.us aur `username_chatbot` = aapka user save hoga.
