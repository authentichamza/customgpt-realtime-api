const SAMPLE_RATE = 24000;
const ORB_MIN_SCALE = 0.9;
const ORB_MAX_SCALE = 1.25;

const orb = document.getElementById("audio-orb");
const statusText = document.getElementById("status-text");
const startButton = document.getElementById("start-button");
const stopButton = document.getElementById("stop-button");
const muteButton = document.getElementById("mute-button");
const transcriptEl = document.getElementById("transcript");
const textForm = document.getElementById("text-form");
const textInput = document.getElementById("text-input");
const textSendButton = document.getElementById("text-send");

let socket = null;
let audioContext = null;
let mediaStream = null;
let microphoneSource = null;
let processorNode = null;
let isMuted = false;
let isConnected = false;
let playbackQueue = [];
let playbackBusy = false;
let assistantBuffer = "";
let assistantMessageEl = null;
const activeSources = new Set();

startButton.addEventListener("click", () => {
  startSession().catch((error) => {
    console.error(error);
    updateStatus("Failed to start session.");
    setOrbState("idle");
    resetControls();
  });
});

stopButton.addEventListener("click", () => {
  stopSession().catch((error) => console.error("Failed to stop session", error));
});

muteButton.addEventListener("click", () => {
  isMuted = !isMuted;
  muteButton.textContent = isMuted ? "Unmute" : "Mute";
  muteButton.classList.toggle("secondary", !isMuted);
  muteButton.classList.toggle("primary", isMuted);
  updateStatus(isMuted ? "Microphone muted" : "Microphone live");
  if (!isMuted) {
    setOrbState("listening");
  } else {
    orb.style.setProperty("--orb-scale", "1");
    setOrbState("idle");
  }
});

textForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  const text = textInput.value.trim();
  if (!text) return;
  appendTranscript("You", text);
  socket.send(JSON.stringify({ type: "text", text }));
  textInput.value = "";
});

function updateStatus(message) {
  statusText.textContent = message;
}

function setOrbState(state) {
  orb.classList.remove("idle", "listening", "talking");
  orb.classList.add(state);
}

function animateOrbFromRms(rms) {
  const scale = Math.min(ORB_MAX_SCALE, Math.max(ORB_MIN_SCALE, 1 + rms * 1.8));
  orb.style.setProperty("--orb-scale", scale.toFixed(3));
}

function resetControls() {
  startButton.disabled = false;
  stopButton.disabled = true;
  muteButton.disabled = true;
  muteButton.textContent = "Mute";
  muteButton.classList.remove("primary");
  muteButton.classList.add("secondary");
  textSendButton.disabled = true;
}

function enableActiveControls() {
  startButton.disabled = true;
  stopButton.disabled = false;
  muteButton.disabled = false;
  textSendButton.disabled = false;
}

async function startSession() {
  if (isConnected) return;
  updateStatus("Connecting…");
  setOrbState("idle");
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  const url = `${protocol}://${window.location.host}/ws/session`;
  socket = new WebSocket(url);

  socket.addEventListener("open", async () => {
    try {
      await initialiseAudio();
      isConnected = true;
      enableActiveControls();
      setOrbState("listening");
      updateStatus("Session live. Say something!");
    } catch (error) {
      console.error("Microphone setup failed", error);
      updateStatus("Could not access microphone. Check permissions.");
      stopSession();
    }
  });

  socket.addEventListener("close", () => {
    if (isConnected) {
      updateStatus("Session ended.");
    }
    cleanupAudio();
    resetControls();
    setOrbState("idle");
    isConnected = false;
  });

  socket.addEventListener("error", (error) => {
    console.error("WebSocket error", error);
    updateStatus("Connection error.");
  });

  socket.addEventListener("message", (event) => {
    const payload = JSON.parse(event.data);
    handleServerEvent(payload);
  });
}

async function stopSession() {
  if (!socket) {
    cleanupAudio();
    resetControls();
    setOrbState("idle");
    return;
  }
  try {
    socket.send(JSON.stringify({ type: "stop" }));
  } catch (error) {
    console.warn("Failed to send stop event", error);
  }
  socket.close();
  cleanupAudio();
  resetControls();
  setOrbState("idle");
  updateStatus("Session closed.");
  isConnected = false;
}

async function initialiseAudio() {
  audioContext = new (window.AudioContext || window.webkitAudioContext)({
    sampleRate: SAMPLE_RATE,
  });
  await audioContext.resume();

  mediaStream = await navigator.mediaDevices.getUserMedia({
    audio: {
      echoCancellation: true,
      noiseSuppression: true,
      channelCount: 1,
    },
  });

  microphoneSource = audioContext.createMediaStreamSource(mediaStream);
  processorNode = audioContext.createScriptProcessor(2048, 1, 1);
  microphoneSource.connect(processorNode);
  processorNode.connect(audioContext.destination);

  processorNode.onaudioprocess = (event) => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    const input = event.inputBuffer.getChannelData(0);
    const rms = Math.sqrt(input.reduce((sum, sample) => sum + sample * sample, 0) / input.length);
    if (!isMuted) {
      animateOrbFromRms(rms);
      setOrbState("listening");
      const pcm16 = floatTo16BitPCM(input);
      const base64Audio = arrayBufferToBase64(pcm16.buffer);
      socket.send(JSON.stringify({ type: "audio", audio: base64Audio }));
    } else {
      orb.style.setProperty("--orb-scale", "1");
    }
  };
}

