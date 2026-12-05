"""Lightweight REST client & tool-calling agent loop for Google Gemini."""

from __future__ import annotations

import base64
import copy
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from .config import sanitize_history
from .sudo_manager import SudoSession


GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def uses_interactions_api(model: str) -> bool:
    """Return True when the selected model uses the google-genai Interactions API."""
    low = (model or "").strip().lower()
    return low == "gemini-4-neon" or "neon" in low


SYSTEM_PROMPT = (
    "You are PineIDE Assistant running natively on the user's PinePhone Pro (Debian/Mobian ARM64). "
    "You help inspect, write, debug, and run code or system tasks in the active workspace. "
    "Use the provided tools when you need to inspect or modify files or run shell commands. "
    "Only pass use_sudo=true when root privileges are genuinely required. "
    "When answering voice or camera inputs, be concise, practical, and direct."
)

TOOL_DECLARATIONS = [
    {
        "function_declarations": [
            {
                "name": "list_files",
                "description": "List files and directories inside a path relative to workspace or absolute.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "path": {"type": "STRING", "description": "Directory path (defaults to workspace root)."},
                    },
                },
            },
            {
                "name": "read_file",
                "description": "Read a text file with line numbers.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "path": {"type": "STRING", "description": "File path relative to workspace or absolute."},
                        "start_line": {"type": "INTEGER", "description": "1-based start line (default 1)."},
                        "end_line": {"type": "INTEGER", "description": "1-based end line (default 250)."},
                    },
                    "required": ["path"],
                },
            },
            {
                "name": "write_file",
                "description": "Create or overwrite a text file cleanly.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "path": {"type": "STRING", "description": "Destination file path."},
                        "content": {"type": "STRING", "description": "Full text content to write."},
                    },
                    "required": ["path", "content"],
                },
            },
            {
                "name": "edit_file",
                "description": "Replace an exact target snippet inside an existing file.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "path": {"type": "STRING", "description": "Target file path."},
                        "target": {"type": "STRING", "description": "Exact existing text to replace."},
                        "replacement": {"type": "STRING", "description": "Replacement text."},
                    },
                    "required": ["path", "target", "replacement"],
                },
            },
            {
                "name": "run_command",
                "description": "Run a bash command in the active workspace. Set use_sudo=true only for root tasks.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "command": {"type": "STRING", "description": "Bash command line to run."},
                        "use_sudo": {"type": "BOOLEAN", "description": "Whether to execute via sudo with unlocked root session."},
                    },
                    "required": ["command"],
                },
            },
        ]
    }
]


def _build_interactions_tools() -> List[Dict[str, Any]]:
    """Convert TOOL_DECLARATIONS into flat google-genai Interactions API function tools."""
    out: List[Dict[str, Any]] = []
    for decl in TOOL_DECLARATIONS[0]["function_declarations"]:
        params = copy.deepcopy(decl.get("parameters") or {"type": "object", "properties": {}})
        params["type"] = "object"
        for prop in params.get("properties", {}).values():
            if isinstance(prop, dict) and "type" in prop:
                prop["type"] = str(prop["type"]).lower()
        out.append(
            {
                "type": "function",
                "name": decl["name"],
                "description": decl.get("description", ""),
                "parameters": params,
            }
        )
    return out


INTERACTIONS_TOOLS: List[Dict[str, Any]] = _build_interactions_tools()


@dataclass
class AgentResult:
    text: str
    tool_logs: List[str] = field(default_factory=list)


def _resolve_path(raw: str, workspace: str) -> Path:
    p = Path(os.path.expanduser((raw or "").strip() or workspace))
    if not p.is_absolute():
        p = Path(workspace) / p
    return p.resolve()


