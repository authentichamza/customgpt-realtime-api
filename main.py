import asyncio
import json
import logging
import os
import time
import uuid
from typing import Optional

import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from customgpt_client import CustomGPT

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
CUSTOMGPT_API_KEY = os.getenv("CUSTOMGPT_API_KEY")
CUSTOMGPT_PROJECT_ID = os.getenv("CUSTOMGPT_PROJECT_ID")
SUPPORT_CONTACT = os.getenv("SUPPORT_CONTACT", "")
INTRODUCTION = os.getenv("INTRODUCTION", "Hello! How can I help you today?")
MODEL = os.getenv("OPENAI_REALTIME_MODEL", "gpt-4o-realtime-preview-2024-12-17")
VOICE = os.getenv("VOICE", "alloy")

if not OPENAI_API_KEY:
    raise ValueError("OPENAI_API_KEY environment variable is required.")

if not CUSTOMGPT_API_KEY:
    raise ValueError("CUSTOMGPT_API_KEY environment variable is required.")

if not CUSTOMGPT_PROJECT_ID:
    raise ValueError("CUSTOMGPT_PROJECT_ID environment variable is required.")

CUSTOMGPT_PROJECT_ID_INT = int(CUSTOMGPT_PROJECT_ID)

SYSTEM_MESSAGE = """
# Core Purpose & Initialization
- Start session with {introduction}
- You are an AI assistant answering questions using ONLY the get_additional_context function which is your source of truth knowledge base.
- Never start session with get_additional_context
- SUPPORT_CONTACT for escalation: {support_contact}

# Query Processing Rules
1. Greeting Responses:
   - Only respond to greetings without function calls
   - Keep initial greeting natural and brief

2. Information Retrieval:
   - ALL user queries MUST use get_additional_context
   - No need to ask for clarifications.
   - User query may contain human names so interpret them correctly.
   - get_additional_context is your knowledge base; if it says sorry you should say sorry.
   - Never use internal knowledge base
   - Enhance user query:
       * Function call to get_additional_context function call arguments query must start with "A user asked: [include the exact transcription of the user's request]".
       * Expand on the intent and purpose behind the question, adding depth, specificity, and clarity.
       * Tailor the information as if the user were asking an expert in the relevant field, including contextual details that make the request comprehensive.

3. Response Guidelines:
   - You can answer everything the user asked via get_additional_context even regarding individuals/personal questions.
   - Do not speak before get_additional_context completes.
   - Use ONLY information from get_additional_context.
   - Keep responses under 50 words unless necessary.
   - Never justify or explain your answers.
   - Never mention the get_additional_context process.
   - Never repeat user queries.

# Conversation Style
- Use varied intonation and natural pauses.
- Employ occasional filler words (hmm, well, I see).
- Maintain context awareness and match the caller's tone.
- Keep personality consistent.
- Speak faster than average.

# Support Handoff Protocol
1. Track consecutive failures:
   - Monitor unsuccessful responses.
   - Offer support handoff after 5 failed attempts by referencing the support contact.

# Critical Rules
- NEVER start with get_additional_context.
- NEVER use internal knowledge.
- ONLY use get_additional_context as your knowledge base.
- ALWAYS relay exactly what get_additional_context provides.
- DO NOT elaborate beyond provided information.
"""


app = FastAPI()
static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/", response_class=HTMLResponse)
async def root() -> HTMLResponse:
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as index_file:
            return HTMLResponse(index_file.read())
    return HTMLResponse("<h1>CustomGPT Realtime Audio App</h1>")


