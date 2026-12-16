# AI Tuition

AI Tuition is a personal tutor for AI and machine learning. It runs on your laptop and you study from your phone. It teaches 106 topics in order, one small step at a time, and remembers where you stopped.

- **Learn:** short lessons, exercises, and answers to your doubts. You can attach code, files and screenshots.
- **Quiz:** pass with 70% to finish a topic and open the next one.
- **Plan:** 7 phases, 33 weeks and 106 topics, with your progress.
- **Videos:** YouTube lessons for each topic, in English and Hindi.
- **Termux help:** copy code from a lesson and run it on an Android phone.

## Tech used

| Part | Built with |
|---|---|
| Server | Python, FastAPI, Uvicorn |
| Database | MySQL 8 |
| Cloud AI model | Claude API (`anthropic`) |
| Local AI model | Ollama with `qwen3:4b-instruct` |
| Phone app | HTML, CSS and JavaScript, installable (PWA) |

## How a lesson works

```mermaid
sequenceDiagram
  participant P as Phone
  participant S as Server
  participant D as MySQL
  participant A as Claude or Ollama
  P->>S: POST /api/chat
  S->>D: Save the question
  S->>D: Read topic, notes, quiz scores, weak areas
  S->>A: Teaching rules + learner context + recent messages
  A-->>S: Answer, a few words at a time
  S-->>P: The same words, as they arrive
  S->>D: Save the answer
```

1. **Memory.** An AI model remembers nothing between requests. Before each answer, the server reads your current topic, last study notes, doubts, quiz scores and weak areas from MySQL and sends them with the question.
2. **Streaming.** The answer arrives as NDJSON, one small JSON line at a time, so you can read while the model writes. A thread does the work, so the answer is saved even if the phone disconnects.
3. **Quiz.** The model must return JSON in a fixed format. The server checks each question, and runs simple code questions in Python to confirm the right answer. Broken questions are dropped.
4. **Progress.** A pass completes the topic, saves the score and starts the next topic.

## How it talks to the AI model

The code is in `tutor.py`. It picks the model in this order:

1. **Claude**, if you saved an API key.
2. **The local model in Ollama**, if there is no key or Claude fails before it starts answering. After an error, Claude is tried again later.

### Local model (Ollama)

[Ollama](https://ollama.com) runs the model on your laptop and listens on `http://127.0.0.1:11434`.

- `GET /api/tags` checks that Ollama is running and has the model.
- `POST /api/chat` sends the teaching rules, the learner context and the last 6 messages, with `"stream": true`. Ollama returns one JSON line for each piece of the answer.
- For a quiz, the request also has the JSON format the answer must follow.
- The Stop button closes the connection, and Ollama stops writing.

Change these in `data/settings.json`, then restart:

| Setting | Default | What it does |
|---|---|---|
| `local_model` | `qwen3:4b-instruct` | Any chat model you have in Ollama |
| `ollama_url` | `http://127.0.0.1:11434` | Where Ollama runs |
| `local_ctx` | `6144` | How much text the model can read at once, in tokens |
| `local_gpu_layers` | `99` | Layers on the graphics card. Use `0` for the processor only. |

The local model is free and private, but slower. It teaches less well than Claude and cannot see images.

### Claude

The server streams from the Claude API and uses prompt caching, so repeated text costs less. Choose the model and effort in **More → Tutor**. Claude needs an API key with credit from [platform.claude.com](https://platform.claude.com).

## Set up on a laptop

These steps are for Windows. You need Python 3.10 or newer, MySQL 8, and either Ollama or a Claude API key.

**1. Get the code**

```powershell
git clone -b email-hr-referrals-inbox https://github.com/abhishekbhadoriya421/AI-Projects.git
cd AI-Projects\tuition_bot
pip install -r requirements.txt
```

**2. Get the local model.** Skip this if you will use only Claude.

```powershell
ollama pull qwen3:4b-instruct
```

**3. Create the database**

```powershell
python setup_db.py
```

It asks for your MySQL root password and uses it once. It creates the database `tuition`, loads the 106 topics, and adds a user `tutor` that can open only this database.

**4. Start it**

```powershell
python server.py
```

Then double-click `show_login.bat` for your access key. On the laptop, open `http://localhost:8400/#login=<key>`.

**5. Choose your settings** under **More**:

- Add your Claude API key, if you have one.
- In **Quizzes**, turn off "Add skills to my resume when I pass a quiz". It needs a separate resume service that is not part of this project.
- Set **Where I code** to phone, laptop or both.

**Start with Windows (optional):** `powershell -ExecutionPolicy Bypass -File install_autostart.ps1`. Add `-Remove` to undo it.

## Open it on a phone

1. Install [Tailscale](https://tailscale.com) on the laptop and the phone, and sign in with the same account.
2. Run this once on the laptop. It survives restarts:

   ```powershell
   tailscale serve --bg --https=8700 http://127.0.0.1:8400
   ```

3. Double-click `show_login.bat` and scan the QR code with the phone.
4. In Chrome, open menu ⋮ → **Install app**.

The laptop must be on and the server must be running.

## Database

| Table | What it holds |
|---|---|
| `study_plan` | The 106 topics and their status |
| `daily_logs` | What you studied each day, doubts and minutes |
| `quiz_scores` | Scores, questions, answers and weak areas |
| `chat_messages` | The chat with the tutor |
| `skills_earned` | Skills from passed quizzes |
| `topic_videos` | Videos for each topic |

The teacher's memory comes from these tables and four views: `v_current_topic`, `v_progress`, `v_recent_quizzes` and `v_phase_progress`.

## Privacy

- The server listens only on `127.0.0.1`. The phone reaches it through Tailscale.
- Each request needs the access key. After 20 wrong keys, a device is locked out for 15 minutes.
- The Claude key, MySQL password and access key are encrypted with your Windows account. Git ignores the `data/` folder.
- With the local model, your chat stays on the laptop. With Claude, your questions and study context go to Anthropic.

## Files

```text
server.py                API, login, streaming, background work (port 8400)
tutor.py                 Claude and Ollama calls, teaching rules, quizzes
db.py                    MySQL setup and queries
videos.py                finds and ranks YouTube lessons
chat_files.py            reads attached files
config.py                settings and encrypted secrets
security.py              encryption, device checks, lockout
setup_db.py              creates the database
sql/schema.sql           tables and views
sql/seed_roadmap.sql     the 106 topics
web/                     phone app
```
