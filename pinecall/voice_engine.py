"""Voice Model API backends (Gemini Live, OpenAI Realtime, REST+Piper/TTS) & call summarizer."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import queue
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from .audio_bridge import pcm16_to_wav_bytes, resample_pcm16, synthesize_piper_pcm16, wav_bytes_to_pcm16
from .config import PineCallConfig, provider_default_model
from .db import PRIORITY_ORDER, IntentRule, Mission

log = logging.getLogger(__name__)

GEMINI_WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.BidiGenerateContent?key={api_key}"
)
GEMINI_REST_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


@dataclass
class VoiceAgentCallbacks:
    on_ai_audio: Optional[Callable[[bytes], None]] = None
    on_transcript: Optional[Callable[[str, str], None]] = None      # (speaker, text)
    on_tool_action: Optional[Callable[[str, Dict[str, Any]], None]] = None
    on_status: Optional[Callable[[str], None]] = None
    on_error: Optional[Callable[[str], None]] = None


@dataclass
class CallSummary:
    priority: str = "normal"
    headline: str = "Call Completed"
    summary: str = ""
    action_items: str = ""


TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "send_dtmf",
        "description": "Press telephone keypad DTMF digits (0-9, *, #) when navigating an automated IVR menu.",
        "parameters": {
            "type": "object",
            "properties": {"digits": {"type": "string", "description": "DTMF digits to press, e.g. '1' or '2#'"}},
            "required": ["digits"],
        },
    },
    {
        "name": "mark_priority",
        "description": "Flag the call urgency level when an important caller or topic is identified.",
        "parameters": {
            "type": "object",
            "properties": {
                "priority": {"type": "string", "enum": ["low", "normal", "high", "critical"]},
                "reason": {"type": "string"},
            },
            "required": ["priority", "reason"],
        },
    },
    {
        "name": "set_call_phase",
        "description": "Update current call state, especially when placed on hold or navigating IVR.",
        "parameters": {
            "type": "object",
            "properties": {
                "phase": {"type": "string", "enum": ["speaking", "listening", "on_hold", "ivr_menu"]},
                "note": {"type": "string"},
            },
            "required": ["phase"],
        },
    },
    {
        "name": "report_voicemail",
        "description": "Call this immediately if an automated voicemail/answering machine picks up instead of a live person or actionable IVR.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
    {
        "name": "complete_mission",
        "description": "Call when the outbound call goal has been achieved or definitively answered.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "collected_info": {"type": "string", "description": "Dates, reference numbers, contacts, prices, next steps."},
            },
            "required": ["summary"],
        },
    },
    {
        "name": "request_user_takeover",
        "description": "Alert the human user immediately to take over the call (for urgent calls or sensitive approvals/ID verification).",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
    {
        "name": "end_call",
        "description": "Polite sign-off is finished and the call should now be hung up.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
]


def build_call_system_prompt(
    config: PineCallConfig,
    rules: List[IntentRule],
    *,
    mode: str,
    caller_info: Optional[Dict[str, str]] = None,
    mission: Optional[Mission] = None,
) -> str:
    """Build detailed system instructions with user background knowledge, rules, and mission goals."""
    user_label = config.user_name.strip() or "the user"
    assistant = config.assistant_name.strip() or "PineCall Assistant"
    greeting = config.greeting_template.format(user_name=user_label, assistant_name=assistant)

    lines = [
        f"You are {assistant}, an intelligent, natural-sounding phone call agent representing {user_label}.",
        "Speak concisely in short conversational phone sentences (typically 1-2 sentences per turn).",
        f"Opening greeting style: {greeting}",
        "",
        "USER BACKGROUND KNOWLEDGE & PREFERENCES:",
        config.background_knowledge.strip() or "Be helpful, concise, and take clear messages.",
        f"Preferred callback availability: {config.preferred_callback_times.strip() or 'Flexible'}",
        "",
        "SAFETY & HONESTY RULES:",
        "- Always disclose politely if asked whether you are an AI assistant calling or answering on the user's behalf.",
        "- NEVER invent personal details, card/payment numbers, passwords, or medical facts not explicitly listed above.",
        "- If the other party demands sensitive authentication/payment or urgent human approval, call request_user_takeover.",
    ]

    if caller_info:
        lines.extend(
            [
                "",
                "KNOWN CONTACT RECORD (PineContacts):",
                f"- Name: {caller_info.get('full_name', '')}",
                f"- Company: {caller_info.get('company', '')}",
                f"- Notes: {caller_info.get('notes', '')}",
            ]
        )

    enabled_rules = [r for r in rules if r.enabled]
    if enabled_rules:
        lines.extend(["", "INTENT & PRIORITY RULES:"])
        for r in enabled_rules:
            lines.append(
                f"- Rule '{r.name}' [priority={r.priority}, action={r.action}] (keywords: {r.keywords}): {r.guidance}"
            )

    if mode == "mission" and mission is not None:
        lines.extend(
            [
                "",
                "ACTIVE OUTBOUND MISSION:",
                f"- Mission Title: {mission.title}",
                f"- Target: {mission.target_name or mission.target_number} ({mission.target_number})",
                f"- Goal: {mission.mission_prompt}",
                f"- Success Criteria: {mission.success_criteria or 'Clear confirmation or actionable result recorded.'}",
                f"- Maximum Hold Patience: up to {mission.max_hold_min} minutes.",
                "",
                "OUTBOUND OPERATING RULES:",
                "- Clearly state your goal as soon as a live person answers.",
                "- If an automated phone tree / IVR asks you to press keys (e.g. 'Press 1 for bookings'), immediately call send_dtmf.",
                "- If you hear hold music or 'please hold', call set_call_phase('on_hold') and STAY SILENT waiting patiently until a live agent joins.",
                "- If you reach an answering machine / voicemail greeting, call report_voicemail so the system schedules a persistent callback (unless leaving a brief callback number is instructed).",
                "- Once the mission is achieved, confirm key details (dates, times, reference numbers, direct phone numbers), call complete_mission, say thank you/goodbye, and call end_call.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "INCOMING SCREENING OPERATING RULES:",
                "- Answer politely in place of voicemail.",
                "- Identify the caller, organization, purpose of call, and any reference/tracking number or callback number.",
                "- Apply matching intent rules: call mark_priority('high'/'critical') for urgent matters like DHL/deliveries or Hospital/GP; politely decline estate agents/cold sales and call end_call.",
                "- Do not speak needlessly while waiting; summarize confirmation clearly before ending.",
            ]
        )
    return "\n".join(lines)


def _gemini_tool_declarations() -> List[Dict[str, Any]]:
    decls = []
    for spec in TOOL_SPECS:
        params = json.loads(json.dumps(spec["parameters"]))
        params["type"] = "OBJECT"
        for prop in params.get("properties", {}).values():
            if "type" in prop:
                prop["type"] = prop["type"].upper()
        decls.append({"name": spec["name"], "description": spec["description"], "parameters": params})
    return [{"function_declarations": decls}]


def _tts_pcm16(config: PineCallConfig, text: str, session: requests.Session) -> bytes:
    """Synthesize speech audio at 16 kHz mono PCM16 using the configured TTS backend."""
    clean = (text or "").strip()
    if not clean:
        return b""
    tts = config.tts_provider
    if tts == "openai_tts":
        key = config.tts_api_key.strip() or config.effective_api_key()
        base = config.base_url.rstrip("/") or "https://api.openai.com/v1"
        if key:
            try:
                resp = session.post(
                    f"{base}/audio/speech",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": "gpt-4o-mini-tts",
                        "voice": config.voice_name or "alloy",
                        "input": clean,
                        "response_format": "wav",
                    },
                    timeout=20.0,
                )
                if resp.status_code == 200 and resp.content:
                    return wav_bytes_to_pcm16(resp.content, target_rate=16000)
            except Exception as exc:
                log.warning("OpenAI TTS failed, falling back to Piper: %s", exc)
    elif tts == "elevenlabs":
        key = config.tts_api_key.strip() or config.effective_api_key()
        voice_id = config.tts_voice.strip() or "21m00Tcm4TlvDq8ikWAM"
        if key:
            try:
                resp = session.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=pcm_16000",
                    headers={"xi-api-key": key, "Content-Type": "application/json"},
                    json={"text": clean, "model_id": "eleven_turbo_v2_5"},
                    timeout=20.0,
                )
                if resp.status_code == 200 and resp.content:
                    return resp.content
            except Exception as exc:
                log.warning("ElevenLabs TTS failed, falling back to Piper: %s", exc)

    return synthesize_piper_pcm16(clean, config.tts_voice, target_rate=16000)


class BaseVoiceSession:
    """Abstract base for bidirectional audio + simulator text call sessions."""

    def __init__(self, config: PineCallConfig, system_prompt: str, callbacks: VoiceAgentCallbacks) -> None:
        self.config = config
        self.system_prompt = system_prompt
        self.callbacks = callbacks
        self.running = False

    def start(self) -> bool:
        self.running = True
        return True

    def stop(self) -> None:
        self.running = False

    def send_rx_pcm(self, mono_16k: bytes) -> None:
        pass

    def send_utterance_pcm(self, mono_16k: bytes) -> None:
        pass

    def send_text_turn(self, text: str, role_note: str = "Caller") -> None:
        pass

    def trigger_greeting(self) -> None:
        self.send_text_turn("Call connected now. Say your concise opening line.", role_note="SYSTEM")


class TurnBasedVoiceSession(BaseVoiceSession):
    """Turn-based voice agent using Gemini REST or OpenAI-compatible STT+LLM+TTS."""

    def __init__(self, config: PineCallConfig, system_prompt: str, callbacks: VoiceAgentCallbacks) -> None:
        super().__init__(config, system_prompt, callbacks)
        self._session = requests.Session()
        self._history: List[Dict[str, str]] = []
        self._q: "queue.Queue[Optional[Tuple[str, Any]]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None

    def start(self) -> bool:
        self.running = True
        self._worker = threading.Thread(target=self._loop, name="pinecall-turn-llm", daemon=True)
        self._worker.start()
        return True

    def stop(self) -> None:
        self.running = False
        self._q.put(None)

    def send_utterance_pcm(self, mono_16k: bytes) -> None:
        if self.running and mono_16k:
            self._q.put(("audio", mono_16k))

    def send_text_turn(self, text: str, role_note: str = "Caller") -> None:
        if self.running and text.strip():
            self._q.put(("text", (role_note, text.strip())))

    def _emit_structured_json(self, raw_text: str) -> None:
        cleaned = (raw_text or "").strip()
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        data: Dict[str, Any] = {}
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:
                data = {}
        if not data:
            data = {"reply": cleaned}

        caller_heard = str(data.get("caller_transcript", "")).strip()
        if caller_heard and self.callbacks.on_transcript:
            self.callbacks.on_transcript("Caller", caller_heard)

        reply = str(data.get("reply", "")).strip()
        if reply:
            self._history.append({"role": "assistant", "text": reply})
            if self.callbacks.on_transcript:
                self.callbacks.on_transcript("AI", reply)
            pcm = _tts_pcm16(self.config, reply, self._session)
            if pcm and self.callbacks.on_ai_audio:
                self.callbacks.on_ai_audio(pcm)

        if self.callbacks.on_tool_action:
            if data.get("dtmf"):
                self.callbacks.on_tool_action("send_dtmf", {"digits": str(data["dtmf"])})
            if data.get("priority") in PRIORITY_ORDER:
                self.callbacks.on_tool_action(
                    "mark_priority",
                    {"priority": str(data["priority"]), "reason": str(data.get("priority_reason", ""))},
                )
            if data.get("phase"):
                self.callbacks.on_tool_action(
                    "set_call_phase",
                    {"phase": str(data["phase"]), "note": str(data.get("phase_note", ""))},
                )
            if data.get("voicemail_detected"):
                self.callbacks.on_tool_action("report_voicemail", {"reason": str(data.get("voicemail_reason", "Voicemail"))})
            if data.get("mission_complete"):
                self.callbacks.on_tool_action(
                    "complete_mission",
                    {
                        "summary": str(data.get("mission_summary", reply)),
                        "collected_info": str(data.get("collected_info", "")),
                    },
                )
            if data.get("request_takeover"):
                self.callbacks.on_tool_action(
                    "request_user_takeover", {"reason": str(data.get("takeover_reason", "Caller needs you"))}
                )
            if data.get("end_call"):
                self.callbacks.on_tool_action("end_call", {"reason": str(data.get("end_reason", "Finished"))})

    def _call_llm_json(self, user_text: str, wav_bytes: Optional[bytes] = None) -> None:
        key = self.config.effective_api_key()
        if not key and self.config.provider == "gemini_rest":
            raise RuntimeError("Missing Gemini API key")

        json_schema_hint = (
            "Respond ONLY with a valid JSON object containing keys: "
            "caller_transcript (string, transcribed audio if audio provided), "
            "reply (string, natural concise spoken response; empty string ONLY if silently waiting on hold), "
            "dtmf (string digits or empty), phase (speaking|listening|on_hold|ivr_menu), "
            "priority (low|normal|high|critical), priority_reason (string), "
            "voicemail_detected (boolean), mission_complete (boolean), mission_summary (string), "
            "collected_info (string), request_takeover (boolean), takeover_reason (string), "
            "end_call (boolean), end_reason (string)."
        )

        hist_text = "\n".join(f"{h['role'].upper()}: {h['text']}" for h in self._history[-10:])
        prompt_text = f"CONVERSATION SO FAR:\n{hist_text}\n\nNEW INPUT: {user_text}\n\n{json_schema_hint}"

        if self.config.provider == "gemini_rest" or (
            self.config.provider == "gemini_live" and wav_bytes is not None
        ):
            model = (
                self.config.model
                if "native-audio" not in self.config.model
                else "gemini-2.5-flash"
            )
            parts: List[Dict[str, Any]] = [{"text": prompt_text}]
            if wav_bytes:
                parts.append(
                    {
                        "inline_data": {
                            "mime_type": "audio/wav",
                            "data": base64.b64encode(wav_bytes).decode("ascii"),
                        }
                    }
                )
            resp = self._session.post(
                GEMINI_REST_URL.format(model=model),
                params={"key": key},
                json={
                    "system_instruction": {"parts": [{"text": self.system_prompt}]},
                    "contents": [{"role": "user", "parts": parts}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
                },
                timeout=25.0,
            )
            resp.raise_for_status()
            body = resp.json()
            cands = body.get("candidates", [])
            txt = ""
            if cands:
                for p in cands[0].get("content", {}).get("parts", []):
                    if "text" in p:
                        txt += p["text"]
            self._emit_structured_json(txt)
            return

        # OpenAI-compatible STT + Chat Completions
        base = (self.config.base_url or "https://api.openai.com/v1").rstrip("/")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        transcript_text = user_text
        if wav_bytes is not None:
            stt_resp = self._session.post(
                f"{base}/audio/transcriptions",
                headers=headers,
                data={"model": self.config.stt_model or "whisper-1"},
                files={"file": ("caller.wav", wav_bytes, "audio/wav")},
                timeout=25.0,
            )
            stt_resp.raise_for_status()
            transcript_text = stt_resp.json().get("text", "").strip()
            if not transcript_text:
                return
            self._history.append({"role": "caller", "text": transcript_text})
            if self.callbacks.on_transcript:
                self.callbacks.on_transcript("Caller", transcript_text)

        messages = [{"role": "system", "content": f"{self.system_prompt}\n\n{json_schema_hint}"}]
        for h in self._history[-10:]:
            messages.append({"role": "user" if h["role"] != "assistant" else "assistant", "content": h["text"]})
        messages.append({"role": "user", "content": transcript_text})

        chat_resp = self._session.post(
            f"{base}/chat/completions",
            headers=headers,
            json={
                "model": self.config.model or provider_default_model("openai_compat"),
                "messages": messages,
                "temperature": 0.3,
            },
            timeout=25.0,
        )
        chat_resp.raise_for_status()
        txt = chat_resp.json()["choices"][0]["message"]["content"]
        self._emit_structured_json(txt)

    def _loop(self) -> None:
        while self.running:
            item = self._q.get()
            if item is None:
                break
            kind, payload = item
            try:
                if kind == "audio":
                    wav = pcm16_to_wav_bytes(payload, sample_rate=16000)
                    self._call_llm_json("Analyze caller speech in the audio clip and respond.", wav_bytes=wav)
                elif kind == "text":
                    role_note, txt = payload
                    self._history.append({"role": role_note.lower(), "text": txt})
                    self._call_llm_json(f"[{role_note}]: {txt}", wav_bytes=None)
            except Exception as exc:
                log.warning("TurnBasedVoiceSession error: %s", exc)
                if self.callbacks.on_error:
                    self.callbacks.on_error(str(exc))


class GeminiLiveVoiceSession(BaseVoiceSession):
    """Low-latency bidirectional audio WebSocket session for Google Gemini Multimodal Live API."""

    def __init__(self, config: PineCallConfig, system_prompt: str, callbacks: VoiceAgentCallbacks) -> None:
        super().__init__(config, system_prompt, callbacks)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._send_queue: Optional[asyncio.Queue] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        key = self.config.effective_api_key()
        if not key:
            if self.callbacks.on_error:
                self.callbacks.on_error("Gemini Live requires an API key.")
            return False
        self.running = True
        self._thread = threading.Thread(target=self._run_thread, args=(key,), name="pinecall-gemini-ws", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self.running = False
        if self._loop and self._send_queue:
            try:
                self._loop.call_soon_threadsafe(self._send_queue.put_nowait, None)
            except Exception:
                pass

    def _enqueue(self, msg: Dict[str, Any]) -> None:
        if self._loop and self._send_queue and self.running:
            try:
                self._loop.call_soon_threadsafe(self._send_queue.put_nowait, msg)
            except Exception:
                pass

    def send_rx_pcm(self, mono_16k: bytes) -> None:
        if not mono_16k:
            return
        self._enqueue(
            {
                "realtimeInput": {
                    "mediaChunks": [
                        {
                            "mimeType": "audio/pcm;rate=16000",
                            "data": base64.b64encode(mono_16k).decode("ascii"),
                        }
                    ]
                }
            }
        )

    def send_text_turn(self, text: str, role_note: str = "Caller") -> None:
        if not text.strip():
            return
        self._enqueue(
            {
                "clientContent": {
                    "turns": [{"role": "user", "parts": [{"text": f"[{role_note}]: {text.strip()}"}]}],
                    "turnComplete": True,
                }
            }
        )

    def _run_thread(self, api_key: str) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._send_queue = asyncio.Queue()
        try:
            loop.run_until_complete(self._ws_main(api_key))
        except Exception as exc:
            if self.running and self.callbacks.on_error:
                self.callbacks.on_error(f"Gemini Live error: {exc}")
        finally:
            self.running = False
            loop.close()

    async def _ws_main(self, api_key: str) -> None:
        import websockets

        url = GEMINI_WS_URL.format(api_key=api_key)
        model = self.config.model or provider_default_model("gemini_live")
        if not model.startswith("models/"):
            model = f"models/{model}"

        setup_msg = {
            "setup": {
                "model": model,
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": self.config.voice_name or "Aoede"}
                        }
                    },
                },
                "systemInstruction": {"parts": [{"text": self.system_prompt}]},
                "tools": _gemini_tool_declarations(),
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
            }
        }

        async with websockets.connect(url, max_size=8 * 1024 * 1024, ping_interval=20) as ws:
            await ws.send(json.dumps(setup_msg))
            if self.callbacks.on_status:
                self.callbacks.on_status("Gemini Live connected")

            async def sender() -> None:
                assert self._send_queue is not None
                while self.running:
                    item = await self._send_queue.get()
                    if item is None:
                        break
                    await ws.send(json.dumps(item))

            async def receiver() -> None:
                async for raw in ws:
                    if not self.running:
                        break
                    msg = json.loads(raw)
                    sc = msg.get("serverContent") or {}
                    in_t = (sc.get("inputTranscription") or {}).get("text", "").strip()
                    if in_t and self.callbacks.on_transcript:
                        self.callbacks.on_transcript("Caller", in_t)
                    out_t = (sc.get("outputTranscription") or {}).get("text", "").strip()
                    if out_t and self.callbacks.on_transcript:
                        self.callbacks.on_transcript("AI", out_t)

                    model_turn = sc.get("modelTurn") or {}
                    for part in model_turn.get("parts", []):
                        inline = part.get("inlineData") or {}
                        b64 = inline.get("data")
                        if b64 and self.callbacks.on_ai_audio:
                            pcm24 = base64.b64decode(b64)
                            self.callbacks.on_ai_audio(resample_pcm16(pcm24, 24000, 16000))
                        if part.get("text") and not out_t and self.callbacks.on_transcript:
                            self.callbacks.on_transcript("AI", str(part["text"]).strip())

                    tc = msg.get("toolCall") or {}
                    fcalls = tc.get("functionCalls", [])
                    if fcalls:
                        responses = []
                        for fc in fcalls:
                            fname = fc.get("name", "")
                            fargs = fc.get("args") or {}
                            if self.callbacks.on_tool_action:
                                self.callbacks.on_tool_action(fname, fargs)
                            responses.append(
                                {
                                    "id": fc.get("id", fname),
                                    "name": fname,
                                    "response": {"status": "ok"},
                                }
                            )
                        await ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))

            await asyncio.gather(sender(), receiver())


class OpenAIRealtimeVoiceSession(BaseVoiceSession):
    """Low-latency bidirectional audio WebSocket session for OpenAI Realtime API."""

    def __init__(self, config: PineCallConfig, system_prompt: str, callbacks: VoiceAgentCallbacks) -> None:
        super().__init__(config, system_prompt, callbacks)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._send_queue: Optional[asyncio.Queue] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        key = self.config.effective_api_key()
        if not key:
            if self.callbacks.on_error:
                self.callbacks.on_error("OpenAI Realtime requires an API key.")
            return False
        self.running = True
        self._thread = threading.Thread(target=self._run_thread, args=(key,), name="pinecall-oai-ws", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self.running = False
        if self._loop and self._send_queue:
            try:
                self._loop.call_soon_threadsafe(self._send_queue.put_nowait, None)
            except Exception:
                pass

    def _enqueue(self, msg: Dict[str, Any]) -> None:
        if self._loop and self._send_queue and self.running:
            try:
                self._loop.call_soon_threadsafe(self._send_queue.put_nowait, msg)
            except Exception:
                pass

    def send_rx_pcm(self, mono_16k: bytes) -> None:
        if not mono_16k:
            return
        pcm24 = resample_pcm16(mono_16k, 16000, 24000)
        self._enqueue({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm24).decode("ascii")})

    def send_text_turn(self, text: str, role_note: str = "Caller") -> None:
        if not text.strip():
            return
        self._enqueue(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"[{role_note}]: {text.strip()}"}],
                },
            }
        )
        self._enqueue({"type": "response.create"})

    def _run_thread(self, api_key: str) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._send_queue = asyncio.Queue()
        try:
            loop.run_until_complete(self._ws_main(api_key))
        except Exception as exc:
            if self.running and self.callbacks.on_error:
                self.callbacks.on_error(f"OpenAI Realtime error: {exc}")
        finally:
            self.running = False
            loop.close()

    async def _ws_main(self, api_key: str) -> None:
        import websockets

        base = (self.config.base_url or "https://api.openai.com/v1").rstrip("/")
        ws_base = re.sub(r"^https://", "wss://", re.sub(r"^http://", "ws://", base))
        model = self.config.model or provider_default_model("openai_realtime")
        url = f"{ws_base}/realtime?model={model}"

        tools = [{"type": "function", **spec} for spec in TOOL_SPECS]
        session_update = {
            "type": "session.update",
            "session": {
                "modalities": ["audio", "text"],
                "instructions": self.system_prompt,
                "voice": self.config.voice_name or "alloy",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {"model": self.config.stt_model or "whisper-1"},
                "turn_detection": {"type": "server_vad", "silence_duration_ms": 700},
                "tools": tools,
            },
        }
        headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Beta": "realtime=v1"}

        async with websockets.connect(url, additional_headers=headers, max_size=8 * 1024 * 1024, ping_interval=20) as ws:
            await ws.send(json.dumps(session_update))
            if self.callbacks.on_status:
                self.callbacks.on_status("OpenAI Realtime connected")

            async def sender() -> None:
                assert self._send_queue is not None
                while self.running:
                    item = await self._send_queue.get()
                    if item is None:
                        break
                    await ws.send(json.dumps(item))

            async def receiver() -> None:
                async for raw in ws:
                    if not self.running:
                        break
                    ev = json.loads(raw)
                    etype = ev.get("type", "")
                    if etype == "response.audio.delta" and ev.get("delta") and self.callbacks.on_ai_audio:
                        pcm24 = base64.b64decode(ev["delta"])
                        self.callbacks.on_ai_audio(resample_pcm16(pcm24, 24000, 16000))
                    elif etype == "response.audio_transcript.done" and ev.get("transcript"):
                        if self.callbacks.on_transcript:
                            self.callbacks.on_transcript("AI", str(ev["transcript"]).strip())
                    elif etype == "conversation.item.input_audio_transcription.completed" and ev.get("transcript"):
                        if self.callbacks.on_transcript:
                            self.callbacks.on_transcript("Caller", str(ev["transcript"]).strip())
                    elif etype == "response.function_call_arguments.done":
                        fname = ev.get("name", "")
                        call_id = ev.get("call_id", "")
                        try:
                            fargs = json.loads(ev.get("arguments", "{}") or "{}")
                        except Exception:
                            fargs = {}
                        if self.callbacks.on_tool_action:
                            self.callbacks.on_tool_action(fname, fargs)
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "function_call_output",
                                        "call_id": call_id,
                                        "output": json.dumps({"status": "ok"}),
                                    },
                                }
                            )
                        )
                        await ws.send(json.dumps({"type": "response.create"}))

            await asyncio.gather(sender(), receiver())


def _interactions_tool_declarations() -> List[Dict[str, Any]]:
    return [{"type": "function", **spec} for spec in TOOL_SPECS]


def _extract_interaction_parts(interaction: Any) -> Tuple[List[Tuple[str, str, Dict[str, Any]]], str]:
    """Extract function calls and spoken text from a google-genai Interactions API response."""
    fn_calls: List[Tuple[str, str, Dict[str, Any]]] = []
    texts: List[str] = []
    steps = getattr(interaction, "steps", None) or getattr(interaction, "outputs", None) or []
    for step in steps:
        stype = str(getattr(step, "type", "") or "")
        if stype == "function_call":
            fname = str(getattr(step, "name", "") or "")
            call_id = str(getattr(step, "id", "") or getattr(step, "call_id", "") or fname)
            raw_args = getattr(step, "arguments", None)
            if isinstance(raw_args, dict):
                args_dict = raw_args
            elif isinstance(raw_args, str):
                try:
                    args_dict = json.loads(raw_args)
                except Exception:
                    args_dict = {}
            else:
                args_dict = {}
            fn_calls.append((call_id, fname, args_dict))
        elif stype == "model_output":
            for blk in getattr(step, "content", None) or []:
                if getattr(blk, "type", "") == "text" and getattr(blk, "text", None):
                    t = str(blk.text).strip()
                    if t:
                        texts.append(t)
        elif stype == "text" and getattr(step, "text", None):
            t = str(step.text).strip()
            if t:
                texts.append(t)

    if not texts:
        out_txt = getattr(interaction, "output_text", None)
        if out_txt and str(out_txt).strip():
            texts.append(str(out_txt).strip())
    return fn_calls, " ".join(texts).strip()


class GeminiNeonInteractionsSession(BaseVoiceSession):
    """Stateful multi-turn voice agent using gemini-4-neon & google-genai Interactions API."""

    def __init__(self, config: PineCallConfig, system_prompt: str, callbacks: VoiceAgentCallbacks) -> None:
        super().__init__(config, system_prompt, callbacks)
        self._session = requests.Session()
        self._interaction_id: Optional[str] = None
        self._q: "queue.Queue[Optional[Tuple[str, Any]]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None

    def _create_client(self, api_key: str) -> Any:
        from google import genai

        return genai.Client(api_key=api_key)

    def start(self) -> bool:
        key = self.config.effective_api_key()
        if not key:
            if self.callbacks.on_error:
                self.callbacks.on_error("Gemini Neon requires a Gemini API key.")
            return False
        self.running = True
        self._worker = threading.Thread(target=self._loop, name="pinecall-neon", daemon=True)
        self._worker.start()
        return True

    def stop(self) -> None:
        self.running = False
        self._q.put(None)

    def send_utterance_pcm(self, mono_16k: bytes) -> None:
        if self.running and mono_16k:
            self._q.put(("audio", mono_16k))

    def send_text_turn(self, text: str, role_note: str = "Caller") -> None:
        if self.running and text.strip():
            self._q.put(("text", (role_note, text.strip())))

    def _run_interaction_turn(self, client: Any, cur_input: Any) -> None:
        model = self.config.model or provider_default_model("gemini_neon")
        tools = _interactions_tool_declarations()
        spoken_chunks: List[str] = []

        for _round in range(8):
            if not self.running:
                return
            kwargs: Dict[str, Any] = {
                "model": model,
                "input": cur_input,
                "system_instruction": self.system_prompt,
                "tools": tools,
            }
            if self._interaction_id:
                kwargs["previous_interaction_id"] = self._interaction_id

            interaction = client.interactions.create(**kwargs)
            self._interaction_id = getattr(interaction, "id", None) or self._interaction_id
            fn_calls, text_out = _extract_interaction_parts(interaction)
            if text_out:
                spoken_chunks.append(text_out)
            if not fn_calls:
                break

            fn_results: List[Dict[str, Any]] = []
            for call_id, fname, fargs in fn_calls:
                if self.callbacks.on_tool_action:
                    self.callbacks.on_tool_action(fname, fargs)
                fn_results.append(
                    {
                        "type": "function_result",
                        "name": fname,
                        "call_id": call_id,
                        "result": json.dumps({"status": "ok"}),
                    }
                )
            cur_input = fn_results

        reply = " ".join(spoken_chunks).strip()
        if reply:
            if self.callbacks.on_transcript:
                self.callbacks.on_transcript("AI", reply)
            pcm = _tts_pcm16(self.config, reply, self._session)
            if pcm and self.callbacks.on_ai_audio:
                self.callbacks.on_ai_audio(pcm)

    def _loop(self) -> None:
        key = self.config.effective_api_key()
        try:
            client = self._create_client(key)
        except Exception as exc:
            if self.callbacks.on_error:
                self.callbacks.on_error(f"google-genai client error: {exc}")
            return
        if self.callbacks.on_status:
            self.callbacks.on_status("Gemini 4 Neon Interactions API ready")

        while self.running:
            item = self._q.get()
            if item is None:
                break
            kind, payload = item
            try:
                if kind == "audio":
                    wav = pcm16_to_wav_bytes(payload, sample_rate=16000)
                    inp: Any = [
                        {
                            "type": "text",
                            "text": (
                                "Listen to this caller speech segment, respond naturally in 1-2 short phone sentences "
                                "(or empty text if silently holding), and call any appropriate tools."
                            ),
                        },
                        {
                            "type": "audio",
                            "data": base64.b64encode(wav).decode("ascii"),
                            "mime_type": "audio/wav",
                        },
                    ]
                    self._run_interaction_turn(client, inp)
                elif kind == "text":
                    role_note, txt = payload
                    self._run_interaction_turn(client, f"[{role_note}]: {txt}")
            except Exception as exc:
                log.warning("GeminiNeonInteractionsSession error: %s", exc)
                if self.callbacks.on_error:
                    self.callbacks.on_error(f"Gemini Neon error: {exc}")


def create_voice_session(
    config: PineCallConfig, system_prompt: str, callbacks: VoiceAgentCallbacks
) -> BaseVoiceSession:
    """Instantiate the configured Voice Model API backend."""
    if config.provider == "gemini_neon" or (config.model or "").strip().lower() == "gemini-4-neon":
        return GeminiNeonInteractionsSession(config, system_prompt, callbacks)
    if config.provider == "gemini_live":
        return GeminiLiveVoiceSession(config, system_prompt, callbacks)
    if config.provider == "openai_realtime":
        return OpenAIRealtimeVoiceSession(config, system_prompt, callbacks)
    return TurnBasedVoiceSession(config, system_prompt, callbacks)


def summarize_call_transcript(
    config: PineCallConfig,
    transcript: List[Dict[str, str]],
    rules: List[IntentRule],
    *,
    mission: Optional[Mission] = None,
    detected_priority: str = "normal",
    offline_only: bool = False,
) -> CallSummary:
    """Create a concise post-call summary, headline, and final priority classification."""
    joined = "\n".join(f"{t.get('speaker', 'Voice')}: {t.get('text', '')}" for t in transcript)
    best_prio = detected_priority if detected_priority in PRIORITY_ORDER else "normal"
    matched_names: List[str] = []
    lower_joined = joined.lower()
    for r in rules:
        if r.enabled and any(kw in lower_joined for kw in r.keyword_list()):
            matched_names.append(r.name)
            if PRIORITY_ORDER.get(r.priority, 1) > PRIORITY_ORDER.get(best_prio, 1):
                best_prio = r.priority

    key = config.effective_api_key()
    if key and not offline_only and transcript:
        try:
            prompt = (
                "Summarize this phone call transcript concisely in JSON with keys: "
                "priority (low|normal|high|critical), headline (short 4-8 words), "
                "summary (2-3 plain sentences with key facts, dates, reference numbers), "
                "action_items (clear bullet/sentence of what the user needs to do next).\n\n"
                f"Active rules matched: {', '.join(matched_names) or 'none'}.\n"
                f"Mission context: {mission.title + ' -> ' + mission.mission_prompt if mission else 'Incoming Screening'}.\n\n"
                f"TRANSCRIPT:\n{joined[:6000]}"
            )
            if config.provider == "gemini_neon" or (config.model or "").strip().lower() == "gemini-4-neon":
                from google import genai

                client = genai.Client(api_key=key)
                inter = client.interactions.create(
                    model=config.model or "gemini-4-neon",
                    input=prompt,
                )
                _, raw = _extract_interaction_parts(inter)
            elif config.provider in ("gemini_live", "gemini_rest"):
                model = "gemini-2.5-flash" if "native-audio" in config.model else (config.model or "gemini-2.5-flash")
                r = requests.post(
                    GEMINI_REST_URL.format(model=model),
                    params={"key": key},
                    json={
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                    },
                    timeout=12.0,
                )
                r.raise_for_status()
                raw = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            else:
                base = (config.base_url or "https://api.openai.com/v1").rstrip("/")
                r = requests.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": "gpt-4o-mini" if "realtime" in config.model else (config.model or "gpt-4o-mini"),
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                    },
                    timeout=12.0,
                )
                r.raise_for_status()
                raw = r.json()["choices"][0]["message"]["content"]

            m = re.search(r"\{.*\}", raw, re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                llm_prio = str(parsed.get("priority", best_prio)).lower()
                final_prio = llm_prio if PRIORITY_ORDER.get(llm_prio, 0) > PRIORITY_ORDER.get(best_prio, 0) else best_prio
                return CallSummary(
                    priority=final_prio,
                    headline=str(parsed.get("headline", "Call Summary")).strip(),
                    summary=str(parsed.get("summary", "")).strip(),
                    action_items=str(parsed.get("action_items", "")).strip(),
                )
        except Exception as exc:
            log.debug("Online call summarization fallback triggered: %s", exc)

    caller_lines = [t.get("text", "") for t in transcript if t.get("speaker", "").lower() == "caller"]
    snippet = " / ".join(caller_lines[:3]).strip() or (joined[:220] if joined else "No speech captured.")
    headline = (
        f"Mission: {mission.title}"
        if mission
        else (f"{matched_names[0]}" if matched_names else "Screened Call Summary")
    )
    action = (
        "Urgent attention recommended based on call rules."
        if best_prio in ("high", "critical")
        else ("No user action needed." if best_prio == "low" else "Review summary if callback is needed.")
    )
    return CallSummary(priority=best_prio, headline=headline, summary=snippet, action_items=action)


def test_voice_api_connection(config: PineCallConfig) -> Tuple[bool, str]:
    """Quick non-destructive check of Voice API endpoint reachability without echoing keys."""
    key = config.effective_api_key()
    if not key:
        return False, "No API key configured (add key in Settings or import from PineIDE)."
    try:
        if config.provider in ("gemini_live", "gemini_rest", "gemini_neon"):
            if config.provider == "gemini_neon":
                from google import genai  # verify SDK importable

                _ = genai
            r = requests.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"key": key},
                timeout=8.0,
            )
            if r.status_code == 200:
                extra = " + google-genai Interactions API" if config.provider == "gemini_neon" else ""
                return True, f"Gemini API verified ({len(r.json().get('models', []))} models reachable{extra})."
            return False, f"Gemini API returned HTTP {r.status_code}."
        base = (config.base_url or "https://api.openai.com/v1").rstrip("/")
        r = requests.get(
            f"{base}/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=8.0,
        )
        if r.status_code == 200:
            return True, f"OpenAI-compatible endpoint verified ({base})."
        return False, f"Endpoint returned HTTP {r.status_code}."
    except Exception as exc:
        return False, f"API check error: {exc}"