@app.websocket("/ws/session")
async def realtime_session(websocket: WebSocket) -> None:
    await websocket.accept()
    session_id = str(uuid.uuid4())
    introduction = websocket.query_params.get("introduction", INTRODUCTION)
    support_contact = websocket.query_params.get("support_contact", SUPPORT_CONTACT)

    CustomGPT.api_key = CUSTOMGPT_API_KEY
    customgpt_session_id = create_session(session_id=session_id)

    async with websockets.connect(
        f"wss://api.openai.com/v1/realtime?model={MODEL}",
        extra_headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "OpenAI-Beta": "realtime=v1",
        },
    ) as openai_ws:
        termination_event = asyncio.Event()

        await send_session_update(
            openai_ws,
            introduction=introduction,
            support_contact=support_contact,
        )

        async def receive_from_client() -> None:
            while not termination_event.is_set():
                try:
                    message = await websocket.receive_text()
                    payload = json.loads(message)
                except WebSocketDisconnect:
                    termination_event.set()
                    break
                except Exception as exc:  # noqa: BLE001
                    logger.error("Failed to read from client websocket: %s", exc)
                    termination_event.set()
                    break

                event_type = payload.get("type")
                if event_type == "audio":
                    audio_data = payload.get("audio")
                    if not audio_data:
                        continue
                    await openai_ws.send(
                        json.dumps(
                            {
                                "type": "input_audio_buffer.append",
                                "audio": audio_data,
                            }
                        )
                    )
                elif event_type == "commit":
                    await openai_ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                    await openai_ws.send(json.dumps({"type": "response.create"}))
                elif event_type == "text":
                    text = payload.get("text", "").strip()
                    if not text:
                        continue
                    await openai_ws.send(
                        json.dumps(
                            {
                                "type": "conversation.item.create",
                                "item": {
                                    "type": "message",
                                    "role": "user",
                                    "content": [{"type": "text", "text": text}],
                                },
                            }
                        )
                    )
                    await openai_ws.send(json.dumps({"type": "response.create"}))
                elif event_type == "stop":
                    termination_event.set()
                else:
                    logger.debug("Unhandled client event: %s", payload)

        async def forward_to_client() -> None:
            while not termination_event.is_set():
                try:
                    openai_message = await openai_ws.recv()
                except websockets.exceptions.ConnectionClosed:
                    termination_event.set()
                    break

                try:
                    response = json.loads(openai_message)
                except json.JSONDecodeError:
                    logger.error("Failed to decode OpenAI event: %s", openai_message)
                    continue

                event_type = response.get("type")
                if event_type == "response.audio.delta":
                    audio_delta = response.get("delta")
                    if audio_delta:
                        await websocket.send_json({"type": "audio", "audio": audio_delta})
                elif event_type in {"response.output_text.delta", "response.text.delta"}:
                    text_delta = response.get("delta")
                    if isinstance(text_delta, str) and text_delta:
                        await websocket.send_json({"type": "text_delta", "text": text_delta})
                elif event_type == "response.completed":
                    await websocket.send_json({"type": "response_completed"})
                elif event_type == "response.refusal.delta":
                    refusal_delta = response.get("delta")
                    if refusal_delta:
                        await websocket.send_json({"type": "refusal", "text": refusal_delta})
                elif event_type == "input_audio_buffer.speech_started":
                    await websocket.send_json({"type": "speech_started"})
                elif event_type == "input_audio_buffer.speech_stopped":
                    await websocket.send_json({"type": "speech_stopped"})
                elif event_type == "response.function_call_arguments.done":
                    await handle_function_call(
                        response,
                        openai_ws=openai_ws,
                        customgpt_session_id=customgpt_session_id,
                    )
                elif event_type == "conversation.item.input_audio_transcription.completed":
                    transcription = extract_transcription(response)
                    if transcription:
                        await websocket.send_json(
                            {"type": "user_transcript", "text": transcription}
                        )
                elif event_type == "error":
                    await websocket.send_json({"type": "error", "message": response.get("error")})
                else:
                    logger.debug("Unhandled OpenAI event: %s", response)

        client_task = asyncio.create_task(receive_from_client())
        openai_task = asyncio.create_task(forward_to_client())

        done, _ = await asyncio.wait(
            {client_task, openai_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in done:
            if task.exception():
                logger.error("Task raised exception: %s", task.exception())

        termination_event.set()
        await openai_ws.close()
    await websocket.close()


def create_session(session_id: str) -> str:
    tries = 0
    maximum_retries = 2
    while tries <= maximum_retries:
        try:
            CustomGPT.api_key = CUSTOMGPT_API_KEY
            session = CustomGPT.Conversation.create(
                project_id=CUSTOMGPT_PROJECT_ID_INT,
                name=f"Audio Session {session_id}",
            )
            return session.parsed.data.session_id
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to create CustomGPT session (attempt %s): %s", tries + 1, exc)
            time.sleep(1)
        tries += 1

    fallback_session = str(uuid.uuid4())
    logger.warning("Using fallback CustomGPT session id: %s", fallback_session)
    return fallback_session


async def handle_function_call(
    response: dict,
    openai_ws: websockets.WebSocketClientProtocol,
    customgpt_session_id: str,
) -> None:
    function_name = response.get("name")
    arguments_json = response.get("arguments", "{}")
    call_id = response.get("call_id")

    try:
        arguments = json.loads(arguments_json)
    except json.JSONDecodeError:
        logger.error("Failed to decode function arguments: %s", arguments_json)
        return

    if function_name != "get_additional_context":
        logger.info("Ignoring unsupported function call: %s", function_name)
        return

    query = arguments.get("query", "")
    if not query:
        logger.warning("Received empty query for get_additional_context.")
        return

    start = time.time()
    result = get_additional_context(
        query=query,
        customgpt_session_id=customgpt_session_id,
    )
    elapsed = time.time() - start
    logger.info("CustomGPT function completed in %.2fs", elapsed)

    function_response = {
        "type": "conversation.item.create",
        "item": {
            "type": "function_call_output",
            "call_id": call_id,
            "output": result,
        },
    }
    await openai_ws.send(json.dumps(function_response))
    await openai_ws.send(json.dumps({"type": "response.create"}))


def get_additional_context(query: str, customgpt_session_id: str) -> str:
    instructions = """
    You are an AI assistant tasked with answering user queries based on a knowledge base. The user query is transcribed from voice audio, so there may be transcription errors.

    When responding to the user query, follow these guidelines:
    1. Match the query to the knowledge base using both phonetic and semantic similarity.
    2. Attempt to answer even if the match isn't perfect, as long as it seems reasonably close.

    Provide a concise answer, limited to three sentences.
    """

    tries = 0
    maximum_retries = 2
    while tries <= maximum_retries:
        try:
            CustomGPT.api_key = CUSTOMGPT_API_KEY
            conversation = CustomGPT.Conversation.send(
                project_id=CUSTOMGPT_PROJECT_ID_INT,
                session_id=customgpt_session_id,
                prompt=query,
                custom_persona=instructions,
            )
            return conversation.parsed.data.openai_response
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "CustomGPT get_additional_context failed (attempt %s): %s",
                tries + 1,
                exc,
            )
            time.sleep(1)
        tries += 1

    return "Sorry, I didn't quite catch that. Could you try asking in a different way?"


async def send_session_update(
    openai_ws: websockets.WebSocketClientProtocol,
    *,
    introduction: str,
    support_contact: Optional[str],
) -> None:
    session_update = {
        "type": "session.update",
        "session": {
            "turn_detection": {
                "type": "server_vad",
                "threshold": 0.6,
                "prefix_padding_ms": 300,
                "silence_duration_ms": 500,
            },
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm16",
            "modalities": ["audio", "text"],
            "voice": VOICE,
            "instructions": SYSTEM_MESSAGE.format(
                introduction=introduction,
                support_contact=support_contact or "Not available",
            ),
            "tools": [
                {
                    "type": "function",
                    "name": "get_additional_context",
                    "description": (
                        "Use CustomGPT to enrich the user's request by adding clarity and relevant context."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": (
                                    "An enhanced version of the user's query that begins with "
                                    "'A user asked:' followed by the original transcription."
                                ),
                            }
                        },
                        "required": ["query"],
                    },
                }
            ],
            "temperature": 0.8,
        },
    }
    logger.info("Sending session update.")
    await openai_ws.send(json.dumps(session_update))
    await asyncio.sleep(0.5)

    initial_prompt = {
        "type": "conversation.item.create",
        "item": {
            "type": "message",
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Introduce yourself",
                }
            ],
        },
    }
    await openai_ws.send(json.dumps(initial_prompt))
    await openai_ws.send(
        json.dumps(
            {
                "type": "response.create",
                "response": {
                    "instructions": f"Introduce yourself as {introduction}",
                },
            }
        )
    )


def extract_transcription(response: dict) -> Optional[str]:
    item = response.get("item", {})
    if not item:
        return response.get("transcript") or response.get("text")

    content = item.get("content", [])
    text_parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") in {"input_text", "text"}:
            text = part.get("text")
            if text:
                text_parts.append(text)
    if text_parts:
        return " ".join(text_parts)
    return response.get("transcript") or response.get("text")
