# JobBot on your phone: setup and guide

Your laptop does all the work (Ollama, MySQL, job search, applying). Your phone is the remote
control: an app on the home screen that reaches the laptop from anywhere through Tailscale.

```
 Samsung S26 (JobBot app / Termux)  ──Tailscale──▶  Laptop: server.py + Ollama + MySQL
        anywhere: 4G/5G, any Wi-Fi                     at home, on 24/7
```

Nothing is deployed to the internet. Only your Tailscale devices can reach the laptop, and
every request also needs your access token (`data\token.txt`).

**Your app address:** `https://abhisek.taila8570e.ts.net`
(If you rename the laptop in Tailscale, run `tailscale serve reset` then `tailscale serve --bg 8000`,
and reinstall the app from the new address.)

---

## 1. One-time setup on the laptop

1. Install the new requirements:
   ```
   pip install -r requirements.txt
   python -m playwright install chromium
   ```
2. Start the server: double-click **`start_server.bat`**. It shows the QR code and the login link.
3. **Database:** open the app. The first time, it asks for your **MySQL root password** once and
   creates a database `jobbot` with its own MySQL user. The root password is not saved.
   (Or on the laptop: `python setup_db.py`.) Your old jobs, feedback and lessons are imported.
4. **Keep it running 24/7:** `powershell -ExecutionPolicy Bypass -File install_autostart.ps1`
   (starts hidden at every login, logs in `data\server.log`) and stop the laptop sleeping when plugged in:
   `powercfg /change standby-timeout-ac 0`.

## 2. On the phone

1. Tailscale app **on**, then open `https://abhisek.taila8570e.ts.net/?token=…` (scan the QR code).
2. Chrome menu **⋮ → Install app**.

---

## What JobBot does now

### Automatic search every 5 hours
Searches the job sites, skips jobs you've already seen, and for **every new job** writes:
- a **summary** of the job (role, stack, seniority, location, salary if given)
- a **fit score** and your **shortlist chance** (with the reason)
- the **resume changes** that would make your resume fit that job, using only facts you already have
- the **skills** you'd need to learn for it

Jobs that ask for far more experience than you have (3+ years more, set in Settings) are skipped
without using the AI. The best matches get a tailored resume (PDF + DOCX) and cover letter.
Home shows **Latest results** after every run. Change the interval in Settings (0 = off).

### Apply for you, only with your permission
- **One job:** open it → **📤 Apply for me**.
- **Bulk:** Jobs → **☑ Select** → tick jobs → **📤 Apply**.

A sheet shows exactly what will be sent (name, email, phone, LinkedIn, tailored resume, cover letter)
and nothing happens until you tick **"I give JobBot permission…"**. Then for each job the laptop opens
the application form in a hidden browser and fills it.

| Mode | What happens |
|---|---|
| **Show me each form first** (default) | It fills the form and stops. You see a screenshot and tap **✅ Submit application**. |
| **Submit directly** | It fills and submits. |

It never solves CAPTCHAs, never logs in to LinkedIn/Naukri/Workday, and never invents answers.
Questions it can't answer honestly come back as **🙋 needs you**: type the answers in the app (it can
remember them for next time) and it fills the form again, or tap **Open form ↗** and finish yourself.
At most 15 applications are submitted per day (Settings).

**Before your first bulk apply:** Settings → **Apply profile**: notice period, expected salary, and
common answers such as `sponsorship = No`, `relocate = Yes`.

### Skills to study
The **Skills** tab counts the skills recent jobs ask for that your resume doesn't have (weighted toward
jobs you nearly match) and, once a day, writes a study plan: what to start with, a small project that
builds on your existing projects, and roughly how many hours.

### Everything is saved in MySQL
Database `jobbot`: `jobs` (every job with its analysis), `job_events` (each job's history: found,
scored, tailored, approved, submitted…), `runs`, `logs` (every log line of every run), `applications`,
`feedback`, `lessons`, `skill_reports`, `train_runs`. In the app: **More → History & logs**, and the
**History** tab on each job.

### jobbot-mini: a model trained on this laptop
**More → My mini model.** A small model (SmolLM2-360M) **fine-tuned on your GTX 1650** from the big
model's analyses of your jobs, leaving out scores you marked 👎. It rates a job in about a second, so
once you switch it on it **pre-screens** new jobs and the big model only analyses the promising ones.
- Needs 40 analysed jobs (the automatic search collects them in a day or two).
- Only trains when you press **Train** and confirm. It downloads the base model once (~0.7 GB) and
  takes about 10–40 minutes; Ollama is paused on the GPU meanwhile.
- After training you see how close it is to the big model on jobs it hasn't seen. You decide whether
  to switch pre-screening on.

The other learning (👍/👎, edits → lessons you approve) works as before in **More → Learning**.

---

## Coding from your phone

### Option A: the Code tab (no Termux needed)
- **📁 Files:** browse the project, open a file in the editor (syntax highlighting), **💾 Save**
  straight to the laptop, create / rename / delete files, **▶ Run** a Python file.
- **⌨️ Shell:** run commands on the laptop in the project folder (PowerShell, Git Bash or cmd):
  `git status`, `git add -A; git commit -m "msg"; git push`, `pip install …`, `python main.py test`.
  No interactive prompts.
- **↻ Restart server** after you change the server's code; the app reconnects by itself.

For safety the Code tab only works through Tailscale (the `https://…ts.net` address) or on the laptop,
never over plain Wi-Fi. Turn it off with `ide: enabled: false` in `config.yaml`.

### Option B: Termux
Same project, from the phone's terminal. In Termux:
```
pkg install python
```
Copy `termux/jobbot.py` to the phone (open it in the Code tab and copy it, or `git clone` your repo),
then:
```
python jobbot.py login http://100.84.239.121:8000 <your token>
python jobbot.py status
python jobbot.py chat                 # talk to your Ollama model
python jobbot.py run                  # start a job search and follow the log
python jobbot.py jobs applying
python jobbot.py sh "git status"      # any command, runs on the laptop
python jobbot.py edit agent.py        # opens in nano, saves back to the laptop
python jobbot.py pull config.yaml / push file.py
```
Use the laptop's Tailscale IP (`100.84.239.121`) in Termux: its DNS doesn't always resolve
`*.ts.net` names. The Tailscale app must be on.

To run git on the phone itself instead: `pkg install git`, `git clone` your GitHub repo, edit, push,
then **Shell → git pull** on the laptop.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "Can't reach your laptop" | Laptop on and awake? Tailscale on (both)? Server running (`data\server.log`)? |
| App opens the database setup | MySQL not set up yet, or the `MySQL94` service is stopped (Windows Services) |
| "Ollama off" | Start the Ollama app on the laptop |
| Asked to log in again | Scan the QR code again, or paste the token from `data\token.txt` |
| Lost or leaked the token | Delete `data\token.txt` and restart the server: a new token, old devices logged out |
| Code tab says "only through Tailscale" | Open the app from the `https://…ts.net` address, not the Wi-Fi `http://10…` one |
| An application keeps "needing you" | The form has a CAPTCHA, a login or custom widgets: tap **Open form ↗** and finish it yourself |
| A run is slow | Normal on this laptop: about 30 s per analysed job, a few minutes per tailored job |
