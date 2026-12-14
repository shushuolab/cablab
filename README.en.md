<p align="center">
  <img src="frontend/public/logo.png" width="72" height="72" alt="CabLab logo" />
</p>

<h1 align="center">CabLab Community Edition</h1>

<p align="center"><a href="README.md">简体中文</a></p>

<p align="center"><strong>A self-hosted AI learning app built around flashcards</strong></p>

<p align="center">
  Turn a learning goal or study material into flashcards you can practice and review.<br />
  Get AI explanations, test your recall, and review each concept on a schedule based on how well you know it.
</p>

<p align="center">
  <a href="#memory-cards">Flashcards</a> ·
  <a href="#learning-scenes">Ways to learn</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#quick-start">Deploy with Docker</a>
</p>

<p align="center">
  <a href="docs/media/memory-cards-ai-banner-en.png"><img src="docs/media/memory-cards-ai-banner-en.png" width="1100" alt="The two sides of a CabLab flashcard connect recall practice, AI feedback, and scheduled review." /></a>
</p>

<a id="memory-cards"></a>

## How flashcards work

CabLab organizes learning around individual concepts. **Each card has a question side for practice and an explanation side for study. You can ask the AI follow-up questions about that card.** You can practice the same concept with different questions and keep the related cards and conversations.

| Step | What you do |
| --- | --- |
| Understand | Flip to the explanation side for key points, examples, and diagrams. Ask the AI about anything you still find unclear. |
| Recall | Try to answer on the question side before seeing feedback. |
| Review | Return to the card at intervals based on your answers and how well you remember the concept. |

The AI helps organize material, explain concepts, ask follow-up questions, and give feedback on answers. Review scheduling uses your practice history and estimated memory strength.

<a id="learning-scenes"></a>

## Ways to learn

Use the same learning goals and concepts across flashcards, lessons, conversations, and debates.

<p align="center">
  <a href="docs/media/learning-scenes-en.png"><img src="docs/media/learning-scenes-en.png" width="1100" alt="Five ways to learn with CabLab: flashcard practice, audio lessons, voice conversations, illustrated lessons, and debates." /></a>
</p>

| Mode | What you can do |
| --- | --- |
| Flashcard practice | Study explanations, answer questions from memory, and review cards. |
| Audio lessons | Listen to a lesson while commuting, walking, or doing chores. |
| Voice conversations | Explain a concept aloud, ask questions, and work through your thinking with the AI. |
| Illustrated lessons | Follow diagrams and narration to understand a structure, relationship, or process. |
| AI debates | Pick a side, make your case, and review your score and feedback. |

## Start with a goal or your own material

Describe what you want to learn in a sentence or upload material you already have. CabLab breaks it down into concepts that you can study through flashcards, practice questions, reviews, and lessons.

| Your goal | How CabLab helps |
| --- | --- |
| Learn a new subject | Discuss your goal and how deeply you want to study it, then organize it into chapters and concepts. |
| Study from your own material | Upload a PDF, Word, Excel, or plain-text file and build a study plan around it. |
| Work through weak areas | Answer scenario-based questions, read the feedback, ask follow-up questions, and review based on your answers. |
| Track your progress | Check your mastery, study history, and summaries to see where to focus next. |

<a id="screenshots"></a>

## Screenshots

The app interface, screenshots, and video captions are in Chinese. Click any screenshot to open it at full size.

<table>
  <tr>
    <th>Study a card and ask questions</th>
    <th>See what needs review</th>
    <th>Follow an illustrated lesson</th>
  </tr>
  <tr>
    <td align="center" valign="top"><a href="docs/media/memory-card-example.jpg"><img src="docs/media/memory-card-example.jpg" width="199" alt="A flashcard explains borrow and lend with example sentences and a way to ask follow-up questions." /></a></td>
    <td align="center" valign="top"><a href="docs/media/learning-summary.png"><img src="docs/media/learning-summary.png" width="172" alt="A study summary shows performance by concept, mastery, and what to review next." /></a></td>
    <td align="center" valign="top"><a href="docs/media/illustrated-lesson.png"><img src="docs/media/illustrated-lesson.png" width="236" alt="An illustrated lesson explains lighting and positioning for a portrait taken by a window." /></a></td>
  </tr>
  <tr>
    <th>Listen to an audio lesson</th>
    <th>Debate with the AI</th>
    <th>Explain what you know aloud</th>
  </tr>
  <tr>
    <td align="center" valign="top"><a href="docs/media/audio-lesson.png"><img src="docs/media/audio-lesson.png" width="236" alt="Audio lesson playback with a synchronized transcript." /></a></td>
    <td align="center" valign="top"><a href="docs/media/debate-stage.png"><img src="docs/media/debate-stage.png" width="236" alt="The learner and AI take opposing sides in a scored debate with a recap." /></a></td>
    <td align="center" valign="top"><a href="docs/media/voice-dialogue.png"><img src="docs/media/voice-dialogue.png" width="205" alt="The learner holds a button to talk through a concept with the AI." /></a></td>
  </tr>
