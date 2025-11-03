# CustomGPT Realtime Voice App

This project pairs the OpenAI Realtime API with a CustomGPT knowledge base to deliver a browser-based, full audio/text assistant. It re-creates the realtime experience from `openai-realtime-with-customgpt-poc` without the HeyGen/Twilio stack by streaming microphone audio directly to OpenAI and playing synthesized speech back through the web client.

## Features
- Web audio orb UI that visualizes input and assistant speech in realtime.
- Bidirectional streaming between the browser and OpenAI Realtime via a FastAPI websocket bridge.
- Automatic CustomGPT function calls for every user query, ensuring responses are grounded in your knowledge base.
- Optional typed chat that stays in sync with the audio experience.

## Requirements
- Python 3.11 or newer.
- OpenAI API key with access to the realtime models.
- CustomGPT API key and project ID.
- Modern Chromium-based browser (tested with Chrome 124+) for WebRTC audio capture/playback.

## Environment Variables
Copy `.env.example` to `.env` and supply the required values:

```ini
OPENAI_API_KEY=...
CUSTOMGPT_API_KEY=...
CUSTOMGPT_PROJECT_ID=...
SUPPORT_CONTACT=Optional escalation contact
INTRODUCTION=Optional greeting for the assistant
VOICE=alloy
OPENAI_REALTIME_MODEL=gpt-4o-realtime-preview-2024-12-17
```

> **Note:** `.env` is loaded automatically when the server starts. Keep your secrets out of version control.

## Local Development

1. **Install dependencies**
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

2. **Run the server**
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8000 --reload
   ```

3. **Open the UI**
   Visit `http://localhost:8000/` and click **Start Session**. The browser will request microphone access, stream your audio to OpenAI, and play the assistant’s responses instantly. Type messages in the text input to send synchronous text turns.

## Docker

Build and run the container:

```bash
docker build -t customgpt-realtime .
docker run --rm -p 8000:8000 \
  --env-file .env \
  customgpt-realtime
```

When containerized, the UI remains available at `http://localhost:8000/`. Ensure the machine running the browser can reach the container port and that microphone permissions are granted.

## Structure
- `main.py` – FastAPI app hosting the websocket bridge and CustomGPT integration.
- `static/` – Frontend assets (`index.html`, `styles.css`, `app.js`) powering the audio orb and transcript experience.
- `requirements.txt` – Minimal dependency set for the backend service.

## Troubleshooting
- **Audio not flowing:** Make sure the browser microphone permission is granted and no other app is holding exclusive access to the device.
- **Assistant silent:** Check that the OpenAI key has realtime access and that the model name in `.env` is correct.
- **CustomGPT errors:** Confirm the API key/project ID are valid; the server logs surface CustomGPT call failures for quick diagnosis.