class GeminiSession:
    """Maintains multi-turn conversation history and runs Gemini REST or Interactions API + tools."""

    def __init__(self, sudo_session: SudoSession) -> None:
        self.sudo = sudo_session
        self.history: List[Dict[str, Any]] = []
        self.last_interaction_id: Optional[str] = None
        self._lock = threading.Lock()

    def reset_interaction_chain(self) -> None:
        """Reset server-side Interactions API chain (e.g. when switching models)."""
        with self._lock:
            self.last_interaction_id = None

    def clear(self) -> None:
        with self._lock:
            self.history.clear()
            self.last_interaction_id = None

    def get_history_snapshot(self) -> List[Dict[str, Any]]:
        """Return a thread-safe deep copy of current Gemini conversation history."""
        with self._lock:
            return copy.deepcopy(self.history)

    def load_history(self, entries: Any) -> None:
        """Replace in-memory history with sanitized entries loaded from disk."""
        sanitized = sanitize_history(entries)
        with self._lock:
            self.history = copy.deepcopy(sanitized)
            self.last_interaction_id = None

    def _execute_tool(
        self,
        name: str,
        args: Dict[str, Any],
        workspace: str,
        confirm_sudo: bool,
        on_confirm_sudo: Optional[Callable[[str], bool]],
        on_file_changed: Optional[Callable[[str], None]],
    ) -> Tuple[Dict[str, Any], str]:
        try:
            if name == "list_files":
                target = _resolve_path(str(args.get("path") or ""), workspace)
                if not target.is_dir():
                    return {"error": f"Not a directory: {target}"}, f"list_files({target}) -> error"
                entries = []
                for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:150]:
                    entries.append(item.name + ("/" if item.is_dir() else ""))
                return {"path": str(target), "entries": entries}, f"list_files({target}) -> {len(entries)} items"

            if name == "read_file":
                target = _resolve_path(str(args.get("path") or ""), workspace)
                if not target.is_file():
                    return {"error": f"File not found: {target}"}, f"read_file({target}) -> missing"
                lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
                s = max(1, int(args.get("start_line") or 1))
                e = max(s, int(args.get("end_line") or (s + 249)))
                chunk = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, min(e, len(lines)) + 1))
                return {"path": str(target), "total_lines": len(lines), "content": chunk[:20000]}, f"read_file({target.name}, L{s}-{min(e, len(lines))})"

            if name == "write_file":
                target = _resolve_path(str(args.get("path") or ""), workspace)
                content = str(args.get("content") or "")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                if on_file_changed:
                    on_file_changed(str(target))
                return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}, f"write_file({target.name})"

            if name == "edit_file":
                target = _resolve_path(str(args.get("path") or ""), workspace)
                if not target.is_file():
                    return {"error": f"File not found: {target}"}, f"edit_file({target}) -> missing"
                old = target.read_text(encoding="utf-8")
                tgt = str(args.get("target") or "")
                rep = str(args.get("replacement") or "")
                if not tgt or tgt not in old:
                    return {"error": "Target text not found in file."}, f"edit_file({target.name}) -> target missing"
                new_text = old.replace(tgt, rep, 1)
                target.write_text(new_text, encoding="utf-8")
                if on_file_changed:
                    on_file_changed(str(target))
                return {"ok": True, "path": str(target)}, f"edit_file({target.name})"

            if name == "run_command":
                cmd = str(args.get("command") or "")
                use_sudo = bool(args.get("use_sudo", False))
                if use_sudo:
                    if not self.sudo.is_unlocked:
                        return {
                            "error": "Root session is locked. Ask the user to tap Root in the top bar and unlock sudo first."
                        }, f"sudo `{cmd}` -> locked"
                    if confirm_sudo and on_confirm_sudo is not None:
                        approved = on_confirm_sudo(cmd)
                        if not approved:
                            return {"error": "User declined sudo command execution."}, f"sudo `{cmd}` -> declined"
                rc, out = self.sudo.run_command(cmd, cwd=workspace, use_sudo=use_sudo)
                prefix = "sudo " if use_sudo else ""
                preview = out[:160].replace("\n", " ")
                return {"exit_code": rc, "output": out}, f"{prefix}`{cmd}` (rc={rc}) {preview}"

            return {"error": f"Unknown tool: {name}"}, f"{name} -> unknown"
        except Exception as exc:
            return {"error": str(exc)}, f"{name} -> error: {exc}"

    def _post_generate(self, api_key: str, model: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        candidates = [model]
        if model != "gemini-3.5-flash-lite":
            candidates.append("gemini-3.5-flash-lite")

        last_resp = None
        for idx, cur_model in enumerate(candidates):
            url = GEMINI_ENDPOINT.format(model=cur_model)
            attempts = 2 if idx == 0 else 1
            for attempt in range(attempts):
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                    timeout=75.0,
                )
                last_resp = resp
                if resp.status_code == 503 and attempt + 1 < attempts:
                    time.sleep(1.5)
                    continue
                break
            if last_resp is not None and last_resp.status_code < 400:
                return last_resp.json()
            if last_resp is None or last_resp.status_code not in (404, 429, 503):
                break

        assert last_resp is not None
        try:
            msg = last_resp.json().get("error", {}).get("message") or last_resp.text
        except Exception:
            msg = last_resp.text
        raise RuntimeError(f"Gemini API HTTP {last_resp.status_code}: {msg[:400]}")

    def build_user_parts(
        self,
        prompt_text: str = "",
        images_jpeg: Optional[List[bytes]] = None,
        audio_wav: Optional[bytes] = None,
        open_file_context: Optional[Tuple[str, str]] = None,
    ) -> List[Dict[str, Any]]:
        parts: List[Dict[str, Any]] = []
        txt_blocks: List[str] = []
        if open_file_context and open_file_context[0]:
            fpath, fcontent = open_file_context
            txt_blocks.append(f"[Currently open file: {fpath}]\n```\n{fcontent[:12000]}\n```")
        if prompt_text.strip():
            txt_blocks.append(prompt_text.strip())
        elif audio_wav and not txt_blocks:
            txt_blocks.append("Listen to the attached voice request carefully and respond or take action with your tools.")
        elif images_jpeg and not txt_blocks:
            txt_blocks.append("Analyze the attached camera image(s) carefully.")

        if txt_blocks:
            parts.append({"text": "\n\n".join(txt_blocks)})

        for img_bytes in images_jpeg or []:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": base64.b64encode(img_bytes).decode("ascii"),
                    }
                }
            )
        if audio_wav:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "audio/wav",
                        "data": base64.b64encode(audio_wav).decode("ascii"),
                    }
                }
            )
        return parts

    def send_turn(
        self,
        api_key: str,
        model: str,
        workspace: str,
        user_parts: List[Dict[str, Any]],
        confirm_sudo: bool = True,
        on_confirm_sudo: Optional[Callable[[str], bool]] = None,
        on_file_changed: Optional[Callable[[str], None]] = None,
        on_tool_step: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        max_tool_rounds: int = 8,
    ) -> AgentResult:
        if not api_key:
            raise ValueError("Gemini API key is not configured. Tap Settings to enter your API key.")
        if not user_parts:
            raise ValueError("Nothing to send.")

        if uses_interactions_api(model):
            return self._send_turn_interactions(
                api_key=api_key,
                model=model,
                workspace=workspace,
                user_parts=user_parts,
                confirm_sudo=confirm_sudo,
                on_confirm_sudo=on_confirm_sudo,
                on_file_changed=on_file_changed,
                on_tool_step=on_tool_step,
                cancel_event=cancel_event,
                max_tool_rounds=max(max_tool_rounds, 12),
            )

        with self._lock:
            contents = copy.deepcopy(self.history[-16:])
            while contents and contents[0].get("role") != "user":
                contents.pop(0)
            contents.append({"role": "user", "parts": copy.deepcopy(user_parts)})

        tool_logs: List[str] = []
        final_texts: List[str] = []

        for _round in range(max_tool_rounds):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Cancelled by user.")

            payload = {
                "system_instruction": {"parts": [{"text": SYSTEM_PROMPT + f"\nActive workspace: {workspace}"}]},
                "contents": contents,
                "tools": TOOL_DECLARATIONS,
            }
            data = self._post_generate(api_key, model, payload)
            cands = data.get("candidates") or []
            if not cands:
                raise RuntimeError("Gemini returned no response candidates.")

            model_content = cands[0].get("content") or {"role": "model", "parts": []}
            model_parts = model_content.get("parts") or []
            contents.append(model_content)

            fn_calls = [p["functionCall"] for p in model_parts if isinstance(p, dict) and "functionCall" in p]
            texts = [str(p["text"]) for p in model_parts if isinstance(p, dict) and "text" in p and str(p["text"]).strip()]
            if texts:
                final_texts = texts

            if not fn_calls:
                break

            tool_response_parts = []
            for fc in fn_calls:
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("Cancelled by user.")
                fname = str(fc.get("name") or "")
                fargs = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                res_obj, log_line = self._execute_tool(
                    name=fname,
                    args=fargs,
                    workspace=workspace,
                    confirm_sudo=confirm_sudo,
                    on_confirm_sudo=on_confirm_sudo,
                    on_file_changed=on_file_changed,
                )
                tool_logs.append(log_line)
                if on_tool_step:
                    on_tool_step(log_line)
                tool_response_parts.append(
                    {
                        "functionResponse": {
                            "name": fname,
                            "response": res_obj,
                        }
                    }
                )
            contents.append({"role": "user", "parts": tool_response_parts})

        # Keep lightweight history (strip large inline audio/image blobs from archived user turns)
        archived_user_parts = []
        for p in user_parts:
            if "text" in p:
                archived_user_parts.append({"text": str(p["text"])})
            elif "inline_data" in p:
                mime = p["inline_data"].get("mime_type", "media")
                archived_user_parts.append({"text": f"[Attached {mime}]"})
        if not archived_user_parts:
            archived_user_parts.append({"text": "(Attached media)"})

        reply_text = "\n\n".join(final_texts).strip() or "(Done.)"
        with self._lock:
            self.history.append({"role": "user", "parts": archived_user_parts})
            self.history.append({"role": "model", "parts": [{"text": reply_text}]})
            if len(self.history) > 20:
                self.history = self.history[-20:]
                while self.history and self.history[0].get("role") != "user":
                    self.history.pop(0)

        return AgentResult(text=reply_text, tool_logs=tool_logs)

    def _build_interactions_input(
        self, user_parts: List[Dict[str, Any]], prior_history: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        if prior_history:
            summary_lines = []
            for entry in prior_history[-8:]:
                role = str(entry.get("role") or "user").upper()
                txts = [str(p.get("text") or "") for p in entry.get("parts", []) if isinstance(p, dict) and "text" in p]
                joined = " ".join(t for t in txts if t).strip()
                if joined:
                    summary_lines.append(f"{role}: {joined[:1000]}")
            if summary_lines:
                items.append(
                    {
                        "type": "text",
                        "text": "[Prior conversation context before switching to Gemini Neon]\n"
                        + "\n".join(summary_lines),
                    }
                )

        for part in user_parts:
            if "text" in part and str(part["text"]).strip():
                items.append({"type": "text", "text": str(part["text"])})
            elif "inline_data" in part:
                idata = part["inline_data"]
                mime = str(idata.get("mime_type") or "")
                b64 = str(idata.get("data") or "")
                if mime.startswith("image/"):
                    items.append({"type": "image", "data": b64, "mime_type": mime})
                elif mime.startswith("audio/"):
                    items.append({"type": "audio", "data": b64, "mime_type": mime})
        return items

    @staticmethod
    def _extract_interaction_outputs(interaction: Any) -> Tuple[List[Tuple[str, str, Dict[str, Any]]], List[str]]:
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
        return fn_calls, texts

    def _create_genai_client(self, api_key: str) -> Any:
        from google import genai

        return genai.Client(api_key=api_key)

    def _send_turn_interactions(
        self,
        *,
        api_key: str,
        model: str,
        workspace: str,
        user_parts: List[Dict[str, Any]],
        confirm_sudo: bool,
        on_confirm_sudo: Optional[Callable[[str], bool]],
        on_file_changed: Optional[Callable[[str], None]],
        on_tool_step: Optional[Callable[[str], None]],
        cancel_event: Optional[threading.Event],
        max_tool_rounds: int,
    ) -> AgentResult:
        with self._lock:
            prev_id = self.last_interaction_id
            prior_hist = None if prev_id else copy.deepcopy(self.history)

        client = self._create_genai_client(api_key)
        cur_input: Any = self._build_interactions_input(user_parts, prior_history=prior_hist)
        tool_logs: List[str] = []
        final_texts: List[str] = []
        sys_inst = SYSTEM_PROMPT + f"\nActive workspace: {workspace}"

        for _round in range(max_tool_rounds):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Cancelled by user.")

            kwargs: Dict[str, Any] = {
                "model": model,
                "input": cur_input,
                "system_instruction": sys_inst,
                "tools": INTERACTIONS_TOOLS,
            }
            if prev_id:
                kwargs["previous_interaction_id"] = prev_id

            interaction = client.interactions.create(**kwargs)
            prev_id = getattr(interaction, "id", None) or prev_id
            fn_calls, texts = self._extract_interaction_outputs(interaction)
            if texts:
                final_texts = texts
            if not fn_calls:
                break

            fn_results: List[Dict[str, Any]] = []
            for call_id, fname, fargs in fn_calls:
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("Cancelled by user.")
                res_obj, log_line = self._execute_tool(
                    name=fname,
                    args=fargs,
                    workspace=workspace,
                    confirm_sudo=confirm_sudo,
                    on_confirm_sudo=on_confirm_sudo,
                    on_file_changed=on_file_changed,
                )
                tool_logs.append(log_line)
                if on_tool_step:
                    on_tool_step(log_line)
                fn_results.append(
                    {
                        "type": "function_result",
                        "name": fname,
                        "call_id": call_id,
                        "result": json.dumps(res_obj, ensure_ascii=False),
                    }
                )
            cur_input = fn_results

        archived_user_parts = []
        for p in user_parts:
            if "text" in p:
                archived_user_parts.append({"text": str(p["text"])})
            elif "inline_data" in p:
                mime = p["inline_data"].get("mime_type", "media")
                archived_user_parts.append({"text": f"[Attached {mime}]"})
        if not archived_user_parts:
            archived_user_parts.append({"text": "(Attached media)"})

        reply_text = "\n\n".join(final_texts).strip() or "(Done.)"
        with self._lock:
            self.last_interaction_id = prev_id
            self.history.append({"role": "user", "parts": archived_user_parts})
            self.history.append({"role": "model", "parts": [{"text": reply_text}]})
            if len(self.history) > 20:
                self.history = self.history[-20:]
                while self.history and self.history[0].get("role") != "user":
                    self.history.pop(0)

        return AgentResult(text=reply_text, tool_logs=tool_logs)

    def transcribe_audio(self, api_key: str, model: str, wav_bytes: bytes) -> str:
        if not api_key:
            raise ValueError("Gemini API key is not configured.")
        if uses_interactions_api(model):
            client = self._create_genai_client(api_key)
            interaction = client.interactions.create(
                model=model,
                input=[
                    {"type": "text", "text": "Transcribe this spoken prompt verbatim as plain text without commentary."},
                    {"type": "audio", "data": base64.b64encode(wav_bytes).decode("ascii"), "mime_type": "audio/wav"},
                ],
            )
            _, texts = self._extract_interaction_outputs(interaction)
            return " ".join(texts).strip()
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": "Transcribe this spoken prompt verbatim as plain text without commentary."},
                        {
                            "inline_data": {
                                "mime_type": "audio/wav",
                                "data": base64.b64encode(wav_bytes).decode("ascii"),
                            }
                        },
                    ],
                }
            ]
        }
        data = self._post_generate(api_key, model, payload)
        cands = data.get("candidates") or []
        if not cands:
            return ""
        parts = (cands[0].get("content") or {}).get("parts") or []
        return " ".join(str(p.get("text") or "").strip() for p in parts if "text" in p).strip()