</table>

<details>
  <summary>More screenshots of goal planning, lesson Q&amp;A, and a landscape diagram</summary>
  <p>Plan a learning goal through conversation or ask questions about the lesson you’re listening to.</p>
  <p><a href="docs/media/goal-planning.png"><img src="docs/media/goal-planning.png" width="236" alt="A conversation for planning a learning goal." /></a> <a href="docs/media/lesson-questions.png"><img src="docs/media/lesson-questions.png" width="236" alt="A learner asks a follow-up question about the current lesson." /></a></p>
  <p><a href="docs/media/illustrated-board.png"><img src="docs/media/illustrated-board.png" alt="A landscape diagram compares portrait lighting when facing toward and away from a window." width="960" /></a></p>
</details>

## 35-second overview

The overview introduces flashcards and shows examples of all five ways to learn.

<a href="docs/media/cablab-overview.mp4">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/media/overview-poster.png" />
    <img src="docs/media/overview.gif" alt="A 35-second overview of flashcards, audio lessons, voice conversations, illustrated lessons, and debates." width="960" />
  </picture>
</a>

<p align="center">
  <a href="docs/media/cablab-overview.mp4"><strong>▶ Watch the 35-second overview</strong></a>
  · Silent, with Chinese captions<br />
  <sub>Diagrams and screenshots edited into a short demo. Generation times vary.</sub>
</p>

Your instance stores user accounts and learning history. Learner accounts can use all enabled learning features. The instance operator configures AI generation, web search, and voice services, and pays the providers for usage. CabLab sends the material needed for each feature to the configured service.

<a id="quick-start"></a>

## Quick start

