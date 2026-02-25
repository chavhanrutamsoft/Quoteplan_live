# Dev ↔ Live VM Workflow

- **Live VM** = jahan abhi app chal raha hai (production)
- **Dev VM** = `ssh QuoteplanAI@172.169.233.215` (development, yahan changes karenge)

## 1. Dev VM par pehli baar clone karna

Dev VM par SSH karke ye commands chalao:

```bash
# Dev VM par login
ssh QuoteplanAI@172.169.233.215

# Ghar directory (e.g. home)
cd ~

# GitHub se clone (same repo)
git clone https://github.com/chavhanrutamsoft/Quoteplan_live.git
cd Quoteplan_live

# Optional: develop branch use karne ke liye
git checkout -b develop
```

## 2. Dev VM par .env setup

`.env` git mein nahi hota (security). Dev par ye karo:

**Option A – Live se copy (same keys/DB use karne ke liye):**  
Live VM se (apne current machine se) run karo:

```bash
scp /home/QuoteplanAI/Quoteplan_live/.env QuoteplanAI@172.169.233.215:~/Quoteplan_live/.env
```

**Option B – Naya .env:**  
Dev VM par:

```bash
cd ~/Quoteplan_live
cp .env.example .env
# Phir .env edit karke API keys / DB values dalo
nano .env
```

Backend (Python) ke liye `backend/` ke andar bhi same `.env` use hota hai (project root wala).  
PHP (ServerUI) ke liye `live-qa-track.php` mein DB config alag hai; dev par zarurat ho to wahan bhi change kar sakte ho.

## 3. Dev par kaam karna

- Code change karo Dev VM par.
- Test karo (backend, frontend, chatbot) jaisa chahiye.
- Jab set ho:

```bash
cd ~/Quoteplan_live
git add .
git status
git commit -m "Short description of changes"
git push origin develop
# Agar main branch use kar rahe ho:
# git push origin main
```

Agar pehle `develop` branch banaya hai to normally `develop` par push karo; live par baad mein `main` mein merge karke pull karoge.

## 4. Changes ko Live VM par lana

Jab dev par sab sahi lage, **Live VM** par (jahan abhi tum ho):

```bash
cd /home/QuoteplanAI/Quoteplan_live

# Latest changes lao (develop se merge karke ya direct main)
git fetch origin
git pull origin main
# Agar tum dev par develop branch use karte ho aur GitHub par develop -> main merge kar chuke ho:
# git pull origin main
```

Phir app restart karo (e.g. backend service, PHP server) jaisa tum live par run karte ho.

---

## Short summary

| Step | Kahan | Command / kaam |
|------|--------|-----------------|
| Clone | Dev VM | `git clone https://github.com/chavhanrutamsoft/Quoteplan_live.git` |
| .env | Dev VM | Live se `scp` ya naya `.env` from `.env.example` |
| Change + test | Dev VM | Edit, run, test |
| Save changes | Dev VM | `git add .` → `git commit -m "..."` → `git push origin develop` (ya main) |
| Live par lana | Live VM | `git pull origin main` + restart app |

Dono VM ka data (MySQL, Qdrant) tab tak same nahi hoga jab tak dono same DB/server point nahi karenge; ye workflow sirf **code** dev → live tak le jaane ke liye hai.