function cleanupAudio() {
  if (processorNode) {
    processorNode.disconnect();
    processorNode.onaudioprocess = null;
    processorNode = null;
  }
  if (microphoneSource) {
    microphoneSource.disconnect();
    microphoneSource = null;
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop());
    mediaStream = null;
  }
  if (audioContext) {
    audioContext.close();
    audioContext = null;
  }
  playbackQueue = [];
  assistantBuffer = "";
  assistantMessageEl = null;
  activeSources.forEach((source) => source.stop());
  activeSources.clear();
}

function handleServerEvent(payload) {
  switch (payload.type) {
    case "audio":
      if (payload.audio) {
        playbackQueue.push(payload.audio);
        pumpPlaybackQueue();
      }
      break;
    case "text_delta":
      if (typeof payload.text === "string") {
        updateAssistantTranscript(payload.text);
      }
      break;
    case "user_transcript":
      if (typeof payload.text === "string" && payload.text.trim().length > 0) {
        appendTranscript("You", payload.text.trim());
      }
      break;
    case "response_completed":
      finalizeAssistantTranscript();
      setOrbState(isMuted ? "idle" : "listening");
      break;
    case "speech_started":
      setOrbState("listening");
      updateStatus("Listening…");
      break;
    case "speech_stopped":
      updateStatus("Processing…");
      break;
    case "error":
      updateStatus(payload.message || "Server error");
      break;
    case "refusal":
      updateAssistantTranscript(payload.text ?? "Sorry, I cannot comply with that request.");
      finalizeAssistantTranscript();
      break;
    default:
      break;
  }
}

function pumpPlaybackQueue() {
  if (!audioContext || playbackBusy || playbackQueue.length === 0) return;
  playbackBusy = true;
  const base64Chunk = playbackQueue.shift();
  try {
    const buffer = base64ToArrayBuffer(base64Chunk);
    const pcm = new Int16Array(buffer);
    const audioBuffer = audioContext.createBuffer(1, pcm.length, SAMPLE_RATE);
    const channelData = audioBuffer.getChannelData(0);
    for (let i = 0; i < pcm.length; i += 1) {
      channelData[i] = pcm[i] / 32768;
    }
    const source = audioContext.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(audioContext.destination);
    source.start();
    activeSources.add(source);
    setOrbState("talking");
    updateStatus("Assistant speaking…");
    source.onended = () => {
      activeSources.delete(source);
      playbackBusy = false;
      if (playbackQueue.length === 0) {
        setOrbState(isMuted ? "idle" : "listening");
        updateStatus("Listening…");
      }
      pumpPlaybackQueue();
    };
  } catch (error) {
    console.error("Failed to play audio", error);
    playbackBusy = false;
    pumpPlaybackQueue();
  }
}

function appendTranscript(label, text) {
  const wrapper = document.createElement("div");
  wrapper.className = `message ${label === "Assistant" ? "assistant" : "user"}`;

  const labelEl = document.createElement("div");
  labelEl.className = "label";
  labelEl.textContent = label;

  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = text;

  wrapper.appendChild(labelEl);
  wrapper.appendChild(bubble);
  transcriptEl.appendChild(wrapper);
  transcriptEl.scrollTop = transcriptEl.scrollHeight;
  return wrapper;
}

function updateAssistantTranscript(delta) {
  if (!assistantMessageEl) {
    assistantMessageEl = appendTranscript("Assistant", "");
    assistantBuffer = "";
  }
  assistantBuffer += delta;
  const bubble = assistantMessageEl.querySelector(".bubble");
  bubble.textContent = assistantBuffer;
}

function finalizeAssistantTranscript() {
  assistantMessageEl = null;
  assistantBuffer = "";
}

function arrayBufferToBase64(buffer) {
  let binary = "";
  const bytes = new Uint8Array(buffer);
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    const segment = bytes.subarray(i, i + chunk);
    binary += String.fromCharCode.apply(null, segment);
  }
  return btoa(binary);
}

function base64ToArrayBuffer(base64) {
  const binary = atob(base64);
  const len = binary.length;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes.buffer;
}

function floatTo16BitPCM(float32Array) {
  const buffer = new ArrayBuffer(float32Array.length * 2);
  const view = new DataView(buffer);
  let offset = 0;
  for (let i = 0; i < float32Array.length; i += 1) {
    let sample = float32Array[i];
    sample = Math.max(-1, Math.min(1, sample));
    view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
    offset += 2;
  }
  return new Int16Array(buffer);
}

resetControls();
setOrbState("idle");
updateStatus("Tap start to begin");