To self-host CabLab, you need Git, Docker with Compose v2, and an AI model provider. The first build downloads the dependencies. If you already have the Community Edition APK and an instance address, go to [Connect the Android app](#connect-android).

### 1. Clone the source and configure models

```sh
git clone https://github.com/shushuolab/cablab.git
cd cablab
./scripts/setup.sh
```

The setup script creates `.env` and instance secrets from [`.env.example`](.env.example). Rerunning it preserves your existing `.env`. For a first study session, fill in your endpoint, API key, text model, and embedding model. The following example uses an Alibaba Cloud Model Studio workspace in Beijing. Replace the workspace ID and API key with your own values.

```dotenv
AI_BASE_URL=https://YOUR_WORKSPACE_ID.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
AI_API_KEY=YOUR_DASHSCOPE_API_KEY
AI_TEXT_MODEL=qwen3.8-flash
AI_EMBEDDING_MODEL=text-embedding-v4
```

Goal planning needs a text model. Practice questions also need an embedding model that returns 2,048 dimensions. When the endpoint and key have access to the image and speech models in the template, those features share the same settings. See [Configure your model providers](#configure-your-model-providers) for other providers.

### 2. Start the instance and create an account

```sh
docker compose up -d --build --wait
docker compose ps
docker compose exec api python -m app.manage create-user learner
```

Choose a password of at least eight characters for `learner` when prompted. On the deployment host, check API readiness at <http://localhost:8080/api/v1/health>.

Administrators create accounts by default. To enable self-registration, set `REGISTRATION_ENABLED=true` in `.env`. After changing model settings or the registration switch, run `docker compose up -d --no-deps --force-recreate api`.

<a id="connect-android"></a>

### 3. Connect the Android app

Your phone needs an HTTPS address it can reach with a trusted certificate. By default, Compose listens on `127.0.0.1:8080` on the deployment host. Proxy that port over HTTPS using the same address for the frontend, API, and WebSockets. If you change `WEB_PORT`, update the proxy target as well.

For example, with Caddy on the deployment host, point your domain at the host, allow inbound traffic on ports 80 and 443, and add the following block to your `Caddyfile`. Replace the example domain with your own, then reload Caddy. [Caddy reverse proxy guide](https://caddyserver.com/docs/quick-starts/reverse-proxy)

```caddyfile
learn.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

Install the Community Edition APK from the [releases page](https://github.com/shushuolab/cablab/releases) when one is supplied, or [build it yourself](#android-app). On the instance setup screen, enter `https://learn.example.com`, tap 「保存并继续」 (Save and continue), and sign in with the account from step 2.

On the app home screen, tap 「创建学习目标」 (Create a learning goal) and enter a topic such as Python lists and loops. Follow the prompts to confirm your goal and practice settings, then tap 「开始学习」 (Start learning) on the home screen to generate your first question. Generation time depends on the model service.

Both Docker deployments and local development read `.env` in the repository root. See [`.env.example`](.env.example) for the template. Environment variables set on the process take precedence over the file. Docker Compose sets the API database URL to connect to the `db` container. Local development uses `DATABASE_URL` from your configuration.

## Configure your model providers

Set the following values in `.env` before the first start.

| Setting | Purpose |
| --- | --- |
| `AI_BASE_URL` | An OpenAI-compatible endpoint reachable from the API container, usually ending in `/v1`. |
| `AI_API_KEY` | The provider’s API key. Leave it empty for a local endpoint that allows unauthenticated access. |
| `AI_TEXT_MODEL` | The provider’s model ID for planning, exercises, cards, and conversations. |
| `AI_EMBEDDING_MODEL` | A model that returns 2,048-dimensional embeddings for question deduplication and retrieval from study materials. |
| `AI_IMAGE_MODEL` | The model ID to use if you enable image generation. |

The text model must support structured outputs and tool calling. Goal planning, question generation, grading, conversations, and background summaries all use `AI_TEXT_MODEL`. OpenAI-compatible endpoints use standard chat parameters. For a dedicated Model Studio workspace endpoint or a compatible gateway, set `AI_DASHSCOPE_EXTENSIONS=true` if you need to pass Model Studio reasoning or web search parameters.

To use separate providers, add `AI_EMBEDDING_BASE_URL` and `AI_EMBEDDING_API_KEY` for embeddings, or `AI_IMAGE_BASE_URL` and `AI_IMAGE_API_KEY` for images, to `.env`. Requests to each dedicated endpoint use its own key.

The Community Edition has no built-in action rate limit, active lesson limit, limit on concurrent jobs across tasks, or total model-call quota per generation request. Duplicate requests are handled idempotently, and a given generation task runs one job at a time. Cancellation, ownership checks, timeouts, model loop termination, and output validation still apply. External providers may impose their own limits.

Voice input uses Alibaba Cloud Model Studio’s `qwen-audio-3.1-asr-flash-streaming`. Voice conversations use `qwen-audio-3.1-tts-flash` for playback, and lessons use `qwen-audio-3.1-tts-plus` for narration. When your text model also uses Model Studio, voice defaults to the same `AI_API_KEY` and region. With a different text provider, set `VOICE_MODEL_BASE_URL` and `VOICE_MODEL_API_KEY` to supply the voice service with its own credentials. Voice requests use WebSockets.

Set `VOICE_DEFAULT` to choose the shared voice for conversations and for on-demand and scheduled lessons. It defaults to `xunanchuan_v3.1`. Existing configurations can still use `LESSON_RESERVED_VOICE`, with `VOICE_DEFAULT` taking precedence within the same configuration source. Choose a voice supported by both speech synthesis models. To apply changes, restart the local backend or run `docker compose up -d --no-deps --force-recreate api`. Existing lesson audio retains its original voice. See [`.env.example`](.env.example) for additional options.

Configure web tools as needed. Model Studio MCP search and webpage retrieval use `DASHSCOPE_MCP_API_KEY`. Zhihu search uses `ZHIHU_ACCESS_SECRET`. The API process runs file processing and material search jobs from the database queue.

## Accounts and backups

Users can change their passwords under Settings → Account & Security. Administrators can reset an account’s password on the host running Docker Compose.

```sh
docker compose exec api python -m app.manage reset-password learner
```

An instance backup includes `.env`, the database, and uploaded files. These commands pause writes while taking the backup. Store the backup securely because it contains account data and service credentials.

```sh
mkdir -m 700 -p backup
docker compose stop web api
docker compose exec -T db pg_dump -U cablab -d cablab_community -Fc > backup/database.dump
docker compose run --rm --no-deps -T api tar -czf - -C /app/storage . > backup/storage.tar.gz
cp -p .env backup/instance.env
docker compose up -d
```

To restore to a fresh instance, copy the backed-up `instance.env` to `.env` in the repository root, then run the commands below.

```sh
docker compose up -d --wait db
docker compose exec -T db pg_restore -U cablab -d cablab_community --exit-on-error < backup/database.dump
docker compose run --rm --no-deps -T api tar -xzf - -C /app/storage < backup/storage.tar.gz
docker compose up -d --build
```

The Community Edition uses a single initial migration, `0001`, to create the current schema. A new installation uses fresh database and storage volumes, and the API applies the migration at startup.

## Local development and Android

The backend uses Python 3.12, PostgreSQL 16, and pgvector. The frontend uses Node.js 22. Set up a separate development database and run these commands from the repository root.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
./scripts/setup.sh
# Configure DATABASE_URL and the model settings in the root .env file.
(cd backend && alembic upgrade head && python -m app.manage create-user learner)
(cd frontend && npm ci)
./start-dev.sh
```

Use a `DATABASE_URL` of the form `postgresql+asyncpg://user:password@host:port/database`. In development, the API runs on port 8000 and the frontend on port 5173.

<a id="android-app"></a>

### Build the Android APK

Install Node.js 22, JDK 21, and Android SDK Platform 36. Accept the Android SDK licenses and set `ANDROID_HOME` to your SDK directory. If you have a local `frontend/capacitor.config.local.json`, move it aside before syncing so the APK uses the bundled frontend.

```sh
(cd frontend && npm ci && npm run build && npx cap sync android)
(cd frontend/android && ./gradlew :app:assembleDebug)
```

The APK is at `frontend/android/app/build/outputs/apk/debug/app-debug.apk`. Copy it to your phone and install it, or run `scripts/install-android.sh --skip-build` from the repository root with a device connected via ADB. On first launch, enter the HTTPS address of your self-hosted frontend and sign in with an account from that instance.

The Community Edition uses the application ID `cn.cablab.community` and builds a debug APK. Android build tools create and use a local debug signing key. Use the same key for subsequent builds so you can update an existing installation and keep its data.

The current Community Edition version is `1.0.0`. Operators build and distribute APK updates themselves. The app has no built-in update checks or forced upgrades.

## License

CabLab Community Edition’s original code is licensed under the [GNU Affero General Public License, version 3 only](LICENSE) (`AGPL-3.0-only`). The license permits use, modification, distribution, and commercial use under its terms. The software is provided as is, without warranty. Third-party software and fonts retain their own licenses and copyright notices. See [NOTICE](NOTICE) and the Open Source Licenses screen under About in the app.

The source repository is [shushuolab/cablab](https://github.com/shushuolab/cablab). When distributing a web build, Docker image, or APK, provide the complete corresponding source for that version, including the scripts, dependencies, and source needed to build and install it. Preserve the applicable notices. The source, build configuration, and dependency versions should match the artifacts you publish.

The source link for the web build and APK is defined in [`frontend/config/legal.ts`](frontend/config/legal.ts). Rebuild the web frontend and APK after changing the link. If you run a modified version as a network service, give users access to its corresponding source through that link. Verify that users can access your published source.

The API container includes project license and Python dependency notices under `/app/legal/`. The web build and APK bundle their notices for offline reading. System dependency notices are under `/usr/share/doc/` inside the image.

Include scripts required to build, install, and run the software with the corresponding source. Local emulators and manual acceptance tools can stay local. Keep instance secrets, databases, and user data private.
