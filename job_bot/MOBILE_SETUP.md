# JobBot on your phone: setup

Your laptop does all the work (Ollama, job search, tailoring). Your phone is a remote control:
an app installed on the home screen that connects to the laptop from anywhere.

```
 Samsung S26 (JobBot app)  ──Tailscale private network──▶  Laptop: server.py + Ollama
        anywhere: 4G/5G, office Wi-Fi                        at home, on 24/7
```

Nothing is deployed to the internet. Tailscale is a free, encrypted network between your own devices.
Only devices signed in to your Tailscale account can reach the laptop, and the app also needs your access token.

---

## Step 1: Start the server on the laptop (2 min)

Double-click **`start_server.bat`** (or run `python server.py`).
The window shows the access token and a QR code. Keep it open.

Quick test on the same Wi-Fi: on your phone, scan the QR code. JobBot opens in Chrome.

## Step 2: Make it reachable from anywhere with Tailscale (10 min, once)

1. **Laptop:** install Tailscale from <https://tailscale.com/download> (or run `winget install Tailscale.Tailscale`) and sign in (Google login is fine).
2. **Phone:** install **Tailscale** from the Play Store and sign in with the **same account**. Turn it on.
3. In the Tailscale admin page (<https://login.tailscale.com/admin/dns>) turn on **MagicDNS** and **HTTPS Certificates**.
4. **Laptop**, in a terminal:
   ```
   tailscale serve --bg 8000
   ```
   It prints an address like `https://your-laptop.tail1234.ts.net`. That is your app's address, and it works from anywhere.
5. Restart the server (close the window, double-click `start_server.bat` again). The QR code now uses the Tailscale address.

## Step 3: Install the app on the S26 (1 min)

1. Make sure Tailscale is on (phone), then scan the QR code shown on the laptop.
2. JobBot opens in **Chrome** and logs you in automatically.
3. Chrome menu **⋮** → **Install app** (or **Add to Home screen** → Install).
4. JobBot now has its own icon and opens full screen like any app.

> The full "Install app" option needs the HTTPS Tailscale address. Over plain Wi-Fi (`http://10.x.x.x:8000`)
> Chrome only offers a home-screen shortcut, which also works.

## Step 4: Keep the laptop working 24/7 (once)

1. **Start JobBot automatically at login** (hidden, no window):
   ```
   powershell -ExecutionPolicy Bypass -File install_autostart.ps1
   ```
   Undo with `-Remove`. Logs go to `data\server.log`. The access token is in `data\token.txt`.
2. **Ollama** starts at login by default. Check the Ollama icon in the system tray.
3. **Stop the laptop sleeping** while plugged in:
   ```
   powercfg /change standby-timeout-ac 0
   ```
   If you close the lid: Control Panel → Power Options → *Choose what closing the lid does* → **Do nothing** (when plugged in).
4. Windows Update can restart the laptop. Autostart brings JobBot back after you log in.

---

## Using the app

| Tab | What you can do |
|---|---|
| **Home** | Laptop/Ollama status, counters, **Find & tailor new jobs**, **Stop**, and live activity from the laptop |
| **Jobs** | Every job by status. Open one to read the fit analysis, **open the posting**, **download the tailored resume (.docx)**, **copy the cover letter**, edit both, mark Applied / Interview / Offer / Rejected, and give 👍/👎 feedback |
| **Paste a job** | Found a job on LinkedIn/Naukri? Paste the description and the laptop scores and tailors it |
| **Terminal** | Chat directly with your Ollama models. `/help`, `/models`, `/model <name>`, `/clear`. Tick **resume** to give the model your resume as context |
| **Learn** | Lessons the bot proposes from your feedback. **Approve / edit / reject** each one. Nothing changes without your approval. Build your own custom Ollama model with the approved lessons |
| **Settings** | Keywords, locations, sources, minimum score, jobs per run, **automatic search every N hours**, AI model, and your master resume |

### Applying from the phone
Open a job → **Open job posting ↗** → apply on the company site, attaching **Resume .docx** (downloaded to your phone)
and pasting the cover letter (**Copy cover letter**). Then tap **✅ Applied**.

### How "self-learning" works (with your permission)
1. You rate results, write what to improve, edit resumes or letters, and mark interviews or rejections.
2. **Learn → "Learn from feedback"**: the model turns that into short lessons, marked *pending*.
3. You approve, edit or reject each lesson. Approved lessons are added to the prompts from the next run.
4. Optional: **Build custom model** creates an Ollama model (`jobbot`) with the lessons built in.
5. **Export training data** saves your approved edits for real fine-tuning later on a stronger GPU.
   Retraining the model's weights isn't possible on a 4 GB GTX 1650.

The rules against inventing skills or experience are enforced in code and no lesson can turn them off.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "Can't reach your laptop" | Laptop on and awake? Tailscale on (phone and laptop)? Server running (`data\server.log`)? |
| "Ollama off" in the app | Start the Ollama app on the laptop |
| Asked to log in again | Scan the QR code again, or paste the token from `data\token.txt` |
| Lost or leaked the token | Delete `data\token.txt` and restart the server: a new token is created and old devices are logged out |
| No "Install app" in Chrome | Use the `https://…ts.net` address (Step 2.4), not the `http://10…` one |
| A run is slow | Normal on this laptop: about 15 min per tailored job. Close the app; the laptop keeps working and the Home tab shows progress |
